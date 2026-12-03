"""MCP Apps (``io.modelcontextprotocol/ui``): interactive views for tool results.

A client that supports MCP Apps (Claude, MCPJam and others) renders the
``ui://`` resource named in a tool's ``_meta.ui.resourceUri`` in a sandboxed
iframe and passes it the tool's result. Other clients ignore the metadata, and
every tool returns exactly the same result either way.

The views here only display a result. They load nothing from outside the
resource itself and call no tools, so they need no content security policy
entries and cannot write to the instance.
"""

from importlib.resources import files

from fastmcp.apps import AppConfig

from servicenow_mcp.server import mcp

RECORD_TABLE_URI = "ui://servicenow/record-table.html"

#: Pass as ``app=`` on a tool whose result is a ``RecordList``.
RECORD_TABLE_APP = AppConfig(resource_uri=RECORD_TABLE_URI)


def _read(name: str) -> str:
    return files("servicenow_mcp.apps").joinpath(name).read_text("utf-8")


@mcp.resource(
    RECORD_TABLE_URI,
    name="record_table_view",
    title="Record table",
    description=(
        "Interactive table for list_records results, rendered by clients that "
        "support MCP Apps. Read-only: it displays the result and calls no tools."
    ),
    app=AppConfig(prefers_border=True),
    tags={"app"},
)
def record_table_view() -> str:
    return _read("record_table.html")
