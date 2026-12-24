# Releasing

Runbook for cutting a release. Written so a maintainer — human or AI — can
execute it cold. The v0.6.1 release (2026-08-13) is the reference run.

## How publishing works

Creating a GitHub release fires two workflows **from the tag's commit**:

1. **`publish.yml`** → PyPI via OIDC Trusted Publishing (no tokens anywhere).
   Fails fast if the tag doesn't match the pyproject version.
2. **`publish-mcp.yml`** → MCP Registry. Waits for PyPI to actually serve the
   version first (PyPI takes ~1–2 min to propagate; the registry validates
   against it, and both workflows start at the same instant).

PyPI versions are **immutable** — a workflow fix on main requires re-cutting
the release (see Failure modes).

## Pre-flight

1. **Version bump** — one version, five fields (CI's "Check version
   consistency" step enforces agreement):
   - `pyproject.toml` → `version`
   - `src/servicenow_mcp/__init__.py` → `__version__`
   - `server.json` → top-level `version` **and** `packages[0].version`
   - `.claude-plugin/plugin.json` → `version` (missed in v0.6.1 — hence the check)

   Then `uv lock` (the lockfile records the project's own version; on a machine with a
   global uv `exclude-newer`, run lock commands with `--no-config`, or the cooldown is
   written into the lock and CI's `uv lock --check` fails), a
   `CHANGELOG.md` section (`## [X.Y.Z] - YYYY-MM-DD`). On a new minor (0.X.0), move
   the supported line in `SECURITY.md` to `0.X.x` (it was left at 0.7.x until 0.9.2).

   This repo's plugin, the template and the examples pin the release too, and CI checks
   those pins:
   - `.claude-plugin/plugin.json` → `mcpServers.servicenow.args`
     (`mcp-server-servicenow==X.Y.Z`; Anthropic's plugin directory blocks an unpinned
     `uvx`);
   - `examples/template/.claude-plugin/plugin.json` and the examples'
     `.claude-plugin/plugin.json` (`mcp-server-servicenow==X.Y.Z`);
   - `examples/template/.github/workflows/validate-skills.yml` (`server-version`);
   - `examples/template/.github/workflows/evals.yml` (`SERVER_VERSION`);
   - the template README.

   CI doesn't check the doc commands, so grep them: the `==X.Y.Z` commands and
   `server-version` in `EXTENDING.md`, `docs/skill-profile.md` and `examples/*/README.md`
   (`grep -rn 'validate-skills@\|==0\.' EXTENDING.md docs examples/*/README.md`).

   That workflow pins the Action by commit SHA, not by tag (the same SHA is shown in
   `EXTENDING.md` and `docs/skill-profile.md`; CI doesn't compare those two). CI requires
   the pinned commit to be in the checked-out history with the same
   `actions/validate-skills/` as the tree. While the Action is unchanged, keep the pin.
   When a release changes it, pin the last commit that changes it, with `# main` as the
   comment; the fast-forward after the release keeps that commit on main. In that case only,
   after the release, re-pin to the tag's commit (`git rev-parse vX.Y.Z^{commit}`, with
   `# vX.Y.Z` as the comment) in a follow-up commit on main, and copy the template from
   that commit in post-release step 5.

   After tool changes, refresh the eval mocks. CI's strict wrapper check fails on a
   stale `_tools.json`. Run `--eval-mocks` on `.` and on each `examples/*` plugin.
   After the release, update the template repository (post-release step 5).

2. **Verification gates** — all of these, no skips:

   ```sh
   uv run ruff check src/ tests/
   uv run ruff format --check src/ tests/
   uv run mypy
   uv run pytest tests/ --ignore=tests/integration     # unit suite
   uv run --with build python -m build
   uv run --with 'twine>=7' twine check --strict dist/*   # Metadata-Version 2.5
   curl -sfL "$(jq -r '."$schema"' server.json)" -o /tmp/server.schema.json
   uv run --with jsonschema python -c 'import json, jsonschema; jsonschema.validate(json.load(open("server.json")), json.load(open("/tmp/server.schema.json")))'
   uv run pytest tests/integration/ -v                 # live E2E (below)
   ```

   The `server.json` check catches what the registry would reject on release
   day, such as a description over 100 characters.

   Then run `/verify` (`uv run --frozen --extra dev python scripts/verify.py`) with the
   maintainer's private name list in place: `private-names` must read PASS, not SKIP, and
   `dist-files` must PASS. The sdist is an allowlist (`only-include` in `pyproject.toml`), so a new
   file ships only when it is named there and in `scripts/dist-files.txt`; look at any change to
   that list in review.

   The live checks read credentials from the environment only — start them
   under a secret-store launcher, never from a file:

   ```sh
   <secret-launcher> SERVICENOW_API_KEY=<store item> -- env \
     SERVICENOW_INSTANCE_URL=https://<pdi>.service-now.com \
     SERVICENOW_AUTH_TYPE=api_key \
     sh -c 'uv run pytest tests/integration/ -v -rs && uv run python scripts/stdio_smoke.py --profile readonly --expect-tools 14 && uv run mcp-server-servicenow --check'
   ```

   The `itil` + `snc_read_only` key must list 14 tools with no flag, and
   `--check` must exit 0 (record, schema and aggregate show as limits under
   an API key). Then run the smoke for the other three identity tiers in
   [docs/testing.md](docs/testing.md), each with its `--expect-tools` count:
   `--profile readonly` for the `snc_read_only` client-credentials tier (22)
   and the `admin` + `snc_read_only` tier (14), and `--profile write
   --expect-tools 22` for the `admin` writer, which places two real Service
   Catalog orders and must leave no scratch incident, order or waiting flow
   behind. For the OAuth tiers set `SERVICENOW_AUTH_TYPE=oauth`,
   `SERVICENOW_CLIENT_ID`, the secret from the store, and
   `SERVICENOW_USERNAME=` and `SERVICENOW_PASSWORD=` blank so a local `.env`
   can't turn it into the password grant. Run `--check` with one OAuth tier,
   and with the instance URL as `devNNNNNN`, with a trailing slash and as a
   pasted UI URL: all must reach the instance.
   Tools the identity is refused are skipped with the missing grant named.
   The integration suite needs an awake PDI.
   If it fails with `Got HTML instead of JSON`, the instance is
   **hibernating**: open
   `https://developer.servicenow.com/dev.do#!/home?wu=true` in a logged-in
   browser, then poll the REST endpoint until it returns
   `content-type: application/json` (~1–2 min). Quote URLs containing `?`
   in zsh or the curl probe silently never runs.

3. **Real-client check** (the unit suite drives an in-memory client; these
   surfaces behave differently):
   - Claude Code: `claude mcp add servicenow-dev -- uv run --directory . mcp-server-servicenow …`
     with the start-here identity and no flag must list 14 tools; with a
     writable identity, update a scratch incident — Claude Code's permission
     prompt must appear before the write tool runs.
   - Claude Desktop: point `claude_desktop_config.json` at the local build;
     a read and a scratch update work.
   - Plugin: `uv build`, then `UV_FIND_LINKS="$PWD/dist" command claude --plugin-dir .` with only
     `SERVICENOW_INSTANCE_URL/USERNAME/PASSWORD` set must start (the `${VAR:-default}`
     passthrough check). The plugin pins the new version, which is not on PyPI yet, so `uvx`
     takes it from the local build.
   - Plugin directory rules (kept true whether or not the plugin is submitted). Validate a
     clean export, not the checkout: the directory sees only committed files, and a checkout
     holds untracked ones (`.mcp.json`, `.DS_Store`) that would fail the check.
     `d=$(mktemp -d) && git archive HEAD | tar -x -C "$d" && command claude plugin validate --profile directory "$d"`
     must exit 0 and name no problem the directory refuses a submission for. The command runs
     a subset of [the directory's checklist](https://claude.com/docs/plugins/pre-submission-checklist);
     read the checklist again when the manifest, the launcher or how credentials reach the
     server changes. Known and accepted as of 0.9.3: no icon (a warning), and four things the
     directory holds for a reviewer rather than refuses: the pinned `uvx` launcher, credentials
     read from the shell environment, `uv.lock` over 256 KiB, and a plugin name that is also a
     brand.
   - the four `skill://…/SKILL.md` resources list and read (Claude Code `/mcp` → resources).
   - Skills off: the smoke's `skills off:` lines must pass (3 resources plus the schema
     template, no `skill://`, 834-character instructions that name no skill). In Claude Code,
     `claude mcp add servicenow-off -e SERVICENOW_SKILLS=off -- uv run --directory . mcp-server-servicenow …`
     must list no `skill://` resource in `/mcp`; through the plugin the four
     `/servicenow:<skill>` commands stay (the plugin loads them from disk).
   - Run Claude Code as `command claude …` if your shell aliases `claude`
     (e.g. to `--dangerously-skip-permissions`), or the permission checks
     are skipped.
   - Codex: `codex mcp add … -- uv run --directory . mcp-server-servicenow`,
     then `codex exec` a read question — read-only tools run without approval,
     a skill is readable via `read_mcp_resource`, `update_record` and
     `order_catalog_item` are refused by `codex exec` (try a `sys_id` of zeros; it
     runs `create_record` without asking); in the TUI they show Codex's approval prompt.
   - pi (1.0+): `pi mcp add … --exposure direct -- uv run --directory . mcp-server-servicenow`,
     `pi mcp list` must report 14/22 tools and 19 resources.
   - Behaviour evals (Claude Code only, mocked tools, no instance):
     `command claude plugin eval . --trust-plugin --runs 1 --ablation none --model sonnet --no-publish --max-cost-usd 5`.
     Runs draw on the signed-in plan's usage. Hitting a usage limit mid-suite scores
     the rest 0, so read the `NOTES` column before treating a low score as a
     regression (`--eval-summary` refuses such a run). Not a gate yet: the owner
     decides the suite's size and cadence.
   - Optional, maintainer only: log a finished run to the maintainer's MLflow server.
     `scripts/log_evals_to_mlflow.py` writes one run per `evals/results/<timestamp>`
     folder (default: the newest) into the experiment `mcp-servicenow-evals`: per-arm pass
     rate, run counts, mean score and cost as metrics, and the case set (names and a
     digest, no prompts) as a dataset input. A folder already logged is skipped;
     `--dry-run` prints the run and contacts nothing. Exit 0 logged or already logged,
     1 MLflow failed, 2 bad input. `scripts/log_starshell_to_mlflow.py` logs a StarShell
     (ServiceNow WorkArena) run the same way, one MLflow run per arm, with pass rates,
     tokens and tool calls, never goals or answers. Both read `MLFLOW_TRACKING_*` from the
     environment and run with `uv run --frozen --isolated --group mlflow python …`; the
     server address and login are in the maintainer's private notes.

4. Check that main can fast-forward to the release branch. This must print `ok`:
   `git fetch origin && git merge-base --is-ancestor origin/main HEAD && echo ok`.
   If it does not, merge main into the release branch and run the checks again: a PR that
   conflicts with main gets no CI run, and the last step below would be refused after PyPI
   already has the version.
5. Push the release branch, open the PR and wait for CI green — the test matrix
   (3.11–3.14) plus the `package` job (version consistency, `uv lock --check`,
   build + twine).

## Cutting the release

Main is the plugin marketplace, and the plugin runs `uvx mcp-server-servicenow==X.Y.Z`.
Moving main before PyPI serves X.Y.Z would break the server for plugin users who update
in that window, so publish from the PR branch first and move main last:

```sh
gh release create vX.Y.Z --target <branch> --title "..." --notes-file notes.md
# wait until post-release steps 1-4 pass (PyPI, workflows, registry, fresh uvx)
git push origin <branch>:main
```

The tag must be exactly `v` + the pyproject version, on the PR branch's head commit.

Land the reviewed commits on main unchanged: fast-forward main to the PR branch, not
GitHub's rebase-merge, which rewrites every commit (GitHub then marks the PR merged by
itself). The examples' `RESULTS.md` files name the commit their run came from, and a
rewritten commit leaves that link dangling.

## Post-release verification (do not skip)

1. PyPI serves it (~75s on v0.6.1):
   `curl -s -o /dev/null -w '%{http_code}' 'https://pypi.org/pypi/mcp-server-servicenow/X.Y.Z/json'` → 200
2. Both publish workflows concluded `success` (`gh run list`).
3. Registry lists it as latest:
   `curl -s 'https://registry.modelcontextprotocol.io/v0/servers?search=io.github.jschuller/mcp-server-servicenow'`
   → newest entry `isLatest: true`.
4. Fresh-install smoke test:
   `uvx --no-cache mcp-server-servicenow==X.Y.Z --help`. For a few minutes after
   publishing, PyPI's CDN can still answer that the version doesn't exist (v0.9.0:
   about 5 minutes); wait and retry.
5. Template repository ([jschuller/servicenow-skills-template](https://github.com/jschuller/servicenow-skills-template)):
   replace its files with `examples/template/` from the tag (or from the re-pin commit
   when the release changed the Action, see Pre-flight 1), commit, tag `vX.Y.Z` and push.
   Its "Validate skills" run then exercises the released Action and package, and must
   pass.

   ```sh
   git archive vX.Y.Z examples/template | tar -x -C /tmp/tpl   # or the re-pin commit; copy /tmp/tpl/examples/template/ over a clone
   ```

## Failure modes & recovery

| Symptom | Cause / fix |
|---|---|
| PyPI `invalid-publisher` | Trusted-publisher claims must match exactly: owner `jschuller`, repo `mcp-server-servicenow`, workflow `publish.yml`, environment blank. |
| Tag/version mismatch error in publish.yml | Release was cut from the wrong commit or a bump was missed. `gh release delete vX.Y.Z --cleanup-tag`, fix, recreate with `--target <branch>`. Safe **only** while PyPI doesn't have the version yet. |
| Registry publish failed anyway | Check `publish.yml` succeeded first, then `gh run rerun <id>` once PyPI serves the version. |
| Packaging/metadata breakage | Surfaces in CI's `package` job pre-release, not on release day — keep that job green. |

**Yank policy:** keep 0.5.1 unyanked — it is the last release without the
FastMCP 4 beta pin and the deliberate fallback for pre-release-averse users.

## Triage protocol for dependency PRs

Learned from PR #10 (a plausible-looking community PR that would have made the
package uninstallable):

1. Does the claimed version **exist on PyPI**? Check before reading further.
2. Review the **raw diff**, not the PR description — they disagreed in #10.
3. Reproduce: `git fetch origin pull/N/head:pr-N` into a scratch worktree,
   run `uv lock`. CI's `uv lock --check` now also catches conflicting pins.
4. Decline with the captured evidence quoted and a link to the tracking
   issue (see #10 for the template). Stay polite — real contributor fixes
   do land (#5).
5. If `tests/test_contract.py` fails after a lock refresh, the dependency
   changed what clients receive (a schema, a title, an annotation) or what
   the server negotiates (a capability, an extension, a protocol version:
   the `negotiation` block). Run
   `scripts/contract.py --write` and read the `docs/contract.json` diff
   before merging; say what changed in the CHANGELOG.

## Security posture

Current: OIDC trusted publishing (no long-lived secrets), all Actions pinned
to commit SHAs, least-privilege workflows (`permissions: {}` at the top, each job
asks for what it needs), `persist-credentials: false` on every checkout, pinned
uv, build and twine, a zizmor job that audits the workflows, fail-closed HTTP
serving, Dependabot version updates (`.github/dependabot.yml`: GitHub Actions, uv
and the Docker base image, each after a 7-day cooldown, 14 for a uv major or a new
image tag; every bump is a reviewed PR, nothing auto-merges), strict twine
metadata check, ruff rule set and mypy major version bounded so unpinned CI
installs can't shift behavior underneath previously-clean code.

Considered and deliberately not done yet: GitHub environment protection on
the publish workflows (requires registering the environment name with the
PyPI publisher), a scheduled nightly integration run (the PDI hibernates —
it would need a keep-alive).
