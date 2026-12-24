---
name: verify
description: >-
  Build and run mcp-server-servicenow and print PASS/FAIL evidence (scripts/verify.py), instead of
  trusting the unit tests alone. Use after changing src/, a skill under src/servicenow_mcp/skills/,
  a tool's description, parameters or output schema, or a dependency; before opening a pull
  request or cutting a release; and to back a /goal whose condition is a passing verification.
  The last line it prints, "VERIFY: PASS" or "VERIFY: FAIL", is the evidence.
license: MIT
argument-hint: "[--live] [--evals]"
---

# Verify mcp-server-servicenow

Run this from the repository root, with the arguments the user gave (none means the offline tier):

```sh
uv run --frozen --extra dev python scripts/verify.py $ARGUMENTS
```

Run it once and wait for it to finish; do not run its checks one by one instead. A run that is
stopped before the end prints no `VERIFY:` line, and that counts as a FAIL. The offline tier takes
well under a minute; with the Bash tool, give `--live` a 10-minute timeout, and run `--evals` in
the background and wait for it to end (it can take an hour). If uv reports a read-only cache, the
command is running in a sandbox that blocks uv's cache folder: run it outside the sandbox. Never
edit `uv.lock` to make it pass (`--frozen` keeps it as it is).

## The three tiers

| Tier | Flag | Cost | What it checks |
|---|---|---|---|
| Offline | none (always runs) | Free; no instance, no credentials; under a minute. The build in `dist-files` downloads `hatchling` from PyPI when uv has not cached it | `lint` (ruff check and ruff format on src/, tests/, scripts/), `types` (mypy), `unit-tests` (pytest without tests/integration), `contract` (docs/contract.json and docs/tools.md match the server), `eval-mocks` (regenerating each plugin's mocks in a copy changes and adds nothing under `evals/mocks`), `skills` (CI's strict `--validate-skills` on src/servicenow_mcp/skills, the repository and examples; citations need the network and run in CI only), `app-stdio` (starts the real CLI over stdio against an unreachable `.invalid` instance, lists the tools and reads the server instructions), `result-size` (`get_table_schema(table_name="change_request")` against real dictionary fixtures must stay under 10,000 characters and still name `task_effective_number`), `dist-files` (builds the sdist and the wheel with `uv build` and compares their file lists with `scripts/dist-files.txt`; after an intended change, `--write-dist-files` rewrites the list), `private-names` (searches the tracked files and the built sdist and wheel for the names in a private list kept outside the repository, `VERIFY_PRIVATE_NAMES`, else `private-names.txt` in `~/.config/mcp-server-servicenow/`; prints counts and paths, never a name; SKIP when there is no list) |
| Live | `--live` | A few minutes of reads on a ServiceNow instance; changes nothing | `live-check` (`mcp-server-servicenow --check`), `live-smoke` (`scripts/stdio_smoke.py --profile readonly`), `live-result-size` (the same size probe against the instance, over stdio) |
| Evals | `--evals` | Spends model usage, capped at 5 USD; run only when the user asks for it | `evals`: the behaviour-eval line from RELEASING.md (`claude plugin eval . … --max-cost-usd 5`) |

The 10,000-character limit is the one ServiceNow's StarShell harness applies to every tool
result: a longer result is cut, and the model never sees what comes after the cut.

### --live

The live tier reads the instance URL and credentials from the environment only
(`SERVICENOW_INSTANCE_URL`, plus `SERVICENOW_API_KEY`, or `SERVICENOW_USERNAME` and
`SERVICENOW_PASSWORD`, or `SERVICENOW_CLIENT_ID` and `SERVICENOW_CLIENT_SECRET`). It never reads
a `.env` file, and it shows no credential values. When the variables are missing, the tier is one
FAIL line that says so. Start the command under a secret-store launcher, never with values typed on
the command line. On the maintainer's machine, the private notes name the instance, the read-only identity and the
launcher line to use. Do not copy those names into this repository, which is public. `get_table_schema` needs the `personalize_dictionary`
role, so `live-result-size` fails with a 403 for an identity without it; the FAIL line says so.

## Reading the output

- One line per check: `PASS <name> (<seconds>s) - <evidence>`,
  `FAIL <name> (<seconds>s) - <evidence>`, or `SKIP <name> …` for a check that cannot run on
  this machine (today only `private-names`, without its list). Every check runs, even after a
  failure. A skipped check neither passes nor fails, and the verdict names it.
- After the list, the last 30 lines of each failing check's output, under
  `--- FAIL <name>: last 30 lines ---`. Start a fix there. With `--evals`, the eval run's own
  summary follows under `--- evals: summary ---`.
- The last line is the verdict, for example
  `VERIFY: PASS - scripts/verify.py (offline) - 10/10 checks`,
  `VERIFY: PASS - scripts/verify.py (offline) - 9/9 checks; skipped: private-names` or
  `VERIFY: FAIL - scripts/verify.py (offline) - 9/10 checks; failed: result-size`.
  The exit code is 0 only for `VERIFY: PASS`.

## Reporting

Paste the check lines and the final `VERIFY:` line into your reply, unchanged, in a code block.
That block is the evidence: a reviewer, or the model that checks a `/goal` condition, sees only
the conversation, not your terminal. Do not report a pass without it, and do not shorten a FAIL
to a summary.

## With /goal

`/goal` checks its condition after every turn with a small model that reads only the conversation.
Write the condition so that the pasted output proves it, for example:

```text
/goal run /verify; the last line reads "VERIFY: PASS" and the output is pasted in the reply
```

Add `--live` to the condition only on a machine that has the instance credentials. Add
`--evals` only when the user asked for evals.
