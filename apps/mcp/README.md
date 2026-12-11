# SnipOps MCP server

Lets a coding agent (Claude Code, Cursor, Copilot) ask SnipOps, from inside the editor, whether the
Terraform you are touching is wasteful and whether it is safe to change. Standard-library Python, no
install step.

```bash
# Claude Code
claude mcp add snipops --env SNIPOPS_API_URL=http://localhost:8000 --env SNIPOPS_TOKEN=<token> \
  -- python apps/mcp/snipops_mcp.py
```

Auth: `SNIPOPS_TOKEN` (an API token from Settings > Organization > API tokens; pick "can open PRs" if
the agent should use `snipops_open_pr`), or `SNIPOPS_EMAIL` +
`SNIPOPS_PASSWORD`, or `SNIPOPS_DEMO=1` for a demo workspace.

| Tool | What it answers |
|---|---|
| `snipops_list_findings` | Proven waste, biggest savings first |
| `snipops_findings_for_file` | Findings defined in the Terraform file you are editing |
| `snipops_get_finding` | What to change, why, savings, load replay, suggested owner |
| `snipops_check_safety` | Safety score, every check, blast radius, Terraform dependents |
| `snipops_get_patch` | The exact diff (file, line) |
| `snipops_open_pr` | Opens a validated PR with a rollback script (nothing changes in AWS) |

Tests: `python -m pytest apps/mcp -q`.
