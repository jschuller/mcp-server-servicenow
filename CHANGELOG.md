# Changelog

## [Unreleased]

## [0.9.4] - 2026-12-24

Service Catalog orders, safer errors and requests, compact table schemas with field search and
choice values, readable Flow Designer steps, and skills that clients can discover.

### Upgrade notes
Details are in the sections below. Check these before you upgrade:
- **Your instance or token URL forwards to another address** (`http://`, or a vanity address): set
  `SERVICENOW_INSTANCE_URL`, and `SERVICENOW_TOKEN_URL` if you use it, to the instance's own
  `https` address. The server no longer follows redirects.
- **You run HTTP on `127.0.0.1` behind a tunnel or reverse proxy:** set `--mcp-base-url` to the
  public URL, or requests get 421. A browser client on another origin needs that origin in
  `FASTMCP_HTTP_ALLOWED_ORIGINS`, or it gets 403.
- **Your code reads `get_table_schema` results:** fields are compact, and `max_length` is gone.
- **Your identity can write:** there is a new write tool, `order_catalog_item`, which places real
  orders. `--read-only` hides it like the others; an allowlist of tools in your client needs the two
  new names.
- **Your code decodes Flow Designer inputs itself** (`values`, `trigger_inputs` or `subflow_inputs` of a
  `sys_hub_*_instance_v2` record): they now arrive decoded, as an object.
- **Your code parses `list_url`:** it now opens the list inside the instance's navigation, with the
  list page percent-encoded.
- **Your code reads error text:** API failures are MCP tool errors (`isError: true`), without the
  `Error calling tool` prefix.
- **You use the Claude Code plugin:** its server no longer serves a second copy of the skills
  (`SERVICENOW_SKILLS=off`); the plugin still installs all four.

### Security
- **DNS rebinding against an HTTP server on a loopback address is blocked (FastMCP 4.2.9+,
  GHSA-8wrm-97hg-3347, rated high; fastmcp 4.0.0 to 4.2.8 were affected, 0.9.3 locked 4.1.3).**
  On a `127.0.0.1` listener, a request whose `Host` is not the bound address is refused with 421,
  and a browser-style `Origin` that is not the server's own with 403, OAuth metadata and
  callback routes included. The host and origin of `--mcp-base-url` (`MCP_BASE_URL`) are
  accepted automatically, so a deployment behind a tunnel or reverse proxy that sets it keeps
  working for clients that send no `Origin` or that run on the base URL's origin (for a base
  URL that is an IPv6 address, FastMCP can match the host but not the origin).
  **Breaking for a tunnel or reverse proxy in front of a `127.0.0.1` listener without
  `--mcp-base-url`:** set `--mcp-base-url` to the public URL (static tokens too), or add the public
  name to `FASTMCP_HTTP_ALLOWED_HOSTS` (a JSON list, for example `["mcp.example.com"]`); the
  server logs the first refused host. **Breaking for a browser client served from another
  origin** (a web app, or a local page that uses the public name), base URL or not: add that page's
  origin to `FASTMCP_HTTP_ALLOWED_ORIGINS`. A page on another `localhost` port that connects to the
  loopback address itself passes this check. A server bound to `0.0.0.0`, as in the Docker image, is not
  checked.
- **No request to ServiceNow follows a redirect.** `requests` removes the `Authorization` header
  when a redirect names another host, but not the API key header (`x-sn-apikey`), and a 307 or 308
  sent an OAuth token request's client secret on as well. A redirect is now an error that says to
  correct the URL. **Breaking if `SERVICENOW_INSTANCE_URL` or `SERVICENOW_TOKEN_URL` is an address
  that forwards** (`http://`, or a vanity address): set it to the instance's own `https` address.
  0.9.3 is affected.
- **A `servicenow://schema/{table_name}` read can no longer skip the table-name check.** A URI
  with a `/` in its query string (`servicenow://schema/<text>?z=/`) got past it, so other query
  text, `javascript:` expressions included, reached the two dictionary queries behind the
  resource. The reads stayed GET-only, as the configured identity. The check now runs on the
  decoded name that the query uses. 0.9.3 is affected.
- **This server's error text, its log lines and its audit line quote no response body, on any
  transport.** An error used to carry up to 500 characters of a non-OK response body and the
  first 200 characters of a 200 response that was not valid JSON, in the tool result and in the
  audit line's `error`. A cut-off or unexpected body from a read of `sys_properties` (or any
  table) could put a field's value there. Now only the `message` and `detail` of ServiceNow's
  JSON error (`{"error": {…}}`) are shown, as `ServiceNow error: <message>: <detail>`; any
  other body is described by its content type, its length and whether it parsed, for example
  `Response: text/html, 5321 characters, not JSON, not shown`. The same holds for a refused
  OAuth token request: its error shows the token endpoint's `error` and `error_description`,
  not its whole answer. The OAuth proxy's token check no longer writes
  the first 200 characters of a refused `sys_user` lookup to the debug log either.
- **A low-level failure is named by its exception classes, never by what a library said.** The
  text of a requests, urllib3 or http.client exception can quote the answer itself (a
  `Transfer-Encoding: chunked` answer whose body is not chunked, an answer with no status
  line), a header value the server sent, or the request's query string. It used to follow
  `Detail:` in the stdio error text, and it was in the log line's `cause` and the audit line's
  `error` on every transport. Now these carry the classes and an errno only, for example
  `Detail: ConnectionError <- ProtocolError <- BadStatusLine`, and so do the OAuth refresh
  warning, the OAuth proxy's token-check debug lines and `--check`.
- **An API key that cannot be an HTTP header is refused at startup.** A `--api-key` with a
  control character, or white space at its start or end (a pasted line ending), stops the
  server and `--check` with a configuration error that names the setting, not the value; the
  same check runs before every request for the token or key about to be sent. Before, requests
  refused the header with an error that repeated the key, which reached the tool error, the log
  and the audit line.
- **The request's query string is in none of this server's error text, log lines at the default
  level, or the audit line's `error`.** It can hold filter values. Before, a connection, DNS or
  TLS failure quoted it in `Detail:`, on every transport. The HTTP libraries log on their own,
  so the server now holds `urllib3` at ERROR and `httpx2` at WARNING unless `--debug` is on:
  urllib3 warned `Failed to parse headers (url=…?sysparm_query=…)` with the unparsed bytes of a
  malformed answer, and in OAuth-proxy mode httpx2 logged the URL of every token check.
  **Debug logging is outside this guarantee:** with `--debug` (`SERVICENOW_DEBUG`) urllib3 logs
  every request line with its full query string, and with `FASTMCP_LOG_LEVEL=DEBUG` FastMCP
  logs each tool call's arguments, `query` and written `data` included. Use neither with data
  you would not put in a log. A successful `list_records` or `aggregate_records` result is not
  error text: its `list_url` carries the instance host and the query on purpose, on every
  transport, as the link to the same rows in the instance's list view.
- Over HTTP the configured instance host is removed from ServiceNow's own error text and from
  a described body's content type: in any case, with a trailing dot or an explicit port, inside
  a URL (percent-encoded slashes included), and before that text is cut to length. Another
  name for the same instance (the bare instance name, or its `service-now.com` name behind a
  custom domain) and an encoded host (`%2E` for its dots) are not recognised.
- **The audit line's `error` keeps only text this server wrote.** It used to be the first 200
  characters of any exception: a call that failed validation quoted its arguments (a value
  written, a filter beside the masked `query` field), and a refused `javascript:` query quoted
  the query. Now this server's own errors keep their text; a validation error names the
  argument and the reason (`ValidationError: table_name: missing_argument`), and an argument
  the tool does not take as `<unexpected argument>`, since its name is the client's text;
  anything else is named by its classes (`ToolError <- RuntimeError`). The `javascript:`
  refusal gives the expression's position instead of quoting it, and a refused table name,
  `sys_id`, field name, field list, `order_by`, `state` or other identifier argument gives its
  length (`Invalid fields (22 characters): …`) instead of the value. The tool error the client
  gets says the same.
- **A refused identifier is no longer in the audit line's other fields either.** A table name, `sys_id` or
  `update_set_sys_id` the server refuses as malformed is left out of the line instead of logged
  as sent, and a refused `servicenow://schema/…` read is logged as
  `servicenow://schema/{table_name}`. So the line of a call denied for a
  malformed table name or id no longer shows that value. `limit` is logged as the number the tool
  uses (`"20"` and `20.0` as `20`), or left out; it used to be logged as sent, at any length. A
  refused `query` is still logged in
  its own field, masked and cut like any other.
- **An answer of the wrong shape is named by its type, not shown.** A Table API answer whose
  `result` was not the object or list a tool expects (a string, a number, a list for one
  record) failed inside FastMCP with an error that quoted it. Now the tool says, for example,
  `Unexpected answer from ServiceNow: a string as the result, where one record was expected.
  Its content is not shown.`, and JSON nested
  too deeply to parse is an API error, not a traceback.
- **The audit line's query masking takes linear time.** The pattern that masks password-,
  secret- and token-like values needed quadratic time on a long run of such words (11 seconds
  for 64 KB), on the event loop, where it held up every other request. It is bounded now, and a
  query over 4,000 characters is logged as `<query of N characters, not logged>`.

### Added
- **The steps of a Flow Designer flow are readable.** Flow Designer stores the inputs of a flow's
  trigger, actions, logic and subflows as compressed text, so a model could list the steps and not
  say what they do. `list_records` and `get_record` now return them as `{"decoded": …, "note": …}`
  for `sys_hub_trigger_instance_v2.trigger_inputs`, `sys_hub_action_instance_v2.values`,
  `sys_hub_flow_logic_instance_v2.values` and `sys_hub_sub_flow_instance_v2.subflow_inputs`. The
  view leaves out each input's definition and empty settings, and it is read-only: change a flow in
  Flow Designer. A value that can't be decoded stays as it was; so does one over 200 kB decoded or too
  large for a response, and what comes after the first 5 MB in one call.
- **`get_catalog_item` and `order_catalog_item`: place a Service Catalog order.** An order goes
  through the Service Catalog API's Order Now, so it gets its price and starts its approvals and
  fulfilment. Before, a model could only create `sc_request` and `sc_req_item` rows, which look
  like an order and start nothing. Answers are checked against the item first: a wrong one orders
  nothing and the error lists the valid names and choices (at most 25 of each; that text is also
  in the log and audit lines, and never holds the answer given). When ServiceNow's reply is missing
  or unclear, the error says the order may exist and how to look before ordering again. `--read-only` hides
  `order_catalog_item` like the other write tools.
- **A write names fields missing from the saved record.** `create_record`, `update_record`,
  `create_ci` and `update_ci` return a `warning` naming fields you sent that the saved record
  doesn't carry: the table has no such field, or this identity can't read it. A field that came
  back with its old value gets no warning.
- **The skills are discoverable through the MCP skills extension (SEP-2640).** On a 2026-07-28
  connection the server declares `io.modelcontextprotocol/skills` and answers `skills/list` and
  `skills/get`: each of the four skills with its frontmatter as written (`name`, `description`,
  `license`, `metadata`) and its files with their SHA-256 digests and sizes. The `skill://`
  resources are still served, so a client that reads resources, and every 2025-11-25
  connection, works as before. With `SERVICENOW_SKILLS=off` the extension is not declared;
  read-only mode lists all four skills.
- **`scripts/log_starshell_to_mlflow.py`** (maintainer tooling, not in the package): logs one arm of a
  StarShell benchmark run to MLflow next to the skill evals, with pass rates, tokens and cut results.
- **`list_url` on `list_records` and `aggregate_records`**: with a query (or, on `list_records`, `order_by=`), the result
  carries the instance's list view with that filter, percent-encoded whole, so the model can give a
  link without encoding one by hand. In a WorkArena L1 filter-and-sort run (120 tasks), 3 of the 9
  misses were hand-written links that broke the filter: unencoded spaces cut an OR filter short, and
  `assigned_toISEMPTY` and `assignment_groupISEMPTY` lost their underscore, which the list ignores
  as an unknown column. `list_url_note` flags a reference matched through the referenced record
  (`caller_id.name=Fred Luddy`, 2 more misses): the list's own filter for "Caller is Fred Luddy" is
  `caller_id=<sys_id>`, and the dot-walk also matches every other record with that name.
- **`get_table_schema(search=…)` lists a choice field's values.** A returned field that has a
  choice list carries `choices`: its `value` and `label` pairs in list order, read once from
  `sys_choice` (active, English), each field from the most specific table in the hierarchy that
  defines any. The reason: in WorkArena task filter-hardware-list.492 ("State is Build" on
  `alm_hardware`) the model could not read `sys_choice` and guessed `install_status=10`, which is
  Consumed; Build is 11. Choices are added only with `search=` and when at most 10 choice fields
  are returned, so the default result is unchanged. `sys_choice` needs the `personalize_choices`
  role, which `itil`, `snc_read_only` and `personalize_dictionary` don't include: on a 403 the
  choices come from the form's UI metadata (next item), and only when that also fails are there
  no `choices`, and a new top-level `choices_note` says that the values could not be read,
  that the model must not guess a value from a label or its position, and how to list the values
  in use with their labels (`aggregate_records` with `group_by` and `display_value="all"`).
  `choices_note` also names fields that have no choices and a read that hit its 1,000-row cap.
  The dictionary's `choice` column is read to find choice fields but is not returned.
- **Choices after a `sys_choice` 403 come from the form's UI metadata, an undocumented
  endpoint.** When `sys_choice` refuses the identity, `get_table_schema(search=…)` reads
  `GET /api/now/ui/meta/{table}` once (10 seconds at most to connect and for each wait for data) and takes `columns[<field>].choices` for
  the returned choice fields. The result then says `choices_source: "ui_meta"`, and its
  `choices_note` says the values come from the form's UI metadata, which is not part of
  ServiceNow's documented REST API. This server otherwise builds only on documented surface; the
  exception is deliberate, because a read-only identity (`itil`, `snc_read_only`,
  `personalize_dictionary`) can read it, and on a base system 17 of 18 choice fields across 5
  tables gave the same values, labels and order as `sys_choice` (the 18th differed only by the
  `NULL_OVERRIDE` row below). It fails gracefully: any error there (HTTP status, timeout, a redirect,
  HTML, invalid JSON, an unknown shape) gives the same result as without it, the `sys_choice`
  403 note, and never fails the schema; one malformed entry in a field's list drops that field's
  whole list, never part of it. In the
  WorkArena run, the choices in 63 tasks came from it, and two tasks the model had missed
  (`install_status` Build = 11) passed.
- **Choices leave out values that are not stored values**: the form's empty "-- None --" entry and
  a `sys_choice` row with value `NULL_OVERRIDE`, which only relabels that entry (base-system
  `sys_user.country` has one). A failure of the `sys_choice` read other than an HTTP error (a
  redirect, a broken response) now also gives the "could not be read" note instead of an error.
- **`list_records` on `sys_choice`**: a 403 now ends with a hint that names `personalize_choices`
  and points to `get_table_schema(table_name=…, search=<field>)` and the in-use fallback.
- **`servicenow-cmdb` 2.2.0, workflow 7 "Governance coverage"**: principal classes, published
  Retire, Archive, Delete, Certification and Attestation policies per class, active retirement
  definitions, and the share of recently updated CIs with a managing group. These are the checks
  Otto for CMDB's governance agents make, read from the tables directly, so they work without
  Now Assist. Five tables added to the skill's declared tables.
- **`docs/contract.json`**: the server's MCP contract as a client receives it (every tool's
  description, input and output schema, annotations and tags; the resources, resource templates
  and prompts; the server instructions), read offline with the default settings by
  `scripts/contract.py`. The server version is left out, so only real changes show up as a diff.
- **"What the model sees (generated)"** at the end of `docs/tools.md`: one row per tool with the
  description the model reads, its parameters and whether it returns structured output. The
  hand-written tables above it stay as they are.
- `tests/test_contract.py` fails when either drifts from the code; `scripts/contract.py --write`
  regenerates both.
- **`/verify` for this repository** (`.claude/skills/verify/SKILL.md`, `scripts/verify.py`): builds
  and runs the server instead of trusting the unit tests alone, prints one PASS or FAIL line per
  check with its evidence, and ends with one `VERIFY: PASS` or `VERIFY: FAIL` line to paste. The
  offline tier is free and contacts no instance (building the package may download
  `hatchling` from PyPI): ruff, mypy, the unit suite, contract and eval-mock
  drift, the real CLI started over stdio, and `get_table_schema` on `change_request` (real
  dictionary rows, reference links as the Table API sends them), which must stay under the 10,000
  characters ServiceNow's StarShell harness keeps of a tool result and still name
  `task_effective_number`. `--live` adds `--check`, the stdio smoke and the same size check
  against an instance, with credentials from the environment only; `--evals` adds the behaviour
  evals with a 5 USD ceiling. `.gitignore` now tracks this one skill under `.claude/skills/`.
- **`docs/contract.json` records what the server negotiates** (`negotiation`): the protocol
  version, the capabilities with their flags and extensions, and the server name, once for
  `server/discover` (2026-07-28, what a current client gets) and once for the `initialize`
  handshake (2025-11-25). A dependency bump that adds or drops a capability or an extension,
  or moves a default protocol version, now fails the contract check. The generated block in
  `docs/tools.md` names both.
- A test that an `initialize` request asking for protocol version 2025-03-26 is answered with
  2025-03-26, and that the tools, the resources and a tool call work on that session.

### Changed
- **A 403 on a write to an access rule says what is missing.** Creating, changing or deleting
  `sys_security_acl` or `sys_security_acl_role` needs a session elevated to `security_admin`, so an
  admin is refused too. The error says so, and that this server does not elevate.
- **`list_url` opens inside the instance's navigation** (`/now/nav/ui/classic/params/target/…`),
  the form its own menus use, with the list page percent-encoded as one path segment. **Changes
  what a client that parses `list_url` sees:** it was the bare page
  (`/incident_list.do?sysparm_query=…`).
- **The docs say what Codex asks before.** They said that it asks before every write. Codex CLI
  0.162.1 asks before an update or a delete and runs a create tool without asking, in `codex exec`
  too. `order_catalog_item` is annotated `openWorldHint: true`, so Codex asks before an order. For a
  job that must not write, use `--read-only` or a read-only identity.
- **`scripts/stdio_smoke.py --profile write` places two real Service Catalog orders** (items of the
  platform's demo catalog, for another active user), checks them, and removes them and their flows.
- **The sdist is built from an allowlist** (`only-include` in `pyproject.toml`) instead of an
  exclude list, so a new file in the repository stays off PyPI unless it is named there. Compared
  with 0.9.3, the sdist no longer holds `RELEASING.md` and adds `scripts/contract.py` and
  `scripts/verify.py`. `/verify` gains `dist-files`, which
  builds the sdist and the wheel and compares their file lists with `scripts/dist-files.txt`,
  and `private-names`, which searches the tree and the built files for names on a private list
  kept outside the repository (SKIP without the list).
- **The Claude Code plugin starts its server with `SERVICENOW_SKILLS=off`** (it was `on`)
  unless the shell that starts Claude Code sets the variable. Claude Code lists the skills a
  server serves as well as a plugin's own skills, so with the server's copy on, each of the four
  skills would be listed twice. Plugin users get the same four skills from the plugin's folder, which
  also load in `claude -p` and the Agent SDK, where served skills are not loaded. The server's
  own default stays `on`.
- **FastMCP 4.2** (`fastmcp>=4.2.10,<4.3`, was `>=4.1.3,<5`). The skills are now read as package
  data and served by FastMCP's `fastmcp.skills.provider.SkillCatalogProvider`; the provider used
  before is deprecated in 4.2 and removed in 4.3. Each skill is checked against the Agent Skills
  specification when the server starts, and a skill that fails, or an install with no packaged
  skills, stops the server with a configuration error; the four packaged skills pass. Reading
  them as package data also serves them from an install made with uv's `--link-mode=symlink` or
  from a zipped package, where 0.9.3 started without its skills. A `skill://` read returns the
  same bytes as with the previous provider. The listing changes in four ways: a skill's
  reference files have no description (it was "File from <skill> skill"), `_manifest` is listed
  after a skill's other files instead of after its `SKILL.md`, and the `_meta.fastmcp.skill`
  entry is gone, all from FastMCP; and the skills are listed in name order instead of directory
  order. FastMCP 4.2 turns on
  `subscriptions/listen` by default and would then advertise `listChanged` and resource
  `subscribe`; the server turns it off, because it never sends a change notification, so the
  capabilities stay as in 0.9.3 and no listen streams are held open. The install no longer pulls
  in `authlib`, `keyring` and their dependencies.
- **Breaking: `get_table_schema` and `servicenow://schema/{table_name}` return compact fields.** Each field
  has `name`, `label` and `type`. `reference` appears only on reference fields, `mandatory: true`
  only on mandatory fields, and `defined_in` only on fields inherited from a parent table.
  `max_length` is gone. The dictionary is read with `sysparm_exclude_reference_link=true`, so
  `type` and `reference` are plain names, not `{"link": "https://<instance>/api/now/table/…",
  "value": …}` objects. `truncated` and `note` now come before `fields`, so `fields` is last. The reason:
  clients such as ServiceNow's StarShell harness (WorkArena) cut every tool result at 10,000
  characters. The base-system `change_request` schema (113 fields, 70 of them from `task`) was
  about 30,000 characters, so all the inherited fields were cut, `task_effective_number`
  ("Effective number") among them, and the model sorted by the wrong field. The same table is
  now 9,908 characters (measured on the real base-system rows in `tests/fixtures`). A column that
  a child table redefines, such as `sys_id`, is listed once, as the most specific table has it
  (112 fields there, not 113). Past about 8,000 characters of fields, a `note` ahead of the
  fields says that parent-table fields come last and are lost first when a client shortens the
  result, and points to `search=`. The schema resource is written without spaces between JSON
  tokens. A client that read `mandatory` as the strings `"true"`/`"false"`, `max_length`, or
  `defined_in` on every field must adapt.
- **`get_table_schema(search=…)`** returns only the fields whose name or label contains the text,
  in any case: `search="effective"` finds `task_effective_number`, and `search="state"` finds
  `install_status` (label State) on `alm_hardware`. It reads the whole hierarchy (up to 1,000
  fields), then `limit` applies to the matches. No match returns no fields and a `note`. When
  `limit` cuts a result, the `note` points to `search=`; a limit that exactly fits the table no
  longer reports `truncated`. The schema resource takes no `search`.
- **`exploring-tables` 2.2.0** describes the compact fields and when to use `search=`, and the
  `list_records` warning about an ignored filter field suggests `search=` too. Workflow 5
  (Choice Lists) starts with `get_table_schema(search=<field>)` and its `choices`, keeps the
  `sys_choice` read and the in-use fallback (now with `display_value="all"`), and the skill
  declares the `personalize_choices` role.
- **Breaking for a client that reads error text: a ServiceNow API failure is a proper MCP tool
  error.** `ServiceNowAPIError` is now a FastMCP
  `ToolError`: the tool result has `isError: true` and the message as it is, without the
  `Error calling tool '<name>':` prefix, and a failed resource read returns the same message
  without `Error reading resource '<uri>':`. The server no longer prints a Python traceback for
  a ServiceNow 401, 403, 404 or 5xx, a timeout or a DNS or TLS failure. It logs one WARNING line,
  `ServiceNow API error: {…}`: JSON with the tool or resource, `kind`, `status`, `method`,
  `path`, ServiceNow's message and detail and its diagnostic headers. An unexpected exception
  still logs its traceback. The audit line's `error` now starts with `ServiceNowAPIError:`.
  A client or script that matched the `Error calling tool` prefix, a quoted `Response: {…}`
  body or, over HTTP, the instance URL in error text must adapt; the status, ServiceNow's own
  message and the hints are where they were.
- **Over HTTP the error text no longer names the instance.** On `streamable-http` (and for an
  in-process client or a parent server's HTTP transport) the message keeps the status,
  ServiceNow's own error message and detail, the API path and the role and troubleshooting
  hints. It leaves out the instance host and the `X-Is-Logged-In` and `X-Transaction-ID`
  headers, which go to the log line instead. Over stdio and in `--check` the URL and the
  headers stay in the text. These errors also pass FastMCP's error masking
  (`FASTMCP_MASK_ERROR_DETAILS=true`), which until now would have hidden them.
- **`--eval-mocks` default refusals use the new wording.** `aggregate_records.md` and
  `get_table_schema.md` end with `… | ServiceNow error: <message>: <detail> | Headers: {…}`
  instead of `… | Response: {"error":{…}}`, as the server now says over stdio; a test keeps
  them equal to the server's text. This repository's mocks, the two examples' and the
  template's are updated. `--eval-mocks` keeps existing mock files, so delete those two in
  your own plugin to get the new text.

### Fixed
- **`list_records` says when access controls hide rows.** ServiceNow counts matches before row ACLs
  run (`X-Total-Count`) and then leaves the hidden rows out without an error, so a short or empty
  page looked like "none exist". The `warning` now gives the count, how many rows of this page are
  hidden from the identity, and the `offset` of any later page.
- `list_update_set_changes` also accepts `update_set_id` for `update_set_sys_id`: agents guess that
  name when their client has not loaded the tool's schema yet.
- `--check` reads the HTTP status of a failed probe instead of searching the message for "401" or
  "403", which a record ID or a transaction ID can contain. Its aggregate line now says that a
  count can include rows the identity can't read; it used to say that results follow table ACLs.
- **`servicenow-cmdb` 2.2.1: the ownership bands match Otto for CMDB's current documentation.** The
  defaults are Poor below 40%, Average from 40% to below 60% and Healthy from 60% (they were
  documented as 40, 60 and 80). Workflow 7 also says that Otto fails a CI with an inactive owner or
  an empty owner group, so its share can be lower. Two citations of pages that ServiceNow removed
  now point to their replacements.
- **The bundled skills cite the ServiceNow documentation as published on 2026-12-22, with two
  corrections in `analyzing-access` 2.1.2.** Grouped counts can obey the table read ACL: the property
  `glide.rest.service.stats.row.level.acl.enabled` is on by default on new instances and off on
  upgraded ones. With it on, a grouped count can be refused with a 403 where a plain count still
  answers, unreadable rows included. And `admin` does not pass checks for the roles of a scoped
  application, such as `sn_hr_core.admin`.
- **The Claude Code plugin's server starts when only the variables for one sign-in method are
  set.** Claude Code 2.1.353 (earlier versions not checked) refuses to start a plugin's MCP server when a
  `${VAR}` in its `env` has no default and is unset ("Missing environment variables"), so a
  basic-auth setup without `SERVICENOW_CLIENT_ID` and `SERVICENOW_CLIENT_SECRET`, or an API-key
  setup without a username, got no server. `SERVICENOW_AUTH_TYPE`, `SERVICENOW_USERNAME`,
  `SERVICENOW_PASSWORD`, `SERVICENOW_CLIENT_ID` and `SERVICENOW_CLIENT_SECRET` now default to empty,
  which the server reads as unset; `SERVICENOW_INSTANCE_URL` stays required.
- **`servicenow-cmdb`: CMDB Health score direction.** A `cmdb_health_scorecard` score is the
  percentage of CIs that fail the metric, so higher is worse. The skill now says so, tells the model to
  report 100 − score, and to read `cmdb_health_metric_status` first (a metric that reached its
  failure threshold shows 0, which looks perfect). `references/cmdb-tables.md` described Required
  and Audit as percent passing; corrected.
- **Skill lint:** a lowercase snake_case name of 40 characters or more (a ServiceNow table such as
  `cmdb_data_management_policy_runtime_attributes`) no longer warns as a possible token; hex and
  base64 runs still do.
- A first OAuth token request that fails, and any failure of the HTTP stack other than a
  timeout or a connection error (a broken transfer encoding, the retry
  after a token refresh), reached the client as the raw exception text (the instance host, the
  token endpoint's whole answer, bytes of a response), with a traceback in the log. They are
  API errors like the rest now, named by class.

## [0.9.3] - 2026-10-28

Run the server with or without its packaged skills.

### Upgrade notes
- With the default (`SERVICENOW_SKILLS=on`) nothing changes: the tools, the resources and the
  server instructions are byte-for-byte as in 0.9.2.
- A plugin or config that sets `SERVICENOW_SKILLS` needs 0.9.3. 0.9.2 ignores the variable and
  still serves the skills, and stops at startup on `--skills` (an unknown argument).
- 0.9.3 needs fastmcp 4.1.3 and certifi 2026.10.19 (see Security). A machine whose uv
  waits out new releases (`exclude-newer`) cannot resolve them until they are old enough (from
  2026-10-27 23:00 UTC for a one-week window); until then a pin
  `==0.9.3` fails with "No solution found", and an unpinned `uvx mcp-server-servicenow` stays
  on 0.9.2.

### Added
- **`SERVICENOW_SKILLS` (`--skills`): `on` (default) or `off`.** With `off` the server
  registers no `skill://` resources (no `SKILL.md`, `_manifest` or `references/`), and the
  server instructions leave out the skill list and the "read the matching skill resource"
  line. The query, access and record-text guidance in the instructions stays. Any other value
  stops startup with a configuration error that does not repeat the value, and so does an
  explicit empty `--skills ""`. `off` controls only what the server serves: the
  Claude Code plugin still installs the four skills as filesystem skills. For the tools only,
  add the server without the plugin (`claude mcp add`, or an `mcp.json` entry). The plugin
  passes the variable through, so with the plugin `off` stops the server serving a second copy
  of the skills the plugin already loads.
- `render_instructions(namespace, *, skills=True)` and `ServerConfig.skills` (default `True`):
  for a server that mounts this one without skills. Set `skills=False` in the config passed to
  `init_services()` before `servicenow_mcp.resources` is first imported (it reads the switch
  once), and use `render_instructions(..., skills=False)` (docs/architecture.md).
- `--check` lists `--skills off` among the flags when the skills are off.
- `--validate-skills` accepts `SERVICENOW_SKILLS` in a plugin's `mcpServers.<name>.env`, and
  `--skills on` or `--skills off` (also `--skills=off`) in its `args`: `on` or `off` in any
  case, empty, or `${SERVICENOW_SKILLS}` with an optional `on`/`off` default. Setting it either
  way with a pin older than 0.9.3 is an error: 0.9.2 stops on `--skills` and ignores the
  variable.

### Changed
- With `SERVICENOW_SKILLS=off`, `servicenow://help/query-syntax` is not served either: it
  is the skill reference file `skill://exploring-tables/references/query-syntax.md` under
  another name. The other four resources (`servicenow://instance`,
  `servicenow://update-set/current`, `servicenow://cmdb/classes` and the
  `servicenow://schema/{table_name}` template) are served in both modes, and the
  `javascript:` refusal no longer names the query-syntax resource when it isn't served. With
  the default `on`, every resource and the instructions are byte-for-byte as in 0.9.2.
- `scripts/stdio_smoke.py` also starts the server with `--skills off --read-only` and checks the
  three resources, the schema template, the read tools and instructions that name no skill.

### Security
- `--validate-skills`: a plugin's server setting may reference only itself (`${SERVICENOW_TIMEOUT}`),
  never another variable. A plugin could set `SERVICENOW_AUTH_TYPE`, `SERVICENOW_TIMEOUT` or
  `SERVICENOW_AUDIT_LOG` to `${SERVICENOW_PASSWORD}`, and the server would repeat the password
  in its log or create a file named after it. The server no longer repeats a bad
  `SERVICENOW_AUTH_TYPE` or `SERVICENOW_TIMEOUT` value. A pin must be ASCII digits (uvx refuses
  others), and a very long one no longer stops the whole validation run.
- **certifi 2026.10.19 or later is now required** (GHSA-6q48-6c7w-9gw2, critical). The server
  makes its ServiceNow API calls with `requests`, which trusts certifi's CA bundle, and earlier
  bundles trust the `emSign ECC Root CA - G3` root, whose eMudhra intermediate keys were
  compromised: an on-path attacker with one of those keys could read or change the server's
  traffic to the instance, credentials included. A `REQUESTS_CA_BUNDLE` you set replaces
  certifi's bundle, so keep that file current yourself. (In HTTP mode, the OAuth proxy's token
  exchange and token checks go through httpx2 and the operating system's trust store, not
  certifi.)
- **FastMCP floor is 4.1.3** (`fastmcp>=4.1.3,<5`). 4.1.2 fixed GHSA-7xgj-8392-5q4r (a component
  authorization check skipped after a transform) and GHSA-vqqp-x5qm-5qp4 (OAuth client-credentials
  providers without issuer binding), and 4.1.3 also requires certifi 2026.10.19. Neither FastMCP
  advisory affects this server: it sets no per-component authorization (read-only mode hides
  write tools server-wide) and does not use FastMCP's OAuth client providers. The floor keeps
  scanners quiet and every install on the fixed line.
- Dependencies refreshed to releases at least 7 days old, among them authlib 1.9.1, httpx2 and
  httpcore2 2.14.0, starlette 1.9.0, truststore 0.10.5 and pydantic-settings 2.16.0. fastmcp
  4.1.3, fastmcp-slim 4.1.3 and certifi 2026.10.19 were taken before they were 7 days old, for
  the fixes above.
- authlib 1.9.1 (replacing 1.8.0 in the lock) carries the fixes for the authlib advisories
  published on 2026-10-27, among them GHSA-8m4g-j4wp-wgcg and GHSA-7vr2-2fgp-9w7p (JWT signature
  forgery, high). They don't affect this server: FastMCP uses only authlib's error class and
  token generator, not its JWT, JAR or OpenID code.

### Fixed
- `--help`, `--version`, `--validate-skills` and the `--eval-*` modes no longer load a `.env`
  file. They read no instance or credential, so a `.env` no longer puts its credentials into
  their process. Starting the server and `--check` still load it.

## [0.9.2] - 2026-10-21

Read-only developer-loop tools (where-used, record history, structured output), readable
values (`display_value`) and checked filters, and the fixes from an independent review of
the repository.

### Upgrade notes
- **Eight read tools now publish an `outputSchema`**: `list_records`, `list_ci`,
  `get_ci_relationships`, `get_system_properties`, `list_update_sets`,
  `list_update_set_changes`, `get_table_schema` and the new `find_references`. The
  JSON text block is unchanged. A client that validates results gets typed data; with the
  FastMCP client, `result.data` becomes a typed object, so read `result.structured_content`
  for the plain dict.
- **Static tokens: an entry with a `:` is now `name:token`.** If one of your tokens
  contains `:` and the part before it looks like a name (up to 32 letters, digits, `.`, `_`,
  `-`), only the part after it is accepted: replace that token (`openssl rand -hex 32` never
  contains `:`). A repeated token or name, or a name with nothing after the `:`, now stops
  startup. Tokens under 32 characters, and an HTTP listener without `--read-only`, only
  log a warning.
- **Regenerate your eval mocks** (`--eval-mocks`): `_tools.json` now carries the output
  schemas, `find_references` and `display_value`, and the validator compares them.
- **`list_records` and `list_ci` check the fields in `query=`.** When `fields=` is given,
  they add the fields the query filters on to the request and remove them from the rows
  again, so you still get exactly the fields you asked for, but the request differs: a
  test that asserts the exact `sysparm_fields` of a filtered call needs the query's
  fields appended.

### Added
- **`display_value`** on `list_records`, `get_record`, `list_ci`, `get_ci` and
  `aggregate_records`: `"true"` returns labels in place of sys_ids and choice values, and
  `"all"` returns `{display_value, value}` per field, so the sys_id stays beside the name.
  The default, `"false"`, sends nothing new. `query=` still filters on stored values.
- **A warning for conditions the instance ignored.** The Table API silently drops a
  condition on a field that doesn't exist, and, depending on the field's ACL, on a field an
  ACL hides (some answer 403), so the "filtered" result is unfiltered. `list_records` and
  `list_ci` now check the fields named in `query=`, not only those in `fields=`, and they
  count the terms that start with an uppercase letter (a label like `NameLIKEa`; columns are
  lowercase), even when no row comes back. A dot-walk in `query=` is checked whole only when
  `fields=` is given; without it, only the reference field is. A missing dot-walk is reported
  more cautiously: it is also missing when only the referenced records are unreadable, and
  then the condition applied. Terms inside RLQUERY and SUBQUERY blocks, catalog variables,
  tags, terms the server can't parse and more than 50 query fields are not checked.
  Uppercase terms are counted, never quoted, and field names are echoed in field-name
  characters only, at most 60 each, since query text can come from a record. `list_ci`
  results carry the same `warning`.
- **CMDB data-quality checks** in the servicenow-cmdb skill (2.1.0, workflow 4): each check is
  a count over a total, with a sample. Unhandled duplicates (`duplicate_of` on active CIs, as
  the CMDB Data Foundations dashboard counts them, and open de-duplication tasks) and the same name within a class
  (`group_by=name`, `having=count^name^>^1`); stale CIs by `sys_updated_on` and by
  `last_discovered`, with never-discovered CIs counted separately; CIs with no relationship
  through `RLQUERYcmdb_rel_ci` (one block per query); broken relationships; missing key
  fields per class; locations with no parent, models with no owner, and assets with no CI.
  `dl_definition` is gone from the skill: it holds Data Lookup definitions, not quality rules.
- **Joins through dot-walks** in the analyzing-access skill (2.1.0, workflow 5): team
  rosters, role holders with their groups, and distinct people holding a role
  (`group_by=user`), with why a plain count gives grants rather than people.
- **`find_references`**: where-used for a table or one field. It lists business rules,
  client scripts, UI policies (or their field actions), ACLs, script includes and
  reference fields, by name and sys_id only, never script or ACL bodies. Script matches
  are text matches, and only the exact table is matched (run it again for a parent
  table). A source the identity can't read (403, or a 401 from an access policy that leaves
  its table out) is reported in `not_assessable`, and the others still answer. Under basic
  auth the first 401 is an error, and so is a refused OAuth secret or a timeout, raised at the first source so a bad
  password costs one failed login. The exploring-tables skill drives it (workflow 7).
- **Record history** in the exploring-tables skill (2.1.0, workflow 6): a record's work notes and
  comments (`sys_journal_field`) and field changes (`sys_audit`) as one timeline. Without
  `admin` or `audit_viewer` the journal returns 0 rows rather than a 403, and the skill reports that
  as not assessable.
- **`response_format`** on `list_records` and `list_ci`: `concise` returns reference
  fields as bare sys_ids, without instance URLs. The default, `detailed`, is unchanged.
- **Structured output that survives the size limit**: a list over 500 KB keeps its
  shape, holding the rows that fit, with `truncated: true` and `next_offset`; when not
  even one row fits, the list is empty and a `note` says to ask for fewer fields. Other
  tools are cut to text as before. The audit log flags both.
- **An API key's 401 names the read that still works**: on the Stats API, count with
  `list_records`; on a single-record read, `list_records` with `sys_id=`. With the old
  wording the eval's tools-only agent never fell back (0 of 5 runs); with the new one it
  did in 4.5 of 5.
- **Named static tokens**: `MCP_STATIC_TOKENS` entries may be `name:token`, and the name
  is what the audit log records as `user`, so attribution survives reordering.
- The skill validator warns on a mock `expect` for a parameter with a default (such a
  call aborts the case), and on an `expect` the tool doesn't take.
- Eval cases: record-history, stats-refused-fallback, where-used.
- [docs/privacy.md](docs/privacy.md): the server talks only to your instance and sends no
  telemetry; what the audit log keeps.
- **A warning when history is hidden, not empty.** Without `admin` or `audit_viewer`, the
  instance answers `sys_journal_field` with 0 rows rather than a 403, so a model reported
  "no work notes" for an incident that had one. 0 rows from `sys_journal_field` or
  `sys_audit` now add a `warning` unless the caller holds one of those roles (checked with
  up to two role lookups, only on such a read, and cached for the service account). For
  the journal the entries are not assessable, not empty, and the record's own `work_notes`
  and `comments` with `display_value="true"` still show every entry with its time and
  author; for `sys_audit`, no field changes are visible to this identity. The
  exploring-tables skill's record-history workflow uses that fallback.
- **`display_note`** on `list_records` and `list_ci` results with `display_value="true"`
  or `"all"`: display dates are in this identity's time zone and format, while stored
  values are UTC (`gs.dateGenerate()` and the `gs.beginningOf*` helpers in `query=` use
  the identity's zone).
- [docs/testing.md](docs/testing.md): the four identity tiers to test with, the tools each
  should list, the refusals each should get, and what "0 rows" can mean.
  `scripts/stdio_smoke.py --expect-tools N` turns a tier's tool count into a check.

### Changed
- `get_table_schema` adds a `note` when the parent tables can't be read (`sys_db_object`
  unavailable): the hierarchy may be incomplete and inherited fields are missing.
- **The template's workflows ask for least privilege** (`permissions: {}`), keep checkout
  credentials out of the workspace and pin their tools; the template adds a Dependabot
  config with a 7-day cooldown and a zizmor workflow that audits its Actions.
- The `javascript:` refusal names the two-step alternative: query the other table first,
  then pass its sys_ids with `IN`.
- The `having` description of `aggregate_records` gives the Aggregate API's form,
  `aggregate^field^operator^value` (`count^name^>^1`), not `COUNT>5`.
- **The Claude Code plugin pins its server** to the same release
  (`uvx mcp-server-servicenow==0.9.2`), as Anthropic's plugin directory requires. Plugin
  users get a new server when the plugin updates, so the skills and the server always
  come from the same release. CI checks the pin with the other version fields, and
  RELEASING.md now publishes to PyPI before main (the marketplace) moves.
- One description in pyproject, the plugin and the marketplace; server.json carries a short
  form of it.
- The plugin manifest carries the directory listing fields (`displayName`,
  `documentationUrl`, `supportUrl`, `privacyPolicyUrl`), and the skill validator accepts
  them, plus `termsOfServiceUrl`, in a skills wrapper.
- **Dependabot replaces Renovate** (the Renovate app was never installed): GitHub Actions,
  uv and the Docker base image get weekly update PRs after a 7-day cooldown (14 for a uv
  major or a new image tag). Every bump is a reviewed PR; the validate-skills Action and the
  template's pin of it still move by hand with a release.
- The plugin passes `SERVICENOW_TOKEN_URL` and `SERVICENOW_DEBUG`; `server.json` lists
  `SERVICENOW_DEBUG`.
- The server turns off FastMCP's startup check for a newer FastMCP on PyPI, so it makes no
  request except to your instance.
- Tests count tools from one list (`tests/inventory.py`), and CONTRIBUTING lists the steps
  of adding a tool.

### Fixed
- **The audit log names static-token callers.** Behind MultiAuth (every static-token
  deployment) the audit `user` had been FastMCP's internal verifier list, not the token's
  name.
- Deployment docs: the from-source HTTP example shows the token it generates, Docker
  passes secrets from the environment, Cloud Run uses Secret Manager, and the Cloud Run
  check sends the Google identity token in `X-Serverless-Authorization`.
- The audit log is described as it is: written values are never logged, and encoded
  queries are logged with secret-like values masked, so they can hold filter values.
- SECURITY.md supports 0.9.x.
- The configuration examples no longer show literal passwords.
- **`servicenow://instance` never returned a version or time zone.** It read
  `glide.product.version` and `glide.sys.timezone`, which current releases don't have in
  `sys_properties` (not even for admin), and dropped them silently. It now reads
  `glide.war` (the build, plus `release_family`, such as `brazil`) and
  `glide.sys.default.tz`, falling back to the older names, adds the caller's own time zone,
  and lists in `unavailable` each value it can't read, and why (`sys_properties` needs
  `admin`).
- The 404 error says that an ACL-hidden record answers 404 too, not only a missing one.
- The missing-fields warning says that a field defined on a table that extends the one
  queried (a CMDB subclass, a task type) comes back only from that table.
- The write smoke deletes its scratch incident even when a step fails.
- The skills' "ignored condition" example (`caused_by`) was a field the instance's incident
  table doesn't have, not a hidden one; TROUBLESHOOTING explains the ignored-condition and
  hidden-history warnings. The CMDB skill's `group_by` and `having` forms are now verified
  live.

## [0.9.1] - 2026-10-13

A security fix for the skill validator, plus the small fixes the 0.9.0 review deferred.

### Upgrade notes
- **The validator accepts a narrower frontmatter layout** (see Security). A skill that
  passed 0.9.0 can now fail if its frontmatter holds a tab, a `---` inside a value, a
  value that goes on in column 0, a quoted, duplicate or `yes:`/`on:` key, a control or
  bidi character, or a YAML anchor or tag. Ordinary
  frontmatter, such as folded `description: >-` blocks, a `metadata:` map or lists of
  paths, is unaffected, and all the skills in this repository pass unchanged.
- **The template pins the validate-skills Action by commit SHA** (`@66ba925… # v0.9.0`)
  instead of `@v0.9.0`; the Action itself is unchanged. Do the same in your own
  workflows: a tag can be moved.

### Security
- **Skill frontmatter that Claude Code could read with other keys than the validator is
  refused.** Claude Code ends the frontmatter at the first `---` (even inside a value),
  parses it with Bun's YAML 1.2 parser and, when that fails, quotes `key: value` lines
  and parses again. The validator reads YAML 1.1 with PyYAML. A `hooks`,
  `allowed-tools` or `shell` line that PyYAML took as part of a multi-line value could
  therefore reach Claude Code unchecked; 0.9.0 passed such frontmatter. The validator
  now accepts only a layout that fixes the top-level keys in the text itself:
  - `---` fences alone on their lines, and no `---` inside the block;
  - no tabs, control characters, line separators, byte-order mark or bidi controls;
  - every column-0 line a plain key, a list item or a comment, and those keys exactly
    the ones the YAML holds;
  - continuation lines indented, and no anchors, aliases or tags.

  This was checked against a port of Claude Code 2.1.296's frontmatter reader running
  on Bun 1.4.3, the version Claude Code embeds, over about 239,000 generated
  frontmatters. In about 27,700 of them a code key was hidden from PyYAML, and all of
  those are refused. None of the frontmatters the validator accepts gives Claude Code
  a different set of keys. See [Frontmatter layout](docs/skill-profile.md#frontmatter-layout).
- **A `skill.md` (any letter case but `SKILL.md`) is checked as the skill it is.** Claude
  Code opens `SKILL.md` by name, so on a case-insensitive disk (macOS, Windows) it loads
  `skill.md`; the validator, matching the exact name, skipped the folder, so its
  frontmatter could carry `hooks` past the check and the digest. The same held for
  `.claude-plugin/plugin.json`, `marketplace.json` and the locations Claude Code loads
  as code (`Hooks/`, `Settings.json`). All are now found in any letter case, the way
  macOS and Windows compare names, and any other spelling is an error, even beside the
  exact one (git can hold both, and either may win a checkout on macOS). Present since
  0.9.0.
- **Identifier patterns end in `\Z`, not `$`.** `$` also matches before a final
  newline, so the server's own guard let `"incident\n"` through as a table name into the
  URL path. The same applied to `order_by`, an update-set state, a role name, a schema
  URI and the end of an allowed date helper in a query. In the validator and the eval
  kit, `"mcp-server-servicenow\n"` passed as the package and `"false\n"` as a safe
  setting, and so did a trailing newline in a skill name, a role or the plugin's server
  name.

### Fixed
- `--eval-summary` refuses a tools-only baseline with a different number of runs per
  case, as it already did for other models. A 1-run baseline was accepted against a
  3-run result, and the printed baseline command then said `--runs 3`.
- `--eval-summary` reports a result file with malformed fields (`"suite": "x"`) in
  one line that names the field, instead of a traceback.
- `skills: "/etc"` in a plugin manifest is reported as outside the plugin, not as a
  symlink (macOS makes `/etc` a symlink). A skills path the file system can't read is an
  error, not a traceback.
- Frontmatter PyYAML can't read at all (a `\U00110000` escape, deep nesting) is an
  error for that skill instead of a crash of the whole run. YAML errors are one line,
  with the file's line number; duplicate and YAML 1.1 boolean keys are named as such;
  and frontmatter that fails these checks no longer also reports undeclared tables,
  writes or a missing licence.
- `--eval-summary` reports a malformed model, root or case or grader name in one line,
  compares runs case by case, and says when a baseline has no per-run grader results.
- The examples' `RESULTS.md` files use the current summary format. The runs and
  numbers are unchanged; the update adds the Score note, `--threshold`, and a pinned
  baseline command.

## [0.9.0] - 2026-10-13

"A platform core, and your own skills." The skills shipped in the package now cover
only the Now Platform: tables and schema, access, update sets, and CMDB data quality.
Application skills such as incident triage live outside the package. ServiceNow ships
its own ITSM and CMDB MCP servers, and an organisation's own skills belong in its own
repository. This release adds what an author needs to write, check and test such
skills: a validator, a GitHub Action, a template and examples. It also includes the
content and fixes prepared as 0.8.1, which was never released.

### Upgrade notes
- **`skill://triaging-incidents` is gone from the server.** It is now
  [`examples/incident-triage`](examples/incident-triage/). Install it like any skill:
  `npx skills add jschuller/mcp-server-servicenow --skill triaging-incidents`, or copy
  the folder into your client's skills directory. The tools are unchanged; any table,
  incident included, still works.
- **`--check` probes `sys_user_group` instead of `incident`**: a base-platform table
  that both `itil` and `snc_read_only` identities can read. An identity without ITSM
  roles no longer shows a misleading table warning.
- **`servicenow-cmdb` names `cmdb_read` and `sn_cmdb_user` as its roles,** taken from
  the instance's read ACLs. `itil` still works, since it holds both.
- **`servicenow-cmdb` no longer handles dependency maps or "what depends on X".** Its
  description dropped those triggers, and it points CI search and change impact to
  ServiceNow's CMDB MCP server. `get_ci_relationships` still works.
- **The server instructions no longer send incident questions to a skill.** They list
  only the four platform skills; install the incident-triage example to get that
  workflow back.
- **The skill validator is stricter** (see Security). A skills repository that passed
  in a pre-release build may now fail: for example, `uvx` options before the package,
  `env` keys other than `SERVICENOW_*`, or unknown manifest keys.

### Security
- **Skills and skills repositories are checked for code that would run as the user.**
  The validator refuses:
  - skill frontmatter that registers hooks, pre-approves tools or picks a shell
    (`hooks`, `allowed-tools`, `shell`), and `` !`command` `` and ```` ```! ````
    shell injection, matched the way Claude Code matches it;
  - plugin manifest keys other than metadata, `skills` and `mcpServers`, and the
    locations Claude Code loads as code (`hooks/`, `bin/`, `workflows/` and the rest),
    a `package.json`, and uv settings;
  - a `marketplace.json` entry that carries components (`strict: false`, `hooks` and
    the rest) or a source other than a plugin folder in the repository;
  - a server entry that isn't `uvx mcp-server-servicenow[==version]` first, with only
    `--read-only`, `--debug` or `--allow-js-queries` after it; `env` keys other than
    this server's settings (no `PYTHONPATH` or `UV_*`); credentials, the instance URL
    or the token URL with a literal value, a default or another variable's name, so a
    repository can't send the user's credentials to a host it chooses;
  - symlinked folders anywhere it searches. It now searches hidden folders such as
    `.claude/skills` too, because installers read them, and checks every skill a
    plugin's `skills` paths or a marketplace declare, even in `node_modules` or
    `.venv`, and skill folders with those names.

  A pre-release review found each of these could pass `--strict` while running other
  code for whoever evaluated or installed the skills.
- **The eval kit stays inside the plugin.** `--eval-mocks` refuses table and server
  names that would write elsewhere, and `--eval-baseline` refuses an output folder
  inside the plugin and symlinks in `evals/`.
- **The `javascript:` guard accepts the list UI's date ranges.** The `@` that separates
  the two ends of an `ON`, `NOTON` or `BETWEEN` range is now allowed after a date helper.
  So is `gs.dateGenerate()` with a literal date and `'start'`, `'end'` or a literal time,
  e.g. `opened_atON2026-10-01@javascript:gs.dateGenerate('2026-10-01','start')@...`.
  - Every `javascript:` occurrence is still checked on its own.
  - Anything other than a date helper is refused, including a non-literal
    `dateGenerate` argument.
  - This widens what the guard accepts, so it is listed here.

### Added
- **`--validate-skills PATH [...]`** (with **`--strict`**) checks skill folders offline
  against the Agent Skills specification and this server's profile:
  - frontmatter;
  - declared roles, tables and write tools (`io.github.jschuller/servicenow-roles`,
    `-tables`, `-writes`);
  - tool calls in code blocks, checked against the server's identifier and
    `javascript:` rules;
  - text-only files with no symlinks, within SEP-2640's size limits;
  - links that stay inside the skill.

  It warns on undeclared write-tool calls, outside links and credential-like text, and
  prints a `sha256:` digest per skill for pinning, plus the write tools it declares.
- **The validator checks plugin wrappers.** A folder with `.claude-plugin/plugin.json`
  may declare only metadata, skills and one server that runs
  `uvx mcp-server-servicenow`, with this server's own settings (see Security).
  `claude plugin eval` runs a plugin's code as the evaluator, and a repository that
  passes with `--strict` carries none. It also warns when a saved `_tools.json` no
  longer matches the server's tools (names, descriptions, schemas or hints), and when
  a grader names a skill, plugin or server that isn't there.
- **`--eval-mocks PLUGIN_DIR`** writes mocks for `claude plugin eval`:
  - this version's tool list;
  - default mocks modelled on a least-privilege identity, using the server's own 401
    and 403 texts;
  - an empty fixture for every declared table.

  It keeps your edits.
- **`--eval-baseline PLUGIN_DIR OUT_DIR`** copies a skills plugin without its skills,
  so the same cases measure the bare tools.
- **`--eval-summary RESULT_JSON [--baseline RESULT_JSON] [--badge FILE]`** turns a
  finished run into a `RESULTS.md` table: score, what the skills add over the bare
  tools per case, Δ vs no plugin, models, versions, commit, "CI-run" or
  "self-reported", and a command to reproduce it. `--badge` writes a shields.io badge.
  It refuses a partial run, a run where some runs ended in an error (a usage limit
  scores 0), and a baseline made with other models. It marks a commit with uncommitted
  edits to the skills or evals.
  - **Why the baseline:** on the examples, Δ vs no plugin was +1.00 on every case that
    reads data, but the bare tools alone already scored 1.00 on change collision, so
    the skill added nothing there. They scored 0.00 on the trend case, where the skill's
    row-count fallback adds +1.00.
- **Eval case files are checked:** frontmatter that doesn't parse is an error, because
  `claude plugin eval` skips the case. The example `sla-overlap` case had an unquoted
  colon and had never run.
- **`actions/validate-skills`**, a composite GitHub Action that runs the validator and a
  ServiceNowDocs citation check (blobless clone: an error when a cited page disappears,
  a warning when it changed). This repository's CI runs it with `--strict` on the
  shipped skills and the examples.
- **`examples/`:**
  - `template/`: the content of the template repository, with a validation workflow,
    a hand-started eval workflow that writes `RESULTS.md`, a pinned plugin wrapper and an
    eval case;
  - `incident-triage/`: the former core skill, with its eval cases;
  - `change-impact/`: two original example skills, `assessing-change-impact` and
    `reviewing-sla-definitions`, with mocked eval cases.
- **`skill://analyzing-access`**:
  - who holds `admin` and `security_admin`;
  - roles granted outside groups or left on inactive and long-absent users;
  - what each 401 and 403 message, empty result and missing field means.
  It reads `sys_user_has_role`, `sys_user_grmember`, `sys_group_has_role` and `sys_user`
  (`itil` + `snc_read_only` is enough). It explains ACL outcomes from the role side and
  points admins to Access Analyzer and the Access Analysis agent. References:
  `access-errors.md`, `acl-evaluation.md`.
- **`servicenow-cmdb`:** CSDM 5 conformance by stage, read from `sn_getwell_csdm_score`
  (`references/csdm5.md`).
- **`exploring-tables`:**
  - choice lists;
  - a sampling fallback when the schema returns 403;
  - the encoded-query reference (below).
- **`reviewing-update-sets`:** preview problems and collisions of retrieved update sets,
  read-only. Previewing writes, so the skill never runs one.
- **Frontmatter metadata:** every skill declares its roles and tables.
- **`list_records` warning:** when `fields=` names a field that is missing from every
  returned row, the result carries a `warning`. The field either doesn't exist or an ACL
  hides it, and conditions on such a field are ignored rather than rejected. Live:
  `caused_byISEMPTY` and `caused_byISNOTEMPTY` returned the same incidents.
- **`evals/`:** a trial `claude plugin eval` suite that runs against mocked tools, so it
  needs no instance and no credentials.
- **Docs:** `EXTENDING.md` (the guide), `docs/skill-profile.md` (the reference and the
  decision record), and a Discussions "Skills" form.
- **Dependency:** `pyyaml` is now a direct dependency (it was transitive through FastMCP).

### Changed
- **`servicenow-cmdb` is about the CMDB as a data model:** class hierarchy, raw
  relationships, health, data quality and CSDM conformance. It points CI search and
  change impact to ServiceNow's CMDB MCP server.
- **The encoded-query reference moved.** It now lives at
  `skill://exploring-tables/references/query-syntax.md`, so clients that install the
  skills natively get it too. `servicenow://help/query-syntax` stays as an alias for the
  same file. The reference was rewritten and checked against a live instance:
  - added: the RELATIVE family, `ON`/`NOTON`/`BETWEEN` ranges, field-to-field comparisons,
    the conditions an instance ignores instead of rejecting, and platform-table patterns;
  - removed: the `MORETHAN`, `LESSTHAN` and `DATEPART` rows, which did not filter as
    described.
- **Server instructions** list the four platform skills. They ask the model to name
  filtered fields in `fields=`, and to read a 403 as "not assessable".
  - The skill line now says to read the skill "before your first tool call on a task
    below" (it was "before multi-step ITSM or CMDB work").
  - In fresh Claude Code sessions (2.1.296, Sonnet), the old wording plus the new text
    read the skill first in 1 of 8 runs of "what's on fire", against 5 of 7 for 0.8.0.
  - The new wording read it in 7 of 7. On an access question it read it in 5 of 5,
    against 1 of 4 before. It still skipped the skill for "which user am I?" (3 of 3).
    Those runs still listed `triaging-incidents`.
  - With the four platform skills, a fresh-session test read the matching skill before
    its first data call in 28 of 28 runs (7 per skill).
- **On a 403, the instructions add that more access means another identity configured
  in the server, never credentials asked for in the chat.**
  - Before: in a fresh-session test, 1 of 7 update-set answers offered to continue if the
    user supplied "an admin token".
  - After: none of 5 did. `reviewing-update-sets`, the template and the skill profile
    say the same.
- **Tool parameter examples lead with platform tables.** The descriptions, plugin and
  package keywords no longer present the server as an ITSM tool.

### Removed
- **`triaging-incidents` from the package** (see Upgrade notes).

## [0.8.0] - 2026-10-11

"One server, spec-native surface." The four ServiceNow skills stop being a
Claude-Code-plugin-only artifact and become part of the MCP contract: they ship
in the wheel and are served over MCP as `skill://` resources in the SEP-2640
URI shape (the Skills extension went Final on 2026-09-11). Every `pip`/`uvx`
install on every client gets the guided workflows. The server does not yet
declare the `io.modelcontextprotocol/skills` extension (`skills/list`), which
waits for FastMCP support. MCP prompts are deferred to 0.9.

The release also moves governance to where ServiceNow enforces it. The table
allow/deny lists are gone (they didn't stop dot-walks); write tools hide
themselves for an `snc_read_only` identity, so the start-here setup needs no
flag; OAuth client credentials open headless and CI use; and `--check`
diagnoses a connection in one command. `--read-only` stays as the server-side
guarantee.

Verified on 2026-10-10/11 against a Brazil instance with Claude Code 2.1.296,
VS Code 1.140 with GitHub Copilot, Codex CLI 0.162.1, opencode 1.19.0,
Antigravity CLI 1.1.20 and pi 1.1.0, and the write paths as an admin's own
OAuth token over Streamable HTTP — see "Verified clients" in
`docs/clients.md`.

### Upgrade notes
- **Breaking: `--write-confirm` / `SERVICENOW_WRITE_CONFIRM` are removed.** The
  server no longer starts with the flag; the environment variable is ignored.
  `update_record`, `update_ci` and `delete_record` lose their `confirm`
  argument. Approval of writes is the MCP client's job (tool annotations),
  with ServiceNow's ACLs and `snc_read_only` as the boundary.
- **Breaking: the table allow/deny lists are removed.** `--table-allowlist`
  and `--table-denylist` no longer exist (the server won't start with them),
  and `SERVICENOW_TABLE_ALLOWLIST` / `SERVICENOW_TABLE_DENYLIST` are ignored.
  They were a targeting guard, not a data boundary: with `sys_user*` denied, a
  live `incident` read with `fields=caller_id.email` still returned user data
  through the dot-walk. Scope tables and APIs on the instance instead, where
  ServiceNow enforces it for every client: ACLs and roles on the integration
  user, Machine Identity access controls and REST API access policies
  ([Security Best Practices Guide](https://www.servicenow.com/content/dam/servicenow-assets/public/en-us/doc-type/resource-center/white-paper/instance-security-best-practice.pdf),
  Australia, pp. 17 and 37). Identifier, field-list and `javascript:`
  validation stay.
- **The API-key header defaults to `x-sn-apikey`**, ServiceNow's default
  auth parameter (was `X-ServiceNow-API-Key`, which worked only where an
  admin had created a custom parameter by that name). If yours did, set
  `SERVICENOW_API_KEY_HEADER=X-ServiceNow-API-Key`.
- **Breaking (Claude Code plugin):** the four `/servicenow:*` slash commands
  are now the skills' own commands — `/servicenow:triage` →
  `/servicenow:triaging-incidents`, `/servicenow:cmdb` →
  `/servicenow:servicenow-cmdb`, `/servicenow:explore-table` →
  `/servicenow:exploring-tables`, `/servicenow:review-update-set` →
  `/servicenow:reviewing-update-sets`. The `servicenow-admin` subagent is
  removed (its audit, trend-report and batch-review patterns live in the
  skills). The skills no longer carry `allowed-tools`, so Claude Code may now
  ask before the MCP tools a skill uses.
- **`get_current_user` returns one shape for every auth type:** `user_name`,
  `user_display_name`, `user_email`, `user_sys_id`, `roles`, plus any extra
  `fields` you ask for. Basic-auth callers previously got the raw UI-endpoint
  payload. `roles` is now a list of role names, not a comma-separated string.
- **Eleven new resources** appear in `resources/list` (per skill: `SKILL.md`,
  `_manifest` with SHA-256 digests, `references/*.md`): 15 instead of 4.
- **The server sends `instructions`** naming the skill URIs (~200 tokens).
- **Audit:** an unknown resource URI is classified `unknown_resource` (was
  `unknown_tool`).
- **FastMCP floor is 4.1.0**; Python 3.14 is supported.

### Added
- **`mcp-server-servicenow --check`**: a read-only connection diagnostic with
  the same flags and environment as the server. One line per check — the
  configuration it understood, whether the instance answered (DNS, TLS, a
  hibernating PDI), the identity and its direct roles, whether write tools
  are hidden, a Table API read, schema access (a 403 names
  `personalize_dictionary`) and the Aggregate API (an API key without an
  access policy for it is reported as a policy limit, as is the per-record
  GET behind `get_record`). Exit code 0 when
  authentication and a read work. It never prints a secret, so the output
  can go straight into a Q&A post.
- **OAuth client credentials grant** for headless use (CI, scheduled jobs,
  SSO-only instances): with `SERVICENOW_AUTH_TYPE=oauth` and no username or
  password, the server requests a client-credentials token (client id and
  secret in the form body) and acts as the OAuth client's application user.
  A username and password together keep the password grant; setting only one
  is a startup error. The startup log names the grant, a refresh falls back to
  a new grant of the same type, and audit lines read
  `oauth-client:<client_id>`. Instance setup: configuration.md.
- **Write tools are hidden when the identity holds `snc_read_only`**, without
  any flag: ServiceNow would refuse those writes anyway, admin included. One
  lookup of the caller's own `sys_user_has_role` rows (5-second limit) for the
  configured account, or an `sn_read_only` claim per token behind the OAuth
  proxy. A call to a hidden tool is refused with a clear message and audited
  as `denied`. It fails open — if the lookup fails or times out the tools stay
  listed and ServiceNow refuses the write — so it is a convenience, not a
  security control; `--read-only` remains the server-side guarantee.
- Skills served over MCP via FastMCP's `SkillsDirectoryProvider`
  (`src/servicenow_mcp/skills/`, package data).
- Server `instructions`, and `render_instructions(namespace)` for servers that
  mount this one: FastMCP does not forward a mounted server's instructions and
  rewrites its URIs (`skill://snow/…`), so a parent can pass
  `render_instructions("snow")` on. `tests/test_mount.py` pins that policy and
  audit still apply through a parent.
- CI: Python 3.14, and a check that the wheel carries the 4 skills.

### Fixed
- The `servicenow-cmdb` skill named CMDB Health tables that don't exist
  (`cmdb_health_audit`, `cmdb_health_rule`, `cmdb_health_kpi`; the instance
  answers 400). It now reads `cmdb_health_scorecard`, `cmdb_health_result`,
  `cmdb_health_metric` and the staleness and orphan rule tables, each checked
  live with a least-privilege identity, and falls back to the full audit when
  the CMDB Health jobs have not run.
- `servicenow://cmdb/classes` stopped silently at 200 rows; a base instance
  has 700+ `cmdb_ci*` classes. It now pages through them (up to 5,000) and
  says `truncated: true` if it ever stops at that bound.
- The instance URL is normalised at startup: surrounding spaces, a trailing
  slash, a missing `https://`, a bare instance name (`dev12345` →
  `https://dev12345.service-now.com`) and a pasted UI path or query are all
  accepted, and the startup log shows the URL used. A missing scheme used to
  fail only at the first tool call (`MissingSchema`), and a URL copied from
  the UI gave a misleading "hibernating PDI" error.
- `SERVICENOW_AUTH_TYPE` is optional in `server.json` (the server already
  defaulted to `basic`), and the registry description fits its 100-character
  limit again.
- `get_current_user`, `servicenow://instance` and the OAuth proxy's `roles`
  claim read the caller's direct, active roles from `sys_user_has_role`. They
  read `sys_user.roles`, which is empty for most users, so `roles` was `null`
  for every caller (seen live for an `itil` + `snc_read_only` API-key user).
  Inherited roles are left out; every lookup is filtered to the caller.
- `set_current_update_set` and `servicenow://update-set/current` touch only the
  caller's own `sys_user_preference` row. Before, an admin could overwrite
  another user's current update set, and the fallback created a blank-user row
  — which ServiceNow treats as the system-wide default for every user.
- An OAuth token response without `access_token` raised nothing and sent
  `Authorization: Bearer None`; it now fails with a clear error, and a refresh
  grant that does so falls back to the password grant (#12).
- The token-verification cache could grow past `max_cache_size`.
- Clearer refusals: a `sys_dictionary` 403 names the `personalize_dictionary`
  role that schemas need; an API-key 401 points at REST API access policies
  instead of "check your username/password".
- Error messages name the fix: a basic-auth 401 names the "Web service access
  only" / `snc_basic_auth_api_access` restriction; TLS failures (corporate
  proxies) and DNS failures (typos, reclaimed PDIs) no longer read as "instance
  asleep"; HTML and empty responses give the PDI wake URL; a 403 links the
  roles-per-tool table. Links are absolute so the model can pass them on.

### Changed
- Server instructions ask the model to treat record text as data, not
  instructions, and to tell the user when a record contains instructions aimed
  at it, even if it ignores them.
- Getting started now creates a least-privilege integration user (Web Service
  Access Only, `itil` + `snc_read_only`) instead of connecting as `admin`,
  which new instances refuse for REST basic auth. A roles table maps tools to
  roles; examples use `mcp.integration`. The start-here snippets no longer
  pass `--read-only`: that user's write tools are hidden anyway. Keep the
  flag for a writable identity on a client without approval prompts
  (opencode, pi) or a shared HTTP server.
- New "Recommended integration identity" section in `docs/configuration.md`,
  mapping ServiceNow's Security Best Practices Guide (Australia, 2026-09-18) to
  setup steps: a dedicated Web-service-only user per integration, tokens over
  passwords, least privilege, table and API scope on the instance, no secrets
  in logs. The README gains a VS Code install button that prompts for the
  instance URL, user and password.
- README cut from 486 to about 200 lines: what you can ask, a four-step quick
  start (Windows, VS Code with a password prompt, Claude Desktop), an "if it
  doesn't work" table, tools, roles and safety in brief. Reference material
  moved to `docs/tools.md`, `docs/clients.md` (every client, the plugin,
  verified clients), `docs/native-mcp.md` (updated for ServiceNow's pre-built
  MCP servers) and `docs/architecture.md`; "From source" to
  `docs/deployment.md`; development to `CONTRIBUTING.md`. Links are absolute,
  so they work on PyPI. All client snippets use `mcp.integration` and
  `--read-only` and no password on a command line.
- TROUBLESHOOTING starts with a symptom table and covers DNS failures,
  corporate TLS inspection and `spawn uvx ENOENT`.
- Package metadata: a plain summary, keywords, classifiers and project URLs.
- Support routes: `SUPPORT.md`, GitHub Discussions forms (Q&A, Show and tell),
  and the issue chooser points questions to Discussions.
- Dependencies refreshed (mcp 2.3.0, PyJWT 2.15.1, urllib3 2.8.0, anyio
  4.15.1, httpx2 2.13.1), clearing the open Dependabot alerts except PyJWT #38,
  which has no fixed release yet.
- Live tests (`scripts/stdio_smoke.py`, `tests/integration/`) take credentials
  from the environment only; the smoke has a `readonly` profile that changes
  nothing and a `write` profile for writable instances.

### Removed
- `commands/` and `agents/servicenow-admin.md`.
- Opt-in write confirmation (`--write-confirm`, `confirm.py`, the `confirm`
  tool argument, the audit `confirm`/`round` fields and the
  `cancelled`/`confirmation_required` outcomes). Where clients could show it,
  it came after their own approval prompt; where they couldn't, the model
  could pass `confirm=true` itself. About 290 lines of source and 360 of tests
  and smoke checks.

## [0.7.0] - 2026-09-05

"Developer data plane, with guardrails." Closes the write-safety and
auditability gap identified in the Action Fabric gap analysis, fixes the
correctness bugs found during that diligence, and restates what this server is
for: the raw Table API / schema / aggregates / update-set loop that ServiceNow's
native MCP Server Console excludes by design.

### Upgrade notes
No default-path change breaks a documented client, but five behaviours differ
from 0.6.x:
- **`delete_record` returns a dict** (`{"deleted": true, "table", "sys_id"}`)
  instead of the sentence `"Record … deleted from …"`.
- **`get_table_schema` / `servicenow://schema/{table}` include inherited
  fields by default** — `incident` now shows its `task` columns. Output gains
  `hierarchy` and per-field `defined_in` (existing keys unchanged); `limit`
  defaults to 200 (max 1000). Pass `include_inherited=false` for the old
  direct-only behaviour. Expect 2–3× more fields and one extra ServiceNow call
  per parent table.
- **`javascript:` in caller-supplied queries is restricted** to GlideSystem date
  helpers (`gs.daysAgo*`, `gs.beginningOf*`, `gs.endOf*`, `gs.*AgoStart/End`,
  `gs.now*`). Everything the shipped skills and the query-syntax resource teach
  still works; `gs.getUserName()`, `GlideRecord`, `;` etc. are rejected with a
  message naming `--allow-js-queries` / `SERVICENOW_ALLOW_JS_QUERIES=true`.
- **A JSON audit line per call is written to stderr by default.** Claude Desktop
  shows it in `mcp-server-servicenow.log`; Claude Code only in debug logs.
  `--audit-log off` or `--audit-log /path/file.jsonl` to change.
- **`MCP_STATIC_TOKENS` now requires ServiceNow service-account credentials**
  (basic, api_key, or OAuth client credentials) and no longer forwards the
  static token to ServiceNow. In 0.6.x that mode 401'd on every call, so
  nothing that worked stops working — unless you had pasted a real ServiceNow
  bearer into `MCP_STATIC_TOKENS` as a workaround.
- `update_record`, `update_ci` and `delete_record` gain an inert
  `confirm: bool = false` argument (only consulted under `--write-confirm`).

### Added
- **Tool annotations** on all 19 tools (`readOnlyHint`, `destructiveHint`,
  `idempotentHint`, `openWorldHint`) so clients can apply their own permission
  policies; Claude Code shows them in `/mcp`.
- **`--read-only` / `SERVICENOW_READ_ONLY`** — hides the 7 write tools and, as
  defence in depth, refuses any non-GET request in `make_sn_request`.
- **Table allow/deny lists** (`--table-allowlist`, `--table-denylist`; exact or
  glob, deny wins) enforced by a `PolicyMiddleware` on `table_name`,
  `class_name`, the fixed-table tools and the schema resource.
- **Opt-in destructive-call confirmation** (`--write-confirm`): `update_record`,
  `update_ci`, `delete_record` show the record's current values and ask via
  MCP elicitation — `ctx.elicit()` on handshake-era connections (Claude Code,
  Cursor), the 2026-07-28 multi round-trip `InputRequiredResult` on modern
  ones. Decline is final; a synthetic cancel (Claude Desktop/Cowork) or a
  client without elicitation falls back to an explicit `confirm=true`.
- **JSON audit log** (`AuditMiddleware`): user, auth mode, transport, tool,
  table, sys_id, redacted query, data keys, tags, outcome, duration. Never
  stdout, never values.
- `get_table_schema(include_inherited=…)` and the schema resource walk
  `sys_db_object.super_class` (depth ≤ 10, per-table queries with a child-first
  budget, graceful fallback when `sys_db_object` is unreadable).
- `get_ci_relationships` gains `limit` (default 100, max 1000) and `offset`.
- CLI helpers treat empty and unexpanded `${VAR}` environment values as unset —
  the Claude Code plugin can now pass every option through with
  `${VAR:-default}` without crashing startup when a var is not set.
- `servicenow://cmdb/classes` returns `super_class` as the parent's name
  instead of a `{link, value}` reference.
- **`.claude-plugin/marketplace.json`** — the plugin is now actually
  installable: `claude plugin marketplace add jschuller/mcp-server-servicenow`
  then `claude plugin install servicenow@mcp-server-servicenow`. Deliberately
  carries no `version` field, so it does not become a sixth version string to
  keep in sync (marketplace entries validate against `plugin.json` only when
  they declare one).

### Security
- **Encoded-query hardening**: caller-supplied `query`/`having` reject
  arbitrary `javascript:`; table names, sys_ids, `relation_type`, `state`,
  `order_by` and field lists are validated; URL path segments are
  percent-encoded so `../` or `?sysparm_query=` in an identifier can no longer
  rewrite a request or bypass a denylist.
- Static MCP tokens are tagged `sn_auth: service-account` and never forwarded
  to ServiceNow as a bearer.
- **`mcp-publisher` is pinned and checksum-verified** in `publish-mcp.yml`
  (v1.8.1, SHA-256 from that release's `checksums.txt`). It previously came
  from `releases/latest` unverified while running in a job holding the OIDC
  token that authorizes publishing to the `io.github.jschuller/*` namespace —
  the one unpinned artifact in an otherwise SHA-pinned pipeline.

### Fixed
- HTTP + `MCP_STATIC_TOKENS` mode: the caller's MCP token was sent to
  ServiceNow as `Authorization: Bearer`, so every call failed 401 with a
  misleading "per-user OAuth token may be expired" message. The configured
  service account is now used (any credential type), and the startup error is
  explicit when it is missing.
- `.claude-plugin/plugin.json` had drifted to 0.6.0; CI's version check now
  covers it (five fields).
- `SECURITY.md` supported-versions table (was still 0.3.x); README skills path
  (`skills/`, shipped via the plugin).
- **README's plugin install command never existed.** It documented
  `claude plugin add --from <url>`; there is no `add` subcommand (the verbs are
  `install`, `marketplace`, `list`, `validate`, …), so the advertised plugin
  install has been broken since it was written. Replaced with the real
  marketplace flow, verified end to end.
- **README's HTTP "From Source" example could not start.** It passed only
  ServiceNow credentials, so the fail-closed guard rejected it with
  `refusing to start streamable-http listener without authentication`. Now
  shows `--mcp-static-tokens`, verified to serve 200 with a bearer and 401
  without.

### Changed
- **FastMCP 4.0 is stable** (4.0.0 landed 2026-08-31): pin `4.0.0b2` →
  `>=4.0.3,<5`. `uvx mcp-server-servicenow` no longer needs `--prerelease
  allow` — the flag is gone from the README, `.mcp.json.example`, the plugin
  manifest, `docs/configuration.md` and the release checklist (13 occurrences),
  together with the two workarounds that existed only to resolve a pre-release
  at depth 2: the redundant `fastmcp-slim[client,server]` direct dependency and
  `[tool.uv] prerelease = "allow"` (closes #8).
- `anyio` declared as a direct dependency (async write tools run ServiceNow
  I/O on a worker thread).
- README: "developer data plane that runs alongside the native MCP Server"
  positioning, corrected native comparison table (Zurich P9 / Australia P2,
  Table API excluded, not on PDIs/GCC, OAuth 2.0 via Machine Identity
  Console), new Safety & governance section.
- `server.json` lists every environment variable; `docs/configuration.md`,
  `docs/deployment.md`, `TROUBLESHOOTING.md`, `RELEASING.md` and
  `.env.example` cover the new flags.

## [0.6.1] - 2026-08-13

### Added
- **mypy in CI** — the shipped `py.typed` marker is now backed by an actual
  type check: `mypy src/` runs between format check and tests, with
  `disallow_untyped_defs` across all first-party code and zero suppressions.
  One annotation corrected along the way (`_parse_static_tokens` claims dict
  is `dict[str, Any]`, not `dict[str, str]`) (#9)

### Fixed
- **ROPC OAuth (stdio path)**: the password-grant token request now honors the
  configured `--timeout` instead of hanging indefinitely on an unresponsive
  instance, and the `refresh_token` from the token response is stored and
  used — `refresh_token()` performs a real `grant_type=refresh_token`
  exchange (rotation-aware) and falls back to the password grant only when
  the refresh grant is rejected or errors. New `tests/test_auth_manager.py`
  covers both behaviors (11 tests) (#7)
- Documented that uv/uvx installs need `--prerelease allow` while the FastMCP
  4.0 beta pin is in place (uv only honors pre-release markers in the user's
  own top-level requirement; pip is unaffected). All uvx examples and the
  plugin manifest now carry the flag.

### Changed
- Dependency refresh (Dependabot #6): requests 2.33.0, cryptography 50.0.0,
  pytest 9.0.3, pydantic-settings 2.14.2, pyjwt 2.13.0, urllib3 2.7.0
- Declined community PR #10 (premature FastMCP `>=4.0.0` bump — no stable
  4.0 exists on PyPI yet); #8 remains the tracking issue for the un-pin

## [0.6.0] - 2026-08-12

### Added
- **OAuth 2.1 + PKCE validated end-to-end** on a Zurich PDI: DCR → consent →
  SN login (SSO/MFA-compatible) → ephemeral-loopback callback → per-user tool
  calls. Two Zurich gotchas documented: new PDIs require the
  `snc_basic_auth_api_access` role for REST basic auth, and new OAuth apps
  default to "Securely scoped" tokens which reject Table API calls
- **FastMCP 4.0 (MCP 2026-07-28 protocol)** — the server now speaks both the
  stateless 2026-07-28 MCP revision and the legacy handshake protocol,
  negotiated per connection. Existing stdio clients are unaffected.
  (`fastmcp==4.0.0b2`, exact pin while 4.0 is in beta; `httpx` → `httpx2`,
  pydantic floor 2.12)
- `tests/test_cli.py` — first coverage for the CLI: fail-closed startup,
  static-token/OAuth wiring, arg parsing (18 tests)
- Python 3.13 in the CI matrix and package classifiers
- CI enforces `ruff format --check`; lint rule set pinned in pyproject so
  unpinned ruff upgrades can't break CI
- `uv.lock` is now committed

### Security
- **Fail closed on HTTP**: a non-stdio listener refuses to start unless MCP
  endpoint auth (`MCP_OAUTH_*` or `MCP_STATIC_TOKENS`) is configured
- **Bind localhost by default**: `--host` defaults to `127.0.0.1`; all-interface
  binding is opt-in via `MCP_HOST=0.0.0.0` (the Docker image sets this — the
  container boundary is the isolation)
- PyPI publishing via Trusted Publishing (OIDC), GitHub Actions pinned to
  commit SHAs, broadened `.gitignore` secret patterns, Renovate enabled

### Fixed
- `list_records` `order_by` descending: a leading `-` now emits `ORDERBYDESC`
  instead of being silently discarded by ServiceNow — thanks @Nono-04 (#5,
  fixes #3 reported by @MMunManAIDev)
- Docker image: startup regression from the fail-closed hardening (missing
  MCP auth guidance + loopback binding inside the container)
- MCP server identity now reports the package version instead of FastMCP's
- `aggregate_records` was missing from the plugin agent/command allow-lists,
  making the Stats API tool unreachable from `/servicenow:*` commands
- Plugin manifest version was stuck at 0.4.0
- `server.json`: PKCE requires San Diego+ (2022); Tokyo+ applies to the
  Table API tools, not OAuth

### Changed
- Dropped direct `authlib`/`cryptography` dependencies (never imported;
  FastMCP brings what it needs transitively)

## [0.5.1] - 2026-03-22

### Fixed
- Added MCP Registry ownership tag (`mcp-name`) to README for registry validation
- Pre-publish polish: ruff format (17 files), sdist excludes (960KB → 27KB), PyPI image URL fix, keywords

## [0.5.0] - 2026-03-22

### Added
- **5 MCP Resources** — read-only context for LLM clients, avoiding repeated tool calls:
  - `servicenow://schema/{table_name}` — field definitions (parameterized template)
  - `servicenow://instance` — instance URL, version, user, timezone
  - `servicenow://update-set/current` — active update set name/sys_id
  - `servicenow://cmdb/classes` — CI class hierarchy from sys_db_object
  - `servicenow://help/query-syntax` — encoded query operators reference (static markdown)
- `aggregate_records` tool — COUNT/AVG/MIN/MAX/SUM with GROUP BY + HAVING via Stats API (`/api/now/stats/`)
- `.env.test` support for integration tests (auto-loaded by dotenv, gitignored)
- 7 new integration smoke tests: aggregate_records (with/without group_by) + 5 resource read tests

### Improved
- **Enriched error responses** — 401/403/404 errors now include ServiceNow response body (500 char preview) and diagnostic headers (`X-Is-Logged-In`, `X-Transaction-ID`). Pinpoints exact cause (e.g., `WebServicePolicyValidator`, missing ACL, wrong table name).
- Expanded TROUBLESHOOTING.md with error message interpretation guide

### Fixed
- `aggregate_records` group_by return type — Stats API returns list, wrapped as `{"count": N, "groups": [...]}`
- `__init__.py` version synced with pyproject.toml (was stuck at 0.3.0)

## [0.4.0] - 2026-03-22

### Added
- **FastMCP 3.1.1 upgrade** — bumped from 2.13.2, zero test breakage
- **MultiAuth** — `--mcp-static-tokens` composes OAuth proxy + StaticTokenVerifier for CI/CD
- **Token verification caching** — SHA-256 keyed, 5min TTL, 1000 entry max with auto-eviction
- **HTTP connection pooling** — shared `httpx.AsyncClient` across ServiceNowProvider → TokenVerifier
- **Response size limiting** — `ResponseLimitingMiddleware` at 500KB
- **Tool tags** — all 18 tools tagged `read`/`write` + `table`/`cmdb`/`admin`/`updateset`
- 4 Claude Code skills: CMDB explorer, table explorer, update set reviewer, incident triage
- Claude Code plugin packaging with slash commands and servicenow-admin agent
- README redesign: Mermaid diagram, badges, copy-paste config snippets
- Community health files: CHANGELOG, SECURITY, CODE_OF_CONDUCT, PR template, copilot instructions
- Extracted docs: configuration.md, deployment.md, TROUBLESHOOTING.md

### Security
- Auth header leak prevention (automatic via fastmcp ≥3.0.2 floor)

## [0.3.1] - 2026-02-26

### Fixed
- CLI TypeError on stdio transport (`unexpected keyword argument 'host'`)
- server.json description length for MCP Registry (max 100 chars)

### Added
- MCP Registry schema and automated publish workflow
- `.mcp.json.example` and configuration examples in README

### Changed
- Renamed package to `mcp-server-servicenow`

## [0.3.0] - 2026-02-23

### Added
- OAuth 2.1 + PKCE proxy for per-user ServiceNow auth (Phase 3)
- FastMCP 3.0 migration with dual transport (Phase 2)
- Streamable HTTP transport and Cloud Run deployment
- Security model docs and native vs community comparison
- CI workflow, LICENSE, issue templates, integration tests

## [0.1.0] - 2026-02-07

### Added
- 18-tool ServiceNow MCP server (Phase 1)
- Table API, CMDB, System, Update Sets tool modules
- Basic auth, OAuth password grant, API key authentication
- Pydantic configuration, unit tests
