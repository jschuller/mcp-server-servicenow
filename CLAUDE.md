# mcp-servicenow: notes for AI sessions

This repository is public (jschuller/mcp-server-servicenow): names and paths only, never a secret value, an instance name
or an internal URL in code, docs, commits or PRs. Releases: `RELEASING.md`; tests: `uv run --frozen --extra dev pytest`.
Before a PR or release, and to back a `/goal`, run `/verify` (`scripts/verify.py`) and paste its output with the final
`VERIFY:` line; Claude no longer runs it unprompted.

- **MLflow:** evaluation runs go to the experiment `mcp-servicenow-evals`, one run per `claude plugin eval` results
  folder (`scripts/log_evals_to_mlflow.py`) and one per arm of a StarShell run (`scripts/log_starshell_to_mlflow.py`).
  The launch lines, login and convention check are in the maintainer's private notes, not in this public repository.
