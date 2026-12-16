"""fetch_table_schema: super_class walk, child-first budget, graceful degradation."""

import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock

import pytest

from servicenow_mcp.utils.http import ServiceNowAPIError
from servicenow_mcp.utils.schema import (
    LONG_RESULT_NOTE,
    fetch_table_schema,
    table_hierarchy,
)
from tests.conftest import sn_response

API = "https://test.service-now.com/api/now"


def _dict_rows(table: str, names: List[str]) -> List[Dict[str, Any]]:
    return [
        {
            "name": table,
            "element": n,
            "column_label": n.title(),
            "internal_type": "string",
            "max_length": "40",
            "mandatory": "false",
            "reference": "",
        }
        for n in names
    ]


def _fake_sn(
    *,
    incident_fields: List[str],
    task_fields: List[str],
    db_object_error: bool = False,
) -> Mock:
    calls: List[tuple] = []

    def fake(method, url, timeout, params=None, json_data=None):
        calls.append((url, dict(params or {})))
        if "/sys_db_object" in url:
            if db_object_error:
                raise ServiceNowAPIError("403 Forbidden")
            if url.endswith("/sys_db_object"):
                return sn_response(
                    {
                        "result": [
                            {
                                "name": "incident",
                                "super_class": {"link": "l", "value": "TASKID"},
                            }
                        ]
                    }
                )
            if url.endswith("/TASKID"):
                return sn_response({"result": {"name": "task", "super_class": ""}})
        if url.endswith("/sys_dictionary"):
            query = params["sysparm_query"]
            limit = params["sysparm_limit"]
            if query.startswith("name=incident"):
                return sn_response(
                    {"result": _dict_rows("incident", incident_fields)[:limit]}
                )
            if query.startswith("name=task"):
                return sn_response({"result": _dict_rows("task", task_fields)[:limit]})
        raise AssertionError(f"unexpected call {url} {params}")

    mock = Mock(side_effect=fake)
    mock.calls = calls
    return mock


def test_hierarchy_walk_and_child_first(monkeypatch) -> None:
    mock = _fake_sn(
        incident_fields=["severity", "caller_id"],
        task_fields=["number", "short_description"],
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("incident", limit=200, timeout=30, api_url=API)

    assert result["hierarchy"] == ["incident", "task"]
    assert [f["name"] for f in result["fields"]] == [
        "severity",
        "caller_id",
        "number",
        "short_description",
    ]
    # defined_in only on inherited fields; own fields leave it out.
    assert [f.get("defined_in") for f in result["fields"]] == [
        None,
        None,
        "task",
        "task",
    ]
    assert result["field_count"] == 4 and "truncated" not in result
    dictionary_calls = [c for c in mock.calls if c[0].endswith("/sys_dictionary")]
    assert [c[1]["sysparm_limit"] for c in dictionary_calls] == [201, 199]


def test_budget_keeps_direct_fields_and_flags_truncation(monkeypatch) -> None:
    mock = _fake_sn(incident_fields=["a", "b", "c"], task_fields=["d", "e", "f"])
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("incident", limit=4, timeout=30, api_url=API)

    assert [f["name"] for f in result["fields"]] == ["a", "b", "c", "d"]
    assert result["truncated"] is True


def test_include_inherited_false_is_one_query(monkeypatch) -> None:
    mock = _fake_sn(incident_fields=["a"], task_fields=["d"])
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "incident", limit=50, timeout=30, api_url=API, include_inherited=False
    )

    assert result["hierarchy"] == ["incident"]
    assert [f["name"] for f in result["fields"]] == ["a"]
    assert "note" not in result  # not asked to walk, nothing refused
    assert len(mock.calls) == 1


def test_db_object_forbidden_degrades_to_direct_fields(monkeypatch) -> None:
    mock = _fake_sn(incident_fields=["a"], task_fields=["d"], db_object_error=True)
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("incident", limit=50, timeout=30, api_url=API)

    assert result["hierarchy"] == ["incident"]
    assert [f["name"] for f in result["fields"]] == ["a"]
    # Say so: an agent reading the hierarchy would think incident has no parent.
    assert "Parent tables could not be read" in result["note"]


def test_depth_cap_and_cycle_protection(monkeypatch) -> None:
    def fake(method, url, timeout, params=None, json_data=None):
        if url.endswith("/sys_db_object"):
            return sn_response(
                {"result": [{"name": "t0", "super_class": {"value": "ID"}}]}
            )
        # Every parent points back at itself: must stop on the cycle, not spin.
        return sn_response({"result": {"name": "t1", "super_class": {"value": "ID"}}})

    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", Mock(side_effect=fake))
    assert table_hierarchy(API, "t0", 30) == ["t0", "t1"]


@pytest.mark.asyncio
async def test_tool_and_resource_share_shape(monkeypatch) -> None:
    import json

    from fastmcp import Client

    from servicenow_mcp.server import mcp
    from tests.conftest import init_test_services

    init_test_services()
    mock = _fake_sn(incident_fields=["a"], task_fields=["number"])
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)
    monkeypatch.setattr("servicenow_mcp.tools.system_tools.make_sn_request", mock)

    async with Client(mcp) as client:
        tool = await client.call_tool("get_table_schema", {"table_name": "incident"})
        resource = await client.read_resource("servicenow://schema/incident")
    via_resource = json.loads(resource[0].text)
    # The tool publishes an outputSchema, so .data is a typed object; compare
    # the structured content, which is the wire JSON.
    data = tool.structured_content
    assert data["hierarchy"] == via_resource["hierarchy"] == ["incident", "task"]
    assert data["fields"][1]["defined_in"] == "task"
    assert data == via_resource
    # Same key order in both: fields last.
    assert (
        list(data)
        == list(via_resource)
        == ["table", "hierarchy", "field_count", "fields"]
    )
    assert list(json.loads(tool.content[0].text)) == list(data)


def test_dictionary_refusal_names_the_role(monkeypatch) -> None:
    """itil / snc_read_only callers get a 403 on sys_dictionary; say which role fixes it."""
    from servicenow_mcp import server

    def fake(method, url, timeout, params=None, json_data=None):
        raise ServiceNowAPIError("Access denied (403). The user may lack permissions")

    monkeypatch.setattr(server, "make_sn_request", fake)
    with pytest.raises(ServiceNowAPIError, match="personalize_dictionary"):
        fetch_table_schema(
            "incident", limit=10, timeout=30, api_url=API, include_inherited=False
        )


@pytest.mark.parametrize("parent", [{"name": 5}, {"label": "no name"}, None])
def test_an_unreadable_parent_is_noted(monkeypatch, parent) -> None:
    def fake(method, url, timeout, params=None, json_data=None):
        if url.endswith("/sys_db_object"):
            return sn_response(
                {"result": [{"name": "incident", "super_class": "TASKID"}]}
            )
        if url.endswith("/TASKID"):
            return sn_response({"result": parent})
        return sn_response({"result": []})

    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", fake)
    result = fetch_table_schema("incident", limit=50, timeout=30, api_url=API)
    assert result["hierarchy"] == ["incident"]
    assert "Parent tables could not be read" in result["note"]


# --- The default result fits a 10,000-character client cut --------------------
#
# StarShell (WorkArena) cuts every tool result at 10,000 characters. The real
# change_request dictionary (43 own fields, 70 from task) came back at about
# 30 KB, so the task fields never reached the model. These tests replay real
# base-system sys_dictionary rows (tests/fixtures) through the MCP client.

FIXTURES = Path(__file__).parent / "fixtures"
CLIENT_CUT = 10_000
EXAMPLE_HOST = "https://example.service-now.com/api/now/table"


def _fixture(table: str) -> Dict[str, Any]:
    return json.loads(
        (FIXTURES / f"sys_dictionary_{table}.json").read_text(encoding="utf-8")
    )


def _linked(row: Dict[str, Any]) -> Dict[str, Any]:
    """The row as the Table API sends it without sysparm_exclude_reference_link."""
    row = dict(row)
    row["internal_type"] = {
        "link": f"{EXAMPLE_HOST}/sys_glide_object?name={row['internal_type']}",
        "value": row["internal_type"],
    }
    if row["reference"]:
        row["reference"] = {
            "link": f"{EXAMPLE_HOST}/sys_db_object?name={row['reference']}",
            "value": row["reference"],
        }
    return row


def _fixture_sn(table: str, *, honour_exclude: bool = True) -> Mock:
    """make_sn_request from a fixture: sys_db_object walks its hierarchy, and
    sys_dictionary returns its rows table by table, with {link, value}
    references unless the caller sends sysparm_exclude_reference_link=true."""
    fixture = _fixture(table)
    hierarchy: List[str] = fixture["hierarchy"]
    by_table: Dict[str, List[Dict[str, Any]]] = fixture["sys_dictionary_rows_by_table"]
    calls: List[tuple] = []

    def parent_of(name: str) -> str:
        i = hierarchy.index(name)
        return f"ID_{hierarchy[i + 1]}" if i + 1 < len(hierarchy) else ""

    def fake(method, url, timeout, params=None, json_data=None):
        params = dict(params or {})
        calls.append((url, params))
        if url.endswith("/sys_db_object"):
            name = params["sysparm_query"].split("=", 1)[1]
            return sn_response(
                {"result": [{"name": name, "super_class": parent_of(name)}]}
            )
        if "/sys_db_object/ID_" in url:
            name = url.rsplit("/ID_", 1)[1]
            return sn_response(
                {"result": {"name": name, "super_class": parent_of(name)}}
            )
        if url.endswith("/sys_dictionary"):
            name = params["sysparm_query"].split("^", 1)[0].split("=", 1)[1]
            rows = by_table.get(name, [])
            plain = (
                honour_exclude
                and params.get("sysparm_exclude_reference_link") == "true"
            )
            if not plain:
                rows = [_linked(r) for r in rows]
            return sn_response({"result": rows[: int(params["sysparm_limit"])]})
        raise AssertionError(f"unexpected call {url} {params}")

    mock = Mock(side_effect=fake)
    mock.calls = calls
    return mock


async def _call_schema(monkeypatch, table: str, mock: Mock, **arguments: Any) -> str:
    """The text content block a client receives from get_table_schema."""
    from fastmcp import Client

    from servicenow_mcp.server import mcp
    from tests.conftest import init_test_services

    init_test_services()
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)
    monkeypatch.setattr("servicenow_mcp.tools.system_tools.make_sn_request", mock)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "get_table_schema", {"table_name": table, **arguments}
        )
    text = result.content[0].text
    assert json.loads(text) == result.structured_content
    return text


def _key_order(text: str) -> List[str]:
    return list(json.loads(text))


@pytest.mark.asyncio
async def test_change_request_fits_the_client_cut(monkeypatch) -> None:
    mock = _fixture_sn("change_request")
    text = await _call_schema(monkeypatch, "change_request", mock)

    assert len(text) < CLIENT_CUT, len(text)
    data = json.loads(text)
    assert data["hierarchy"] == ["change_request", "task"]
    assert data["field_count"] == len(data["fields"]) == 112
    assert "truncated" not in data and data["note"] == LONG_RESULT_NOTE
    for field in data["fields"]:
        assert {"name", "label", "type"} <= set(field)
        assert set(field) <= {
            "name",
            "label",
            "type",
            "reference",
            "mandatory",
            "defined_in",
        }
        assert isinstance(field["type"], str) and field["type"]
    by_name = {f["name"]: f for f in data["fields"]}
    assert by_name["task_effective_number"] == {
        "name": "task_effective_number",
        "label": "Effective number",
        "type": "string",
        "defined_in": "task",
    }
    # Own fields carry no defined_in; a reference names its table as a string.
    assert "defined_in" not in by_name["std_change_producer_version"]
    assert by_name["std_change_producer_version"]["reference"] == (
        "std_change_producer_version"
    )
    assert '"link":' not in text and "https://" not in text
    # Metadata first, so a client that cuts a long result still keeps it.
    assert _key_order(text) == ["table", "hierarchy", "field_count", "note", "fields"]
    dictionary_calls = [c for c in mock.calls if c[0].endswith("/sys_dictionary")]
    assert dictionary_calls
    for _, params in dictionary_calls:
        assert params["sysparm_exclude_reference_link"] == "true"
        assert "max_length" not in params["sysparm_fields"]


@pytest.mark.asyncio
async def test_alm_hardware_inherits_from_alm_asset(monkeypatch) -> None:
    text = await _call_schema(monkeypatch, "alm_hardware", _fixture_sn("alm_hardware"))

    assert len(text) < CLIENT_CUT, len(text)
    data = json.loads(text)
    assert data["hierarchy"] == ["alm_hardware", "alm_asset"]
    assert data["field_count"] == len(data["fields"]) == 75
    by_name = {f["name"]: f for f in data["fields"]}
    assert by_name["install_status"] == {
        "name": "install_status",
        "label": "State",
        "type": "integer",
        "defined_in": "alm_asset",
    }
    assert by_name["model"] == {
        "name": "model",
        "label": "Model",
        "type": "reference",
        "reference": "cmdb_model",
        "mandatory": True,
        "defined_in": "alm_asset",
    }
    assert by_name["eligible_for_refresh"] == {
        "name": "eligible_for_refresh",
        "label": "Eligible for refresh",
        "type": "boolean",
    }
    # mandatory appears only where the dictionary says "true".
    assert all(f.get("mandatory", True) is True for f in data["fields"])


@pytest.mark.asyncio
async def test_link_shaped_references_are_still_flattened(monkeypatch) -> None:
    # An instance (or proxy) that ignores sysparm_exclude_reference_link.
    mock = _fixture_sn("change_request", honour_exclude=False)
    text = await _call_schema(monkeypatch, "change_request", mock)

    assert '"link":' not in text and "https://" not in text
    by_name = {f["name"]: f for f in json.loads(text)["fields"]}
    assert by_name["std_change_producer_version"]["type"] == "reference"
    assert by_name["std_change_producer_version"]["reference"] == (
        "std_change_producer_version"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "search, expected",
    [
        ("effective", "task_effective_number"),  # by name
        ("EFFECTIVE NUMBER", "task_effective_number"),  # by label, any case
    ],
)
async def test_search_finds_a_field_by_name_or_label(
    monkeypatch, search: str, expected: str
) -> None:
    mock = _fixture_sn("change_request")
    text = await _call_schema(
        monkeypatch, "change_request", mock, search=search, limit=5
    )

    data = json.loads(text)
    names = [f["name"] for f in data["fields"]]
    assert expected in names
    assert data["field_count"] == len(names)
    needle = search.lower()
    for field in data["fields"]:
        assert needle in field["name"].lower() or needle in field["label"].lower()
    assert "truncated" not in data
    # The whole hierarchy is read, whatever limit says; limit applies to matches.
    dictionary_calls = [c for c in mock.calls if c[0].endswith("/sys_dictionary")]
    assert [c[1]["sysparm_limit"] for c in dictionary_calls] == [1001, 1000 - 43 + 1]


@pytest.mark.asyncio
async def test_search_by_label_finds_a_differently_named_field(monkeypatch) -> None:
    text = await _call_schema(
        monkeypatch, "alm_hardware", _fixture_sn("alm_hardware"), search="state"
    )

    by_name = {f["name"]: f for f in json.loads(text)["fields"]}
    assert by_name["install_status"]["label"] == "State"
    assert by_name["install_status"]["defined_in"] == "alm_asset"


@pytest.mark.asyncio
async def test_search_without_a_match_says_so(monkeypatch) -> None:
    text = await _call_schema(
        monkeypatch, "change_request", _fixture_sn("change_request"), search="zzqx"
    )

    data = json.loads(text)
    assert data["fields"] == [] and data["field_count"] == 0
    assert "zzqx" in data["note"]
    assert _key_order(text) == ["table", "hierarchy", "field_count", "note", "fields"]


@pytest.mark.asyncio
async def test_search_cut_by_limit_is_flagged(monkeypatch) -> None:
    text = await _call_schema(
        monkeypatch,
        "change_request",
        _fixture_sn("change_request"),
        search="date",
        limit=2,
    )

    data = json.loads(text)
    assert data["field_count"] == len(data["fields"]) == 2
    assert data["truncated"] is True
    assert "limit" in data["note"]


@pytest.mark.asyncio
async def test_a_limit_cut_points_to_search(monkeypatch) -> None:
    text = await _call_schema(
        monkeypatch, "change_request", _fixture_sn("change_request"), limit=5
    )

    data = json.loads(text)
    assert data["field_count"] == len(data["fields"]) == 5
    assert data["truncated"] is True
    assert "search=" in data["note"] and "limit" in data["note"]
    assert _key_order(text) == [
        "table",
        "hierarchy",
        "field_count",
        "truncated",
        "note",
        "fields",
    ]


def test_blank_search_is_no_search(monkeypatch) -> None:
    mock = _fixture_sn("change_request")
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "change_request", limit=200, timeout=30, api_url=API, search="  "
    )

    assert result["field_count"] == 112
    dictionary_calls = [c for c in mock.calls if c[0].endswith("/sys_dictionary")]
    assert dictionary_calls[0][1]["sysparm_limit"] == 201


def test_refused_walk_and_limit_cut_keep_both_notes(monkeypatch) -> None:
    mock = _fake_sn(
        incident_fields=["a", "b", "c"], task_fields=["d"], db_object_error=True
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("incident", limit=2, timeout=30, api_url=API)

    assert result["truncated"] is True
    assert "Parent tables could not be read" in result["note"]
    assert "search=" in result["note"]
    assert list(result) == [
        "table",
        "hierarchy",
        "field_count",
        "truncated",
        "note",
        "fields",
    ]


def test_exactly_full_page_is_not_truncated(monkeypatch) -> None:
    """A limit that equals the field count returns every field, not a cut."""
    mock = _fixture_sn("change_request")
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("change_request", limit=113, timeout=30, api_url=API)

    assert result["field_count"] == 112
    assert "truncated" not in result
    assert "Only the first" not in result.get("note", "")


def test_redefined_column_listed_once_as_the_child_has_it(monkeypatch) -> None:
    mock = _fixture_sn("change_request")
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("change_request", limit=200, timeout=30, api_url=API)

    sys_ids = [f for f in result["fields"] if f["name"] == "sys_id"]
    assert len(sys_ids) == 1 and "defined_in" not in sys_ids[0]
    names = [f["name"] for f in result["fields"]]
    assert len(names) == len(set(names))


def test_long_result_note_comes_before_the_fields(monkeypatch) -> None:
    """Past LONG_RESULT_CHARS, a note ahead of the fields points to search=."""
    mock = _fixture_sn("change_request")
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("change_request", limit=200, timeout=30, api_url=API)

    assert LONG_RESULT_NOTE in result["note"]
    assert list(result).index("note") < list(result).index("fields")
    searched = fetch_table_schema(
        "change_request", limit=200, timeout=30, api_url=API, search="effective"
    )
    assert LONG_RESULT_NOTE not in searched.get("note", "")
