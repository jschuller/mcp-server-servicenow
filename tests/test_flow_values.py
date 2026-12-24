"""Flow Designer inputs: decoded on read, and left alone when they can't be.

The case comes from a benchmark ticket: a flow stopped part way, its steps came
back as base64 gzip text, and the model could not say why. The data is made up.
"""

import base64
import gzip
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from fastmcp import Client

from servicenow_mcp.server import mcp
from servicenow_mcp.tools import table_tools
from servicenow_mcp.utils import flow_values
from servicenow_mcp.utils.flow_values import (
    FLOW_INPUT_FIELDS,
    NOTE,
    decode_flow_inputs,
)
from tests.conftest import sn_response

TABLE = "sys_hub_action_instance_v2"
SYS_ID = "0123456789abcdef0123456789abcdef"


def packed(value: Any) -> str:
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return base64.b64encode(gzip.compress(raw)).decode()


def step_input(name: str, value: str, **more: Any) -> dict:
    """One input as Flow Designer stores it, definition included."""
    return {
        "actionInstanceSysId": SYS_ID,
        "id": SYS_ID,
        "name": name,
        "value": value,
        "displayValue": "",
        "children": [],
        "parameter": {"label": name, "type": "string", "hint": "x" * 400},
        "choiceList": [{"fValue": "1", "fLabel": "First"}],
        "scriptActive": False,
        **more,
    }


INPUTS = [
    step_input("table", "u_team", displayValue="Team"),
    step_input("conditions", "u_site={{Created_1.current.u_site}}"),
    step_input("sort_column", ""),
    step_input("count", "1", displayValue="1"),
    step_input("record", "", children=[step_input("u_name", "Service Desk")]),
]
READABLE = [
    {"name": "table", "value": "u_team", "displayValue": "Team"},
    {"name": "conditions", "value": "u_site={{Created_1.current.u_site}}"},
    {"name": "sort_column"},
    {"name": "count", "value": "1"},
    {"name": "record", "children": [{"name": "u_name", "value": "Service Desk"}]},
]


def decoded_field(value: Any, table: str = TABLE) -> Any:
    row = {FLOW_INPUT_FIELDS[table]: value}
    decode_flow_inputs(table, [row])
    return row[FLOW_INPUT_FIELDS[table]]


@pytest.mark.parametrize("table", FLOW_INPUT_FIELDS)
def test_inputs_are_readable_and_compact(table: str) -> None:
    assert decoded_field(packed(INPUTS), table) == {"decoded": READABLE, "note": NOTE}


def test_flow_logic_is_an_object_of_input_lists() -> None:
    stored = {"inputs": INPUTS[:2], "variables": [], "outputsToAssign": []}
    assert decoded_field(packed(stored))["decoded"] == {"inputs": READABLE[:2]}


def test_a_script_and_a_zero_are_kept() -> None:
    stored = [step_input("a", "", scriptActive=True, script="return 1;", order=0)]
    assert decoded_field(packed(stored))["decoded"] == [
        {"name": "a", "scriptActive": True, "script": "return 1;", "order": 0}
    ]


def test_a_value_stored_as_false_is_not_shown_as_empty() -> None:
    stored = [{"name": "active", "value": False, "mandatory": False}]
    assert decoded_field(packed(stored))["decoded"] == [
        {"name": "active", "value": False}
    ]


def test_an_object_that_was_entered_is_kept_whole() -> None:
    entered = {"enabled": False, "id": 5, "parameter": "", "value": 1}
    stored = [{"name": "body", "value": entered, "mandatory": False}]
    assert decoded_field(packed(stored))["decoded"] == [
        {"name": "body", "value": entered}
    ]


def test_a_value_installed_from_xml_keeps_its_line_breaks_and_is_decoded() -> None:
    text = packed(INPUTS)
    lines = "\n      ".join(["", text[:76], text[76:], ""])
    assert decoded_field(lines) == {"decoded": READABLE, "note": NOTE}


def nested(depth: int) -> bytes:
    return b"[" * depth + b"]" * depth


@pytest.mark.parametrize(
    "stored",
    [
        "",
        None,
        "plain text",
        '[{"name": "already plain"}]',
        "H4sI",  # the marker and nothing after it
        "H4sI not base64 !!",
        packed(INPUTS)[:-40],  # cut off
        packed(b"not json"),
        packed(b"\xff\xfe"),
        packed(rb'[{"value": "half an emoji \ud83d"}]'),
        packed(b'[{"value": NaN}]'),
        packed(b'[{"value": 1e999}]'),
        packed(b'[{"value": ' + b"[" * 200 + b"]" * 200 + b"}]"),
        base64.b64encode(gzip.compress(b"[]") + gzip.compress(b"[1]")).decode(),
        base64.b64encode(gzip.compress(b"[]") + b"more").decode(),
        packed("a JSON string"),
        packed(nested(200)),
        packed(nested(100_000)),
    ],
    ids=str,
)
def test_anything_else_stays_as_it_came(stored: Any) -> None:
    assert decoded_field(stored) == stored


def test_a_value_that_expands_past_the_limit_is_not_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = packed([{"name": "a" * 5000}])
    assert len(stored) < 200
    assert decoded_field(stored) != stored
    monkeypatch.setattr(flow_values, "_MAX_DECODED", 5000)
    assert decoded_field(stored) == stored


def test_one_call_decodes_up_to_a_total_and_leaves_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored = packed([{"name": "a" * 5000}])
    size = len(json.dumps([{"name": "a" * 5000}]))
    for total, count in ((2 * size, 2), (2 * size + 10, 2), (3 * size, 3)):
        monkeypatch.setattr(flow_values, "_MAX_PER_CALL", total)
        rows = [{"values": stored} for _ in range(4)]
        decode_flow_inputs(TABLE, rows)
        assert [row["values"] == stored for row in rows] == [
            n >= count for n in range(4)
        ]


@pytest.mark.parametrize(
    ("char", "is_decoded"), [("x", True), ("\u00e9", True), ('"', False)]
)
async def test_a_large_value_never_empties_the_response(
    monkeypatch: pytest.MonkeyPatch, char: str, is_decoded: bool
) -> None:
    # A quote is escaped once in the stored JSON and again in the text copy.
    length = (flow_values._MAX_DECODED - 100) // len(json.dumps(char)[1:-1])
    script = char * length
    stored = packed([{"name": "script", "value": script}])
    answer(monkeypatch, [{"sys_id": SYS_ID, "values": stored}])
    async with Client(mcp) as client:
        result = await client.call_tool("list_records", {"table_name": TABLE})
    content = result.structured_content
    assert content["count"] == 1 and "truncated" not in content
    value = content["records"][0]["values"]
    if is_decoded:
        assert value["decoded"][0]["value"] == script
    else:
        assert value == stored


def test_other_tables_and_fields_are_left_alone() -> None:
    text = packed(INPUTS)
    run = {"data": text}
    decode_flow_inputs("sys_flow_trigger_plan_chunk", [run])
    assert run == {"data": text}
    other = {"comments": text}
    decode_flow_inputs(TABLE, [other, "not a row"])
    assert other == {"comments": text}


def answer(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    monkeypatch.setattr(
        table_tools,
        "get_config",
        lambda: SimpleNamespace(api_url="https://x.example/api/now", timeout=5),
    )
    monkeypatch.setattr(
        table_tools,
        "make_sn_request",
        Mock(return_value=sn_response({"result": result})),
    )


def test_list_records_and_get_record_decode(monkeypatch: pytest.MonkeyPatch) -> None:
    readable = {"decoded": READABLE, "note": NOTE}
    answer(monkeypatch, [{"sys_id": SYS_ID, "values": packed(INPUTS)}])
    listed = table_tools.list_records(TABLE)
    assert listed["records"] == [{"sys_id": SYS_ID, "values": readable}]
    answer(monkeypatch, {"sys_id": SYS_ID, "values": packed(INPUTS)})
    assert table_tools.get_record(TABLE, SYS_ID)["values"] == readable


def test_display_value_all_holds_the_text_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both = {"display_value": packed(INPUTS), "value": packed(INPUTS)}
    answer(monkeypatch, [{"values": both}])
    listed = table_tools.list_records(TABLE, display_value="all")
    assert listed["records"][0]["values"] == {"decoded": READABLE, "note": NOTE}
