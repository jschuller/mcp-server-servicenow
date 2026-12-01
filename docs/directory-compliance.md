# Anthropic directory compliance

This project follows the rules Anthropic applies to servers and plugins in its directory by default, whether or not it is submitted. This page maps each rule to where the repository meets it, and says plainly where it doesn't yet.

`tests/test_directory_compliance.py`, `tests/test_annotations.py` and `tests/test_apps.py` enforce the rules that code can check. A new tool, view or plugin change has to pass them.

Sources, read 2026-12-01 (re-read them when Anthropic updates them):

- **Policy:** [Anthropic Software Directory Policy](https://support.claude.com/en/articles/13145358-anthropic-software-directory-policy) (27 October 2026)
- **Review:** [connector review criteria](https://claude.com/docs/connectors/building/review-criteria)
- **Plugins:** [plugin pre-submission checklist](https://claude.com/docs/plugins/pre-submission-checklist)
- **Apps:** [MCP Apps design guidelines](https://claude.com/docs/connectors/building/mcp-apps/design-guidelines) and [display modes](https://claude.com/docs/connectors/building/mcp-apps/display-modes)
- **Build:** [building connectors](https://claude.com/docs/connectors/building) (result size and time limits) and [authentication](https://claude.com/docs/connectors/building/authentication)

The directory takes two kinds of listing: a remote connector (an HTTPS MCP server, optionally with MCP Apps) and a plugin bundle. It no longer accepts local servers packaged as desktop extensions (`.mcpb`); a local server is listed inside a plugin. This project's listing would be its Claude Code plugin (`.claude-plugin/`); a hosted deployment ([deployment](deployment.md)) could be listed as a connector.

Status: **Meets**, **Gap** (not met yet; the fix is named), **Held** (submission possible, an Anthropic reviewer looks at it), **Check** (depends on a deployment, to verify before submitting).

## Tools

| Rule | Source | Status |
|---|---|---|
| Every tool has a `title` (in its annotations and on the tool) | Policy 5E, Review | **Meets**: `annotations.read("…")` etc. in `tools/annotations.py`; tested |
| `readOnlyHint: true` on read-only tools, `destructiveHint: true` on tools that modify or delete data | Policy 5E, Review | **Meets**: every write tool is destructive, creates and the update-set preference included; tested |
| Tool names of 64 characters or fewer | Policy 5C, Review | **Meets**: tested |
| Separate read and write tools; no catch-all tool with an HTTP method | Review | **Meets**: create, update and delete are separate tools; tested |
| A tool that takes a caller-built query or body names the target API | Review | **Meets**: descriptions name the ServiceNow Table API (`/api/now/table`) or Aggregate API (`/api/now/stats`); tested |
| Descriptions match what the tool does and don't steer Claude (no "always use this", no instructions, no promotion) | Policy 2A–2G, Review | **Meets**: tested for steering phrases; the rest is review |
| Frugal with tokens; options to leave out what isn't needed | Policy 5B, Review | **Meets**: `fields=`, `limit=`, `response_format="concise"`, `SERVICENOW_SKILLS=off` |
| Results fit Claude's limits (about 150,000 characters per result on claude.ai and Desktop, 25,000 tokens by default in Claude Code) | Build | **Meets**: `MAX_RESPONSE_BYTES` (160 KB for text and `structuredContent` together); list results cut to fit keep their shape and say `truncated` / `next_offset`; tested |
| Errors that say what went wrong, not "Internal Server Error" | Policy 5A, Review | **Meets**: 401/403/ACL guidance in results and server instructions |
| Every tool works with valid parameters | Review | **Meets**: unit tests per tool; behaviour evals ([RELEASING](../RELEASING.md)) |

## Safety and privacy

| Rule | Source | Status |
|---|---|---|
| Don't evade guardrails or manipulate Claude; no hidden instructions | Policy 1C, 2D–2G | **Meets**: server instructions tell the model to treat record text as data and to report instructions found in records |
| Collect only what the function needs; no conversation data, even in logs | Policy 1E | **Meets**: the audit log records tool, table, query (masked) and outcome, not conversation text ([privacy](privacy.md)) |
| Don't read Claude's memory, chat history or user files | Policy 1G | **Meets**: the server reads only the ServiceNow instance |
| Privacy policy covering collection, use, retention | Policy 3A | **Meets**: [privacy](privacy.md), linked as `privacyPolicyUrl` in `plugin.json` |
| Documentation, support contact, at least three example prompts | Policy 3B–3E | **Meets**: README "What you can ask" (five), [SUPPORT](../SUPPORT.md), [TROUBLESHOOTING](../TROUBLESHOOTING.md) |
| A way to receive and act on vulnerability reports | Terms | **Meets**: [SECURITY](../SECURITY.md) |
| Reasonably current dependencies | Policy 5G | **Meets**: `uv.lock`, release checks ([RELEASING](../RELEASING.md)) |

## Plugin bundle

The plugin folder is the repository root, so these rules apply to every tracked file.

| Rule | Source | Status |
|---|---|---|
| `plugin.json` with `name`, `version`, `description`, `author`, `license` | Plugins | **Meets** |
| README of 40+ words and a licence in the plugin folder | Plugins | **Meets**: README, `LICENSE` (MIT) |
| Launcher pinned to an exact version (`uvx mcp-server-servicenow==X.Y.Z`) | Plugins | **Meets**; enforced by `--validate-skills`. A pinned `uvx` package is always **Held** for a reviewer, since its dependencies resolve at install |
| No `.mcpb`/`.dxt`, hooks, package-registry config, symlinks, system files or binaries other than images | Plugins | **Meets** |
| Fewer than 512 files, none over 256 KiB except images and fonts | Plugins | **Held**: `uv.lock` is about 410 KiB. Fix: move the plugin into its own folder (it would need its own copy of the skills), or accept the hold |
| Credentials asked for through `userConfig` with `sensitive: true` and passed as `${user_config.KEY}`, not read from the user's environment | Plugins | **Gap** (held for a reviewer): `plugin.json` passes `${SERVICENOW_PASSWORD}` and the other credentials from the environment. Fix: `userConfig` for the instance URL and credentials, with `--validate-skills` accepting `${user_config.KEY}` for them; this changes how existing plugin users configure it |
| A name built on your own product, not someone else's brand | Plugins | **Held**: the plugin is named `servicenow`, a ServiceNow trademark. Renaming it changes the install command (`servicenow@mcp-server-servicenow`) |
| README says everything the plugin runs, sends or fetches | Plugins | **Meets**: [privacy](privacy.md) |

## MCP Apps

| Rule | Source | Status |
|---|---|---|
| Declare every external origin in `_meta.ui.csp`; none are allowed by default | Apps | **Meets**: the view uses none and declares none; tested |
| Inline views fit their content height, with no nested scrolling, at most two actions, a few data points | Apps | **Meets**: the inline card is a summary with one action; the table opens in the side panel or full screen |
| No menus or popovers; no chat inputs that copy Claude | Apps | **Meets** |
| Light and dark themes from the host's style variables; safe-area insets | Apps | **Meets** |
| Widths from 320px, no horizontal scrolling on mobile, 44pt tap targets | Apps | **Meets**: rows reflow into cards below 600px |
| Fullscreen requested only from a user gesture | Apps | **Meets**: only from the **Open table** click; tested |
| Messages to Claude only on a user action | Apps | **Meets**: the view sends none; tested |

## Remote connector (a hosted deployment)

Only for listing a deployment of `--transport streamable-http` as a connector.

| Rule | Source | Status |
|---|---|---|
| HTTPS with a certificate from a recognised authority; Streamable HTTP | Policy 5D, 5F | **Check**: depends on the deployment ([deployment](deployment.md)) |
| OAuth 2.0 with PKCE S256; DCR or CIMD; `401` with `WWW-Authenticate: Bearer resource_metadata=…`; `resource` matches the server URL; `https://claude.ai/api/mcp/auth_callback` accepted as a redirect URI | Auth | **Check**: provided by FastMCP's OAuth proxy (DCR and CIMD); verify against the deployment before submitting |
| No tokens in URL query strings | Auth | **Meets**: the server reads no token from a URL; FastMCP's bearer auth reads the `Authorization` header |
| You own or legitimately proxy every API the server calls | Policy 3F, Review | **Check**: true for a deployment that serves one organisation's own instance |
| 3–5 PNG screenshots of the MCP App, at least 1000px wide, each with its prompt | Submission | **Check**: at submission |

## Keeping this true

- A new tool needs a title helper from `tools/annotations.py`, and if it takes a query or body, the API's name in its description. The tests above fail otherwise.
- A new MCP App view must stay self-contained, or declare each origin in `_meta.ui.csp` and say why here.
- Re-read the sources when Anthropic changes them, update the date at the top, and record what changed in the [changelog](../CHANGELOG.md).
