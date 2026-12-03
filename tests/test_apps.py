"""The MCP App views (io.modelcontextprotocol/ui) and the tools they attach to.

Pins the wire shape a host reads (the tool's ``_meta.ui.resourceUri``, the
resource's MIME type and ``_meta.ui``) and the properties that make a view safe
to render record data: it loads nothing from outside the resource, writes no
value as HTML, and never calls a tool or sends a message on the user's behalf.
"""

import re
from importlib.resources import files
from typing import Any, Dict
from unittest.mock import patch

import pytest
from fastmcp import Client

from servicenow_mcp.apps import RECORD_TABLE_URI
from servicenow_mcp.server import mcp
from tests.conftest import init_test_services, sn_response

UI_MIME_TYPE = "text/html;profile=mcp-app"
HTML = files("servicenow_mcp.apps").joinpath("record_table.html").read_text("utf-8")
SCRIPT = HTML.split("<script>", 1)[1].split("</script>", 1)[0]


@pytest.fixture(autouse=True)
def _services() -> None:
    init_test_services()


def _meta(item: Any) -> Dict[str, Any]:
    return dict(getattr(item, "meta", None) or getattr(item, "_meta", None) or {})


async def test_list_records_names_the_record_table_view() -> None:
    async with Client(mcp) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert _meta(tools["list_records"])["ui"] == {"resourceUri": RECORD_TABLE_URI}
    with_ui = sorted(name for name, tool in tools.items() if "ui" in _meta(tool))
    assert with_ui == ["list_records"]


async def test_view_is_served_as_an_mcp_app_resource() -> None:
    async with Client(mcp) as client:
        listed = {str(r.uri): r for r in await client.list_resources()}
        contents = await client.read_resource(RECORD_TABLE_URI)
    assert listed[RECORD_TABLE_URI].mime_type == UI_MIME_TYPE
    assert len(contents) == 1
    item = contents[0]
    assert item.mime_type == UI_MIME_TYPE
    assert item.text == HTML
    # The host reads _meta.ui from the content item. No csp: the view needs no
    # external origin, so the host's default (none allowed) applies.
    assert _meta(item)["ui"] == {"prefersBorder": True}


async def test_tool_result_is_unchanged_for_clients_without_apps() -> None:
    rows = [{"number": "INC0010001", "short_description": "VPN down"}]
    with patch(
        "servicenow_mcp.tools.table_tools.make_sn_request",
        return_value=sn_response({"result": rows}),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool(
                "list_records",
                {"table_name": "incident", "fields": "number,short_description"},
            )
    assert result.structured_content == {"count": 1, "records": rows}


class TestViewSafety:
    def test_loads_nothing_from_outside(self) -> None:
        assert not re.search(r"<script[^>]*\bsrc=", HTML, re.I)
        assert not re.search(r"<link\b", HTML, re.I)
        assert not re.search(r"<(img|iframe|object|embed)\b", HTML, re.I)
        assert "@import" not in HTML and "url(" not in HTML
        assert not re.search(r"https?://", HTML)
        for network in (
            "fetch(",
            "XMLHttpRequest",
            "WebSocket",
            "EventSource",
            "sendBeacon",
        ):
            assert network not in SCRIPT

    def test_writes_values_as_text_only(self) -> None:
        for sink in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            'setAttribute("href',
            ".href",
            ".src",
        ):
            assert sink not in SCRIPT, sink

    def test_never_acts_for_the_user(self) -> None:
        # Displays the result only: no tool calls, chat messages, model context
        # updates or links opened from the view.
        for method in (
            "tools/call",
            "ui/message",
            "ui/update-model-context",
            "ui/open-link",
        ):
            assert method not in SCRIPT, method

    def test_requests_only_what_it_uses(self) -> None:
        requested = set(re.findall(r'request\("([^"]+)"', SCRIPT))
        assert requested == {"ui/initialize", "ui/request-display-mode"}

    def test_fullscreen_is_requested_from_a_click(self) -> None:
        # Hosts grant fullscreen only right after a user gesture.
        start = SCRIPT.index('$("expand").addEventListener("click", () => {')
        handler = SCRIPT[start : SCRIPT.index("\n  });", start)]
        assert SCRIPT.count('"ui/request-display-mode"') == 1
        assert '"ui/request-display-mode"' in handler

    def test_sends_nothing_before_it_is_initialized(self) -> None:
        # Size reports wait for ui/notifications/initialized: a host may drop
        # anything that arrives earlier.
        report = SCRIPT[SCRIPT.index("function reportSize()") :]
        assert report.split("\n", 2)[1].strip() == "if (!initialized) return;"
        start = SCRIPT.index('notify("ui/notifications/initialized");')
        assert SCRIPT.index("initialized = true;", start) > start
