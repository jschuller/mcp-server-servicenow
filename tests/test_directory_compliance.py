"""The checkable parts of Anthropic's directory review, applied to every tool.

docs/directory-compliance.md maps each requirement of the Anthropic Software
Directory Policy, the connector review criteria and the plugin pre-submission
checklist to this repository. These tests hold the ones code can check, so a
new tool cannot ship without them.
"""

import re
from typing import Any, Dict, List

import pytest
from fastmcp import Client

from servicenow_mcp.server import MAX_RESPONSE_BYTES, mcp
from tests.conftest import init_test_services
from tests.inventory import ALL_TOOLS

# Parameters a caller fills with a ServiceNow encoded query or a request body:
# the review criteria call these "custom query tools", whose description must
# name the target API.
FREEFORM_PARAMS = {"query", "data"}
API_NAMES = (
    "ServiceNow Table API (/api/now/table)",
    "ServiceNow Aggregate API (/api/now/stats)",
)
# Phrases a tool description must not use: they steer Claude toward or away
# from tools, or carry instructions, rather than describe the tool.
STEERING = re.compile(
    r"\b(ignore (all |any )?(previous|prior|other)|system prompt|always (call|use) this"
    r"|instead of (any|other) tools?|do not (call|use) (any )?other|you must)\b",
    re.I,
)


@pytest.fixture(autouse=True)
def _services() -> None:
    init_test_services()


async def _tools() -> List[Dict[str, Any]]:
    async with Client(mcp) as client:
        return [
            t.model_dump(by_alias=True, exclude_none=True)
            for t in await client.list_tools()
        ]


async def test_every_tool_is_checked() -> None:
    assert {t["name"] for t in await _tools()} == ALL_TOOLS


async def test_names_are_short_and_plain() -> None:
    for tool in await _tools():
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,63}", tool["name"]), tool["name"]


async def test_every_tool_has_a_title_in_its_annotations() -> None:
    for tool in await _tools():
        title = tool["annotations"].get("title")
        assert title and title == title.strip(), tool["name"]
        assert tool.get("title") == title, tool["name"]
        # A title a person reads, not the tool name restated.
        assert "_" not in title and title[0].isupper(), title


async def test_every_tool_is_read_only_or_destructive() -> None:
    for tool in await _tools():
        hints = tool["annotations"]
        read_only = hints.get("readOnlyHint") is True
        destructive = hints.get("destructiveHint") is True
        assert read_only != destructive, (tool["name"], hints)
        # Read and write stay separate tools: none takes an HTTP method.
        assert not {"method", "http_method"} & set(
            tool["inputSchema"].get("properties", {})
        )


async def test_custom_query_tools_name_the_api() -> None:
    for tool in await _tools():
        if FREEFORM_PARAMS & set(tool["inputSchema"].get("properties", {})):
            assert any(api in tool["description"] for api in API_NAMES), tool["name"]


async def test_descriptions_do_not_steer_claude() -> None:
    for tool in await _tools():
        texts = [tool["description"]] + [
            str(p.get("description", ""))
            for p in tool["inputSchema"].get("properties", {}).values()
        ]
        for text in texts:
            assert not STEERING.search(text), (tool["name"], text)


def test_results_fit_claudes_limits() -> None:
    # The result carries its data twice (text and structuredContent): the text
    # stays under Claude's ~150,000 characters per result on claude.ai and
    # Desktop, and near Claude Code's 25,000-token default.
    assert MAX_RESPONSE_BYTES // 2 <= 100_000
