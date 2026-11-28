"""Versioned prompt templates for every bounded Claude call SnipOps makes (SPEC §1 rule 2).

Each template is immutable and carries a ``name@version`` identifier that callers log next to the
result, so a change in model behaviour can always be traced to the exact prompt text. Templates
use ``{{placeholder}}`` substitution (no ``str.format``: prompts embed JSON and HCL braces) and
rendering fails loudly on missing or unexpected placeholders.

Data minimization (SPEC §13.5) is enforced by :func:`worker.llm.client.scrub_sensitive`, which
:meth:`worker.llm.client.LLMClient.structured` applies to every user message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "IAC_RESOLVER",
    "INTENT_GUARDRAIL",
    "PROMPTS",
    "PromptTemplate",
    "PromptTemplateError",
    "get_prompt",
]

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


class PromptTemplateError(ValueError):
    """Raised when a template is rendered with missing or unknown placeholders."""


@dataclass(frozen=True, slots=True)
class PromptTemplate:
    name: str
    version: str
    system: str
    user_template: str

    @property
    def id(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def placeholders(self) -> frozenset[str]:
        return frozenset(_PLACEHOLDER_RE.findall(self.user_template))

    def render_user(self, **values: str) -> str:
        expected = self.placeholders
        missing = expected - values.keys()
        unknown = values.keys() - expected
        if missing or unknown:
            raise PromptTemplateError(
                f"{self.id}: missing placeholders {sorted(missing)}, unknown placeholders {sorted(unknown)}"
            )
        return _PLACEHOLDER_RE.sub(lambda match: values[match.group(1)], self.user_template)


IAC_RESOLVER = PromptTemplate(
    name="iac_resolver",
    version="2026-11-28.1",
    system=(
        "You are the Tier-3 resolver of SnipOps, a FinOps agent that maps live AWS resources to the exact "
        "Terraform code that declares them. You receive the metadata of ONE cloud resource, the change SnipOps "
        "wants to make (an attribute, its live value and its new value), and a few candidate Terraform snippets "
        "(.tf / .tfvars) from the customer's repository. Secrets, IP addresses and account IDs have been redacted.\n"
        "\n"
        "Your job: identify the single place in the snippets where the CURRENT value of that attribute is "
        "literally written for THIS resource instance, so a code patch can change it. Follow the value through "
        "for_each / count, each.key / each.value, var.* variables, .tfvars assignments, module arguments and "
        "locals maps until you reach the literal.\n"
        "\n"
        "Answer fields:\n"
        "- matched: true only if a literal location for this specific instance is present in the snippets.\n"
        "- confidence: 0.0-1.0, your calibrated probability that the location is correct.\n"
        "- file_path: repository-relative path exactly as given in a snippet header.\n"
        "- hcl_block_type: where the literal lives: \"attribute\" (top-level assignment in a .tfvars file), "
        "\"locals\" (inside a locals block), \"module\" (argument of a module call), \"resource\" (inside a "
        "resource block) or \"variable\" (default of a variable block).\n"
        "- target_address: dotted path to the literal. For \"attribute\": <variable>.<map keys...>.<attribute> "
        "(e.g. worker_nodes.analytics.instance_type). For \"locals\": <local name>.<map keys...>. For "
        "\"module\": <module name>.<argument>[.<keys...>]. For \"resource\": <type>.<name>.<attribute path>. "
        "For \"variable\": <variable name>.default[.<keys...>].\n"
        "- patch_operation: \"update_attribute\".\n"
        "- new_value: the new value given in the request, unquoted.\n"
        "- reasoning: one or two sentences citing the evidence (tag, map key, file).\n"
        "\n"
        "Rules: use only the provided snippets; never invent files, keys or values. If the value is computed "
        "(conditionals, functions, remote state) or the instance cannot be identified unambiguously, answer "
        "matched=false with a low confidence and explain why."
    ),
    user_template=(
        "<resource>\n{{resource}}\n</resource>\n"
        "\n"
        "<requested_change>\n{{change}}\n</requested_change>\n"
        "\n"
        "<terraform_context>\n{{context}}\n</terraform_context>\n"
        "\n"
        "<candidate_snippets>\n{{snippets}}\n</candidate_snippets>"
    ),
)

INTENT_GUARDRAIL = PromptTemplate(
    name="intent_guardrail",
    version="2026-11-28.1",
    system=(
        "You review human context around a cloud resource that a FinOps agent wants to downsize or delete. "
        "Decide whether developers intentionally keep this resource at low utilization - for example a cold "
        "standby or disaster-recovery node, a peak-season (Black Friday, Diwali) failover, a compliance or audit "
        "requirement, or an explicit do-not-delete instruction. Only judge intent stated in the provided tags, "
        "code comments and commit messages; low utilization by itself is not intent. Secrets, IP addresses and "
        "account IDs have been redacted.\n"
        "\n"
        "Answer fields:\n"
        "- intent_risk_detected: true when the context states or strongly implies intentional low utilization.\n"
        "- risk_level: \"NONE\", \"LOW\", \"MEDIUM\" or \"HIGH\". HIGH = explicit standby / failover / "
        "do-not-delete statement; MEDIUM = ambiguous hints; LOW = weak signals; NONE = nothing relevant.\n"
        "- flags: short machine-friendly flags such as \"comment:cold-standby-for-peak-sale\" or "
        "\"commit:dr-failover\".\n"
        "- explanation: one or two sentences citing the exact line, tag or commit."
    ),
    user_template=(
        "<resource>\n{{resource}}\n</resource>\n"
        "\n"
        "<planned_action>\n{{action}}\n</planned_action>\n"
        "\n"
        "<tags>\n{{tags}}\n</tags>\n"
        "\n"
        "<code_context>\n{{code}}\n</code_context>\n"
        "\n"
        "<recent_commits>\n{{commits}}\n</recent_commits>"
    ),
)

PROMPTS: dict[str, PromptTemplate] = {template.name: template for template in (IAC_RESOLVER, INTENT_GUARDRAIL)}


def get_prompt(name: str) -> PromptTemplate:
    try:
        return PROMPTS[name]
    except KeyError as exc:
        raise PromptTemplateError(f"unknown prompt template {name!r}") from exc
