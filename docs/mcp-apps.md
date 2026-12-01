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

## Which clients show it

Claude on the web and in Claude Desktop, VS Code with GitHub Copilot, MCPJam and other hosts of the MCP Apps extension render it; support varies by client and version, so check your client's notes. Claude Code in a terminal shows the text result.

## Try it in MCPJam

[MCPJam Inspector](https://github.com/MCPJam/inspector) renders MCP Apps on your machine. It needs Node.js 22 or later, and its web UI starts a guest session or asks you to sign in to MCPJam.

1. Create the server entry in a file outside any repository, readable only by you, since it holds the password:

   ```bash
   mkdir -p ~/.config/mcpjam && cd ~/.config/mcpjam && umask 077
   read -rs SERVICENOW_PASSWORD
   cat > servicenow.json <<EOF
   {
     "mcpServers": {
       "servicenow": {
         "command": "uvx",
         "args": ["mcp-server-servicenow==<version>"],
         "env": {
           "SERVICENOW_INSTANCE_URL": "https://devNNNNNN.service-now.com",
           "SERVICENOW_USERNAME": "mcp.integration",
           "SERVICENOW_PASSWORD": "$SERVICENOW_PASSWORD"
         }
       }
     }
   }
   EOF
   ```

   Use the first release that lists MCP Apps in the [changelog](../CHANGELOG.md). To try a checkout before that release, use `"command": "uv"` with `"args": ["run", "--frozen", "--directory", "/path/to/mcp-server-servicenow", "mcp-server-servicenow"]`.

2. Start the inspector with that server:

   ```bash
   npx @mcpjam/inspector@3.26.1 --config ~/.config/mcpjam/servicenow.json --server servicenow
   ```

3. Open the private link it prints, go to **Tools**, run `list_records` with `table_name` `incident`, `fields` `number,short_description,priority,state`, `display_value` `true`, and the card appears under the result. **Open table** opens the full table.

Delete `servicenow.json` when you're done, or keep it for an instance whose password you can rotate.
