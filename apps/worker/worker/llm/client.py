"""Bounded Claude client: forced tool use -> Pydantic-validated structured output (SPEC §1, §13.5).

* ``structured`` forces the single ``emit`` tool, parses the ``tool_use`` input with Pydantic and
  retries once (with the validation errors appended) when the model returns an invalid object.
* Transport errors (429, 5xx, 529 overloaded, timeouts, connection resets) are retried with
  exponential backoff (tenacity); everything else surfaces as :class:`LLMError`.
* Every user message is passed through :func:`scrub_sensitive` before leaving the process.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = "claude-sonnet-5-5"
TOOL_NAME = "emit"
_FALSE = {"false", "0", "no", "off"}


class LLMError(RuntimeError):
    """The model call failed or never produced a valid structured answer."""


# --------------------------------------------------------------------------------------
# Scrubbing
# --------------------------------------------------------------------------------------

_SENSITIVE_KEY = r"[\w.\-]*(?:password|passwd|secret|token|key|private)[\w.\-]*"
_KV_RE = re.compile(
    rf"""(?ix)
    (?P<k>["']?{_SENSITIVE_KEY}["']?\s*(?:=|:)(?!>|=)\s*)
    (?P<v>"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[^\s,}}\]\n]+)
    """
)
_AWS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA)[A-Z0-9]{16}\b")
_ARN_ACCOUNT_RE = re.compile(r"(arn:aws[\w-]*:[\w-]*:[\w-]*:)(\d{12})(:)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
_IPV4_RE = re.compile(rf"(?<![\w.]){_OCTET}(?:\.{_OCTET}){{3}}(?:/\d{{1,2}})?(?![\w.])")
_IPV6_RE = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:/\d{1,3})?(?![\w:])")


def _redact_ipv6(match: re.Match[str]) -> str:
    text = match.group(0)
    # Require "::" or a full 8-group address so clock times ("12:30:45") are left alone.
    if "::" in text or text.count(":") >= 7:
        return "[REDACTED_IP]"
    return text


def scrub_sensitive(text: str) -> str:
    """Remove secrets, IPs, e-mails and ARN account ids before text is sent to an LLM."""
    if not text:
        return text
    out = _KV_RE.sub(lambda m: f'{m.group("k")}"[REDACTED]"', text)
    out = _AWS_KEY_RE.sub("[REDACTED_AWS_KEY]", out)
    out = _ARN_ACCOUNT_RE.sub(r"\1[ACCOUNT_ID]\3", out)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _IPV4_RE.sub("[REDACTED_IP]", out)
    return _IPV6_RE.sub(_redact_ipv6, out)


# --------------------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------------------


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, anthropic.APIConnectionError):  # includes APITimeoutError
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in (408, 409, 429) or exc.status_code >= 500
    return False


class LLMClient:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        *,
        timeout: float = 30.0,
        max_attempts: int = 4,
        retry_min_wait: float = 1.0,
        retry_max_wait: float = 20.0,
        client: Any | None = None,
    ) -> None:
        self.model = model
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.retry_min_wait = retry_min_wait
        self.retry_max_wait = retry_max_wait
        self._client: Any = client or anthropic.AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=0)

    async def _create(self, system: str, user: str, schema: type[BaseModel], max_tokens: int) -> Any:
        tool = {
            "name": TOOL_NAME,
            "description": f"Return the {schema.__name__} answer as structured data.",
            "input_schema": schema.model_json_schema(),
        }
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_retryable),
            stop=stop_after_attempt(self.max_attempts),
            wait=wait_exponential(multiplier=self.retry_min_wait, max=self.retry_max_wait),
            reraise=True,
        ):
            with attempt:
                return await self._client.messages.create(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    tools=[tool],
                    tool_choice={"type": "tool", "name": TOOL_NAME},
                    timeout=self.timeout,
                )
        raise LLMError("unreachable")  # pragma: no cover

    async def structured(self, *, system: str, user: str, schema: type[T], max_tokens: int = 1024) -> T:
        prompt = scrub_sensitive(user)
        error = ""
        for attempt in range(2):
            message = (
                prompt
                if attempt == 0
                else f"{prompt}\n\nYour previous answer was rejected: {error}\nCall `{TOOL_NAME}` again with a valid object."
            )
            try:
                response = await self._create(system, message, schema, max_tokens)
            except anthropic.APIError as exc:
                raise LLMError(f"Anthropic API error: {type(exc).__name__}") from exc
            block = next(
                (
                    b
                    for b in getattr(response, "content", [])
                    if getattr(b, "type", None) == "tool_use" and getattr(b, "name", TOOL_NAME) == TOOL_NAME
                ),
                None,
            )
            if block is None:
                error = "no tool_use block was returned"
                continue
            raw = getattr(block, "input", None)
            try:
                if isinstance(raw, str):
                    raw = json.loads(raw)
                return schema.model_validate(raw)
            except (ValidationError, ValueError) as exc:
                error = str(exc)[:600]
        raise LLMError(f"model did not return a valid {schema.__name__}: {error}")


def get_llm_client(settings: Any | None = None) -> LLMClient | None:
    """Build the client from env/settings; ``None`` when disabled or no API key is configured."""
    enabled = getattr(settings, "llm_enabled", None)
    if enabled is None:
        enabled = os.environ.get("SNIPOPS_LLM_ENABLED", "true").strip().lower() not in _FALSE
    if not enabled:
        return None
    key = (
        getattr(settings, "anthropic_api_key", None)
        or os.environ.get("SNIPOPS_ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
    )
    if not key:
        return None
    model = getattr(settings, "llm_model", None) or os.environ.get("SNIPOPS_LLM_MODEL") or DEFAULT_MODEL
    return LLMClient(str(key), str(model))
