# mcp-servicenow: notes for AI sessions

This repository is public (jschuller/mcp-server-servicenow): names and paths only, never a secret value, an instance name
or an internal URL in code, docs, commits or PRs. Releases: `RELEASING.md`; tests: `uv run --frozen --extra dev pytest`.

- **Anthropic directory standard, by default** (`docs/directory-compliance.md`): every tool, MCP App view and plugin change
  meets the Software Directory Policy, the connector review criteria and the plugin pre-submission checklist, submitted
  or not. Tools take a title helper from `tools/annotations.py` (writes are destructive) and name the ServiceNow API when
  they take a query or body; views load nothing external and call no tools. `tests/test_directory_compliance.py`,
  `test_annotations.py` and `test_apps.py` enforce what code can check; update the page's rows and date when a rule or
  status changes, and re-read its sources before a release.
- **MCP App views and dev tools** (`docs/mcp-apps.md`): views are read-only, self-contained and test as that page's
  "Testing a view" says; a development tool joins a documented workflow only if it works locally without an account,
  cloud session or default telemetry, pins its version and keeps credentials out of its files.
- **Studying another tool before building our own** (`docs/studying-tools.md`, after REA): read what ships, keep a
  findings ledger (verified / likely / inferred, with evidence and unknowns), have a skeptic re-check what matters, take
  ideas never code, report a tool's security problems to its maintainers before our public docs carry details, and
  discuss the design before building.
- **MLflow** (`~/src/homelab-governance/MLFLOW_STANDARD.md`): writes evaluation runs to `mcp-servicenow-evals`, one run per
  `claude plugin eval` results folder, with `scripts/log_evals_to_mlflow.py` and the `homelab-service` login through
  `with-secrets` (launch line in `RELEASING.md`, "Behaviour evals"); checked by
  `~/.local/share/observability/current/ops/mlflow/mlflow conventions --project mcp-servicenow`.
