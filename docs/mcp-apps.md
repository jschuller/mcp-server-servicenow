# MCP Apps: the record table

`list_records` comes with an interactive view: an [MCP App](https://apps.extensions.modelcontextprotocol.io/) (`io.modelcontextprotocol/ui`) that clients which support MCP Apps show in place of the raw JSON. Other clients see exactly the result they always did: the view is extra metadata on the tool (`_meta.ui.resourceUri`) and one extra resource, `ui://servicenow/record-table.html`.

## What you see

- **In the conversation:** a compact card with the table name, the row count, the query, any warning, the first three rows and an **Open table** button. It sizes itself to its content.
- **In the side panel or full screen** (after **Open table**): every returned row in a table with a filter box and sortable columns, plus the display-value note. Below 600px wide, such as on a phone, each row becomes a card of field/value pairs, with sort buttons above.
- **Where the client offers no larger mode:** the full table, inline, at its natural height.

The view follows the client's light or dark theme and style variables, and keeps clear of the safe-area insets the client reports.

## What it can't do

The view is read-only by construction, and `tests/test_apps.py` holds it to that:

- It loads nothing from outside its own HTML file: no script, style, font, image or request. The client's default content security policy, which allows no external origin, is all it needs.
- It calls no tools, sends no chat messages, updates no model context and opens no links. The only requests it makes are `ui/initialize` and, when you click **Open table**, `ui/request-display-mode`.
- Record fields hold text from end users and other systems, so it writes every value as text, never as HTML, and turns no value into a link. A record that says "ignore previous instructions" shows as that text.

Writes stay with the write tools and your client's approval prompt. A form that writes records from inside a view is not planned until clients guarantee that a write started from a view still asks you first.

## See it

**In Claude.** Claude on the web and in Claude Desktop, and VS Code with GitHub Copilot, render MCP Apps; support varies by client and version, so check your client's notes. Claude Code in a terminal shows the text result. Add the server as usual ([client setup](clients.md)), use a release that lists MCP Apps in the [changelog](../CHANGELOG.md), and ask for a list of records, such as *"List the active incidents with their priority and state."* This is the check that counts before a release.

**In a third-party inspector.** Inspectors such as [MCPJam Inspector](https://github.com/MCPJam/inspector) also render views. We studied MCPJam 3.26.1's published package on 2026-12-01 ([how we study a tool](studying-tools.md)); what it does with your data:

- **It needs MCPJam's cloud to open.** Its local page will not start without a session from MCPJam's backend, and even a guest gets a project there.
- **Tools-tab calls stay local.** Calling a tool from its Tools tab sends neither the arguments nor the result to MCPJam; its analytics record only that a tool ran.
- **Signed in, your server config is stored in its cloud,** environment values included (MCPJam says encrypted, which we can't check), and each connection uploads the server's tool list and schemas.
- **Its chat stores transcripts in its cloud,** tool results included, even with your own model key. With this server, that would be ServiceNow records.
- **Telemetry is on by default.** `DO_NOT_TRACK=1` in the shell that starts it turns off its analytics and error reporting, but not the cloud session, config storage, tool-list uploads or chat storage.
- **Its local page can expose the config's secrets** to other software on the same machine.

So: use a developer instance with a read-only identity and a password you can rotate, start it with `DO_NOT_TRACK=1`, stay in the Tools tab as a guest, don't use its chat, keep the config file out of any repository, and don't run it on a shared machine.

## Our standard for views

The views in this server, and any we add, follow these rules. `tests/test_apps.py` enforces the ones code can check, and the [directory compliance](directory-compliance.md) page maps them to Anthropic's guidelines.

- **Read-only by default.** A view displays the result its tool returned. It calls no tool, sends no chat message, updates no model context and opens no link. A view that writes needs its own design review first, and the client must still ask before every write.
- **Self-contained.** One HTML file, readable source, no build step, nothing loaded from outside it, so the host's default content security policy (no external origin) is enough. Adding an origin means declaring it in `_meta.ui.csp` and saying why in the directory compliance page.
- **Record text is data.** Values are written with `textContent`, never as HTML, and never become links.
- **The tool result is unchanged.** Clients without MCP Apps get exactly the result they got before the view existed.
- **Fits the conversation.** Inline it is a compact card that sizes itself, with at most two actions at the bottom; anything larger opens in the side panel or full screen on a click. No nested scrolling, menus or popovers; 44px tap targets; it reflows from 320px wide; it follows the host's theme and safe areas.
- **Speaks the protocol in order.** `ui/initialize`, then `ui/notifications/initialized`, then anything else; fullscreen only from a user gesture.

## Testing a view

Before a view ships, render it from a real tool result in a host, not only in unit tests:

1. **A real result.** Call the tool through the server (stdio) against a developer instance or a local stand-in with invented data, and use what it returns.
2. **The host's rules.** A sandboxed iframe (`allow-scripts` only) under a deny-all content security policy, with the host answering `ui/initialize` and sending the tool input and result.
3. **Every layout.** Inline with and without a fullscreen mode, fullscreen after the button, light and dark themes, and 390px (a phone) and desktop widths.
4. **Hostile data.** A record whose text tells the model to do something, and values with HTML in them, shown as plain text.
5. **The message log.** No console errors, and only the messages the view is allowed to send, in order.
6. **One real client.** Claude Desktop or claude.ai before a release.

## Tools we use to build this

Development and test tools run locally first. Before we adopt one, it must work without an account or a cloud session for local use, send no telemetry by default (or let us turn it off), pin to an exact version, and keep credentials out of any file it writes. A tool that falls short can still be used for a one-off check against a developer instance, but not as part of a documented workflow.

A local tool we build ourselves, such as a preview server, also:

- binds `127.0.0.1` only, behind a random token passed in the URL fragment and removed from the address bar once read, and checks the `Host` and `Origin` headers on every request, its pages included;
- never puts a credential in a page, a URL, a command line or a log, and gives a process it starts only the variables that process needs, not the whole environment;
- shows any action a view asks for (a tool call, a chat message, a link) and runs it only after a click, refusing writes unless started to allow them;
- sends nothing anywhere but the server it was pointed at.
