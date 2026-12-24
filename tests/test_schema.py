"""fetch_table_schema: super_class walk, child-first budget, graceful degradation."""

import copy
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import Mock, patch

import pytest
import requests

from servicenow_mcp.utils.http import ServiceNowAPIError, api_request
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
    assert [c[1]["sysparm_limit"] for c in dictionary_calls] == [201, 201]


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
        raise ServiceNowAPIError(
            "Access denied (403). The user may lack permissions", status=403
        )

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


def _fixture_sn(
    table: str,
    *,
    honour_exclude: bool = True,
    choice: Optional[Dict[str, str]] = None,
    sys_choice: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
    ui_meta: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
) -> Mock:
    """make_sn_request from a fixture: sys_db_object walks its hierarchy, and
    sys_dictionary returns its rows table by table, with {link, value}
    references unless the caller sends sysparm_exclude_reference_link=true.

    ``choice`` sets the dictionary's choice column per element ("*" for every
    row); the fixtures were read without it. ``sys_choice`` answers a
    sys_choice read and ``ui_meta`` a /ui/meta read; without them such a read
    fails the test (the ui/meta fallback swallows that failure, so tests that
    reach it pass ``ui_meta`` and count its calls)."""
    fixture = _fixture(table)
    hierarchy: List[str] = fixture["hierarchy"]
    by_table: Dict[str, List[Dict[str, Any]]] = fixture["sys_dictionary_rows_by_table"]
    if choice:
        by_table = {
            name: [
                {**row, "choice": choice.get(row["element"], choice.get("*", "0"))}
                for row in rows
            ]
            for name, rows in by_table.items()
        }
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
        if url.endswith("/sys_choice") and sys_choice is not None:
            return sys_choice(url, params)
        if "/ui/meta/" in url and ui_meta is not None:
            return ui_meta(url, params)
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
    assert [c[1]["sysparm_limit"] for c in dictionary_calls] == [1001, 1001]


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


@pytest.mark.parametrize("limit", [111, 112, 113])
def test_exactly_full_page_is_not_truncated(monkeypatch, limit: int) -> None:
    """A limit that equals the field count returns every field, not a cut.

    sys_id is on change_request and on task: listed once, it counts once.
    """
    mock = _fixture_sn("change_request")
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema("change_request", limit=limit, timeout=30, api_url=API)

    assert result["field_count"] == min(limit, 112)
    assert ("truncated" in result) == (limit < 112)
    assert ("Only the first" in result.get("note", "")) == (limit < 112)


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


# --- Choice values (sys_choice) on a search= result ---------------------------
#
# WorkArena filter-hardware-list.492 asks for "State is Build" on alm_hardware.
# sys_choice refused the read-only identity and the model guessed
# install_status=10, which is Consumed; Build is 11. The dictionary fixtures
# were read without the choice column, so these tests set it as the same PDI
# reports it (choice_type in the UI metadata): install_status 3, substatus 1.

STATE_CHOICES = {"install_status": "3", "substatus": "1"}


def _json_fixture(name: str) -> Dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _http_error(url: str, fixture: Dict[str, Any]) -> ServiceNowAPIError:
    """The error make_sn_request raises for a recorded HTTP answer."""
    response = Mock()
    response.status_code = fixture["status"]
    response.ok = False
    response.text = json.dumps(fixture["body"])
    response.headers = {"Content-Type": "application/json"}
    with patch("servicenow_mcp.utils.http.requests.request", return_value=response):
        try:
            api_request("GET", url, bearer_token="test")
        except ServiceNowAPIError as exc:
            return exc
    raise AssertionError("the recorded answer did not raise")


# The base system's alm_asset choices, as a PDI listed them on 2026-12-16:
# (value, label, sequence[, dependent values]).
INSTALL_STATUS = [
    ("2", "On order", 1),
    ("6", "In stock", 2),
    ("9", "In transit", 3),
    ("1", "In use", 4),
    ("10", "Consumed", 5),
    ("3", "In maintenance", 6),
    ("7", "Retired", 7),
    ("8", "Missing", 8),
    ("11", "Build", 9),
]


def _alm_asset_choice_rows() -> List[Dict[str, str]]:
    """sys_choice rows for alm_asset's state fields, recorded from a base-system
    instance (tests/fixtures): strings, one row per dependent value, in the order
    the server's ORDERBYsequence^ORDERBYlabel returns them."""
    rows = _json_fixture("sys_choice_alm_asset.json")["rows"]
    return sorted(rows, key=lambda r: (r["element"], int(r["sequence"]), r["label"]))


def _unique_choices(rows: List[Dict[str, str]], element: str) -> List[Dict[str, str]]:
    seen: Dict[str, str] = {}
    for row in rows:
        if row["element"] == element and row["value"] not in seen:
            seen[row["value"]] = row["label"]
    return [{"value": v, "label": label} for v, label in seen.items()]


def test_recorded_install_status_rows_match_the_known_values() -> None:
    rows = _alm_asset_choice_rows()
    assert [
        (r["value"], r["label"], int(r["sequence"]))
        for r in rows
        if r["element"] == "install_status"
    ] == INSTALL_STATUS
    assert "sys_id" not in json.dumps(_json_fixture("sys_choice_alm_asset.json"))


def _rows_answer(rows: List[Dict[str, str]]) -> Callable[[str, Dict[str, Any]], Any]:
    def answer(url: str, params: Dict[str, Any]) -> Any:
        return sn_response({"result": rows[: int(params["sysparm_limit"])]})

    return answer


def _refused(url: str, params: Dict[str, Any]) -> Any:
    raise _http_error(url, _json_fixture("sys_choice_install_status.json"))


def _sys_choice_calls(mock: Mock) -> List[Dict[str, Any]]:
    return [params for url, params in mock.calls if url.endswith("/sys_choice")]


@pytest.mark.asyncio
async def test_search_lists_choice_values_from_sys_choice(monkeypatch) -> None:
    # The server orders by sequence, then label; the tool sorts by sequence
    # as a number ("21" after "3"), so rows that arrive by label only still
    # come out in list order.
    rows = sorted(_alm_asset_choice_rows(), key=lambda r: r["label"])
    mock = _fixture_sn(
        "alm_hardware", choice=STATE_CHOICES, sys_choice=_rows_answer(rows)
    )
    text = await _call_schema(monkeypatch, "alm_hardware", mock, search="state")

    data = json.loads(text)
    by_name = {f["name"]: f for f in data["fields"]}
    install_status = by_name["install_status"]["choices"]
    assert install_status == [
        {"value": value, "label": label} for value, label, _ in INSTALL_STATUS
    ]
    labels = {c["label"]: c["value"] for c in install_status}
    assert labels["Build"] == "11" and labels["Consumed"] == "10"
    # One entry per value, although sys_choice has one row per dependent
    # value; equal sequences keep the server's label order.
    substatus = by_name["substatus"]["choices"]
    assert substatus == _unique_choices(_alm_asset_choice_rows(), "substatus")
    # 45 rows, 33 values: the count the form metadata shows for this field.
    assert len(substatus) == 33
    # The dictionary's choice column stays internal.
    assert all("choice" not in f for f in data["fields"])
    assert "choices_note" not in data
    assert _key_order(text) == ["table", "hierarchy", "field_count", "fields"]
    assert len(text) < CLIENT_CUT, len(text)

    (params,) = _sys_choice_calls(mock)
    assert params["sysparm_query"] == (
        "nameINalm_hardware,alm_asset^elementINinstall_status,substatus"
        "^inactive=false^language=en^ORDERBYsequence^ORDERBYlabel"
    )
    assert params["sysparm_fields"] == "name,element,value,label,sequence"
    assert params["sysparm_exclude_reference_link"] == "true"


@pytest.mark.asyncio
async def test_choices_of_the_most_specific_table_win(monkeypatch) -> None:
    own = [
        {
            "name": "alm_hardware",
            "element": "substatus",
            "value": value,
            "label": label,
            "sequence": sequence,
        }
        for value, label, sequence in [
            ("racked", "Racked", "2"),
            ("unboxed", "Unboxed", "1"),
        ]
    ]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_rows_answer(_alm_asset_choice_rows() + own),
    )
    text = await _call_schema(monkeypatch, "alm_hardware", mock, search="state")

    by_name = {f["name"]: f for f in json.loads(text)["fields"]}
    # alm_hardware's own substatus choices replace alm_asset's.
    assert by_name["substatus"]["choices"] == [
        {"value": "unboxed", "label": "Unboxed"},
        {"value": "racked", "label": "Racked"},
    ]
    # install_status has none on alm_hardware, so alm_asset's apply.
    assert {"value": "11", "label": "Build"} in by_name["install_status"]["choices"]


@pytest.mark.asyncio
async def test_a_refused_sys_choice_says_not_to_guess(monkeypatch) -> None:
    # The form-metadata fallback is refused too.
    mock = _fixture_sn(
        "alm_hardware", choice=STATE_CHOICES, sys_choice=_refused, ui_meta=_refused
    )
    text = await _call_schema(monkeypatch, "alm_hardware", mock, search="state")

    data = json.loads(text)
    assert all("choices" not in f for f in data["fields"])
    note = data["choices_note"]
    assert "403" in note and "personalize_choices" in note
    assert "Do not guess" in note and "unverified" in note
    assert 'aggregate_records(table_name="alm_hardware"' in note
    assert _key_order(text) == [
        "table",
        "hierarchy",
        "field_count",
        "choices_note",
        "fields",
    ]
    assert len(_sys_choice_calls(mock)) == 1
    assert len(_ui_meta_calls(mock)) == 1


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            lambda url: ServiceNowAPIError(f"Request to {url} timed out after 30s."),
            id="timeout",
        ),
        pytest.param(
            lambda url: _http_error(url, {"status": 500, "body": {"error": {}}}),
            id="http-500",
        ),
        pytest.param(
            lambda url: _http_error(url, {"status": 404, "body": {"error": {}}}),
            id="http-404",
        ),
        # Not turned into ServiceNowAPIError by api_request.
        pytest.param(lambda url: requests.TooManyRedirects(url), id="redirect-loop"),
        pytest.param(
            lambda url: requests.exceptions.ChunkedEncodingError(url),
            id="broken-body",
        ),
        # A body that quotes "(403)" is not a 403.
        pytest.param(
            lambda url: _http_error(
                url,
                {"status": 500, "body": {"error": {"message": "Access denied (403)"}}},
            ),
            id="http-500-quoting-403",
        ),
        pytest.param(lambda url: RecursionError("maximum recursion"), id="deep-json"),
        pytest.param(lambda url: ValueError("Expecting value"), id="parser-error"),
    ],
)
def test_another_sys_choice_error_keeps_the_schema(monkeypatch, error) -> None:
    def failing(url: str, params: Dict[str, Any]) -> Any:
        raise error(url)

    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=failing,
        ui_meta=_ui_meta_answer,
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    assert {f["name"] for f in result["fields"]} >= {"install_status", "substatus"}
    assert all("choices" not in f for f in result["fields"])
    assert "could not be read" in result["choices_note"]
    assert "personalize_choices" not in result["choices_note"]
    # Only a 403 leads to the form metadata.
    assert "choices_source" not in result and not _ui_meta_calls(mock)


@pytest.mark.parametrize("table", ["alm_asset", "alm_hardware"])
def test_not_a_value_rows_are_left_out(monkeypatch, table) -> None:
    # NULL_OVERRIDE only relabels the empty "-- None --" entry: filtering on
    # it would match nothing. On the child table (alm_hardware) it must not
    # hide the parent's choices either.
    not_values = [
        {
            "name": table,
            "element": "install_status",
            "value": value,
            "label": "-- Choose --",
            "sequence": "0",
        }
        for value in ("NULL_OVERRIDE", "")
    ]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_rows_answer([*not_values, *_alm_asset_choice_rows()]),
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    by_name = {f["name"]: f for f in result["fields"]}
    values = [c["value"] for c in by_name["install_status"]["choices"]]
    assert values == [value for value, _, _ in INSTALL_STATUS]


def test_a_field_without_choice_rows_is_named(monkeypatch) -> None:
    rows = [r for r in _alm_asset_choice_rows() if r["element"] == "install_status"]
    mock = _fixture_sn(
        "alm_hardware", choice=STATE_CHOICES, sys_choice=_rows_answer(rows)
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    by_name = {f["name"]: f for f in result["fields"]}
    assert by_name["install_status"]["choices"]
    assert "choices" not in by_name["substatus"]
    assert "substatus" in result["choices_note"]
    assert "Do not guess" in result["choices_note"]


def test_a_cut_choice_read_is_noted(monkeypatch) -> None:
    monkeypatch.setattr("servicenow_mcp.utils.schema.CHOICE_BUDGET", 5)
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_rows_answer(_alm_asset_choice_rows()),
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    assert _sys_choice_calls(mock)[0]["sysparm_limit"] == 5
    assert "incomplete" in result["choices_note"]


@pytest.mark.asyncio
async def test_no_choices_without_search(monkeypatch) -> None:
    # Every field a choice field: the default result still reads no
    # sys_choice and is the same text, character for character.
    plain = await _call_schema(
        monkeypatch, "change_request", _fixture_sn("change_request")
    )
    mock = _fixture_sn("change_request", choice={"*": "1"})
    text = await _call_schema(monkeypatch, "change_request", mock)

    assert text == plain
    assert len(text) < CLIENT_CUT, len(text)
    assert not _sys_choice_calls(mock)
    assert "choices" not in text


@pytest.mark.asyncio
async def test_choices_only_for_at_most_10_choice_fields(monkeypatch) -> None:
    mock = _fixture_sn("change_request", choice={"*": "1"})
    text = await _call_schema(monkeypatch, "change_request", mock, search="s", limit=50)

    data = json.loads(text)
    assert data["field_count"] > 10
    assert all("choices" not in f for f in data["fields"])
    assert "at most 10" in data["choices_note"]
    assert not _sys_choice_calls(mock)


def test_ten_choice_fields_are_still_read(monkeypatch) -> None:
    mock = _fixture_sn("change_request", choice={"*": "1"}, sys_choice=_rows_answer([]))
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "change_request", limit=50, timeout=30, api_url=API, search="date"
    )

    assert result["field_count"] == 10
    (params,) = _sys_choice_calls(mock)
    assert params["sysparm_query"].startswith("nameINchange_request,task^elementIN")
    # No rows came back: every field is named, none gets an empty list.
    assert all("choices" not in f for f in result["fields"])
    assert "Do not guess" in result["choices_note"]


# --- UNDOCUMENTED FALLBACK: the form's UI metadata ----------------------------
#
# /api/now/ui/meta/{table} is the web UI's form metadata, not a documented
# REST API (owner decision 2026-12-16: use it, failing gracefully). The same
# read-only identity that gets 403 on sys_choice reads each column's choices
# there (tests/fixtures, trimmed to 4 columns).


def _ui_meta_body() -> Dict[str, Any]:
    fixture = _json_fixture("ui_meta_alm_hardware_trimmed.json")
    assert fixture["status"] == 200
    return fixture["body"]


def _ui_meta_answer(url: str, params: Dict[str, Any]) -> Any:
    return sn_response(_ui_meta_body())


def _ui_meta_with(install_status: Any) -> Callable[[str, Dict[str, Any]], Any]:
    """The recorded answer with install_status's choices replaced."""
    body = copy.deepcopy(_ui_meta_body())
    body["result"]["columns"]["install_status"]["choices"] = install_status

    def answer(url: str, params: Dict[str, Any]) -> Any:
        return sn_response(body)

    return answer


def _ui_meta_calls(mock: Mock) -> List[str]:
    return [url for url, _ in mock.calls if "/ui/meta/" in url]


def _raw_response(text: str, content_type: str, status: int = 200) -> Mock:
    response = Mock()
    response.status_code = status
    response.ok = 200 <= status < 300
    response.text = text
    response.headers = {"Content-Type": content_type}
    response.json.side_effect = ValueError("Expecting value: line 1 column 1")
    return response


def _raising(make_error: Callable[[str], BaseException]):
    def answer(url: str, params: Dict[str, Any]) -> Any:
        raise make_error(url)

    return answer


@pytest.mark.asyncio
async def test_a_refused_sys_choice_falls_back_to_the_form_metadata(
    monkeypatch,
) -> None:
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_answer,
    )
    text = await _call_schema(monkeypatch, "alm_hardware", mock, search="state")

    data = json.loads(text)
    by_name = {f["name"]: f for f in data["fields"]}
    install_status = by_name["install_status"]["choices"]
    # filter-hardware-list.492: "State is Build" is install_status=11.
    labels = {c["label"]: c["value"] for c in install_status}
    assert labels["Build"] == "11" and labels["Consumed"] == "10"
    assert install_status == [
        {"value": value, "label": label} for value, label, _ in INSTALL_STATUS
    ]
    # The form's "-- None --" entry is not a choice; each value once, and the
    # same values and order sys_choice gives.
    substatus = by_name["substatus"]["choices"]
    assert substatus == _unique_choices(_alm_asset_choice_rows(), "substatus")
    assert data["choices_source"] == "ui_meta"
    note = data["choices_note"]
    assert "not part of ServiceNow's documented REST API" in note
    assert "personalize_choices" in note
    assert _key_order(text) == [
        "table",
        "hierarchy",
        "field_count",
        "choices_source",
        "choices_note",
        "fields",
    ]
    assert _ui_meta_calls(mock) == [
        "https://test.service-now.com/api/now/ui/meta/alm_hardware"
    ]
    assert len(text) < CLIENT_CUT, len(text)


def test_the_form_metadata_read_has_a_short_timeout(monkeypatch) -> None:
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_answer,
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    timeouts = [c.args[2] for c in mock.call_args_list if "/ui/meta/" in c.args[1]]
    assert timeouts == [10]


def test_a_shorter_configured_timeout_is_kept(monkeypatch) -> None:
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_answer,
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    fetch_table_schema("alm_hardware", limit=10, timeout=4, api_url=API, search="state")

    timeouts = [c.args[2] for c in mock.call_args_list if "/ui/meta/" in c.args[1]]
    assert timeouts == [4]


def test_form_metadata_lists_are_sorted_deduplicated_and_values_only(
    monkeypatch,
) -> None:
    good = _ui_meta_body()["result"]["columns"]["install_status"]["choices"]
    noisy = [
        *reversed(good),
        dict(good[0]),
        {"value": "NULL_OVERRIDE", "label": "-- Choose --", "sequence": 0},
        {"value": "", "label": "-- None --", "sequence": 0},
    ]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_with(noisy),
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    by_name = {f["name"]: f for f in result["fields"]}
    assert by_name["install_status"]["choices"] == [
        {"value": value, "label": label} for value, label, _ in INSTALL_STATUS
    ]


@pytest.mark.asyncio
async def test_a_long_form_metadata_result_keeps_the_key_order(monkeypatch) -> None:
    many = [
        {"value": str(n), "label": f"Choice number {n} of a long list", "sequence": n}
        for n in range(1, 301)
    ]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_with(many),
    )
    text = await _call_schema(monkeypatch, "alm_hardware", mock, search="state")

    assert _key_order(text) == [
        "table",
        "hierarchy",
        "field_count",
        "note",
        "choices_source",
        "choices_note",
        "fields",
    ]


@pytest.mark.parametrize("failing", ["sys_choice", "ui_meta"])
def test_failures_are_logged_by_class_without_the_url(
    monkeypatch, caplog, failing
) -> None:
    def timed_out(url: str, params: Dict[str, Any]) -> Any:
        raise ServiceNowAPIError(f"Request to {url} timed out after 10s.")

    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=timed_out if failing == "sys_choice" else _refused,
        ui_meta=timed_out,
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    with caplog.at_level("DEBUG", logger="servicenow_mcp.utils.schema"):
        fetch_table_schema(
            "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
        )

    messages = [r.getMessage() for r in caplog.records]
    assert any("ServiceNowAPIError" in m for m in messages)
    assert not any("service-now.com" in m for m in messages)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_refused, id="http-403"),
        pytest.param(
            _raising(lambda url: _http_error(url, {"status": 401, "body": {}})),
            id="http-401",
        ),
        pytest.param(
            _raising(lambda url: _http_error(url, {"status": 404, "body": {}})),
            id="http-404",
        ),
        pytest.param(
            _raising(lambda url: _http_error(url, {"status": 503, "body": {}})),
            id="http-503",
        ),
        pytest.param(
            _raising(lambda url: ServiceNowAPIError(f"Request to {url} timed out")),
            id="timeout",
        ),
        pytest.param(
            _raising(lambda url: requests.TooManyRedirects(url)), id="redirect-loop"
        ),
        pytest.param(
            _raising(lambda url: RecursionError("maximum recursion depth")),
            id="deeply-nested-json",
        ),
        pytest.param(
            lambda url, params: _raw_response(
                "<html><body>Log in</body></html>", "text/html;charset=UTF-8"
            ),
            id="html-login-page",
        ),
        pytest.param(
            lambda url, params: _raw_response("{not json", "application/json"),
            id="invalid-json",
        ),
        pytest.param(
            lambda url, params: _raw_response("", "application/json"),
            id="empty-body",
        ),
        pytest.param(lambda url, params: sn_response([]), id="top-level-list"),
        pytest.param(lambda url, params: sn_response({"result": []}), id="result-list"),
        pytest.param(
            lambda url, params: sn_response({"result": {"columns": []}}),
            id="columns-list",
        ),
        pytest.param(
            lambda url, params: sn_response({"result": {"columns": {}}}),
            id="no-columns",
        ),
        pytest.param(
            lambda url, params: sn_response(
                {"result": {"columns": {"install_status": {"label": "State"}}}}
            ),
            id="no-choices-key",
        ),
        pytest.param(
            lambda url, params: sn_response(
                {
                    "result": {
                        "columns": {
                            "install_status": {
                                "choices": [{"value": "", "label": "-- None --"}]
                            }
                        }
                    }
                }
            ),
            id="only-none-entry",
        ),
    ],
)
def test_any_failure_of_the_form_metadata_keeps_the_403_note(
    monkeypatch, answer
) -> None:
    from servicenow_mcp.utils.schema import choices_refused

    mock = _fixture_sn(
        "alm_hardware", choice=STATE_CHOICES, sys_choice=_refused, ui_meta=answer
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    assert {f["name"] for f in result["fields"]} >= {"install_status", "substatus"}
    assert all("choices" not in f for f in result["fields"])
    assert "choices_source" not in result
    assert result["choices_note"] == choices_refused("alm_hardware")
    assert len(_ui_meta_calls(mock)) == 1


@pytest.mark.parametrize(
    "bad_entry",
    [
        pytest.param("Build", id="not-an-object"),
        pytest.param({"label": "Build", "sequence": 9}, id="no-value"),
        pytest.param({"value": None, "label": "Build"}, id="null-value"),
        pytest.param({"value": ["11"], "label": "Build"}, id="list-value"),
        pytest.param({"value": True, "label": "Build"}, id="bool-value"),
        pytest.param({"value": "11"}, id="no-label"),
        pytest.param({"value": "11", "label": {"en": "Build"}}, id="object-label"),
    ],
)
def test_one_malformed_entry_drops_that_whole_list(monkeypatch, bad_entry) -> None:
    good = _ui_meta_body()["result"]["columns"]["install_status"]["choices"]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_with([*good[:4], bad_entry, *good[4:]]),
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    by_name = {f["name"]: f for f in result["fields"]}
    # Never a partial list: install_status gets none, and is named as unread.
    assert "choices" not in by_name["install_status"]
    note = result["choices_note"]
    assert "install_status" in note and "Do not guess" in note
    # Why it is missing: the role, not "hidden or defined elsewhere".
    assert "personalize_choices" in note and "defined elsewhere" not in note
    # The other field's list is whole, and still marked as from the form.
    assert len(by_name["substatus"]["choices"]) == 33
    assert result["choices_source"] == "ui_meta"


def test_whole_number_values_become_text(monkeypatch) -> None:
    good = _ui_meta_body()["result"]["columns"]["install_status"]["choices"]
    as_numbers = [{**e, "value": int(e["value"])} for e in good]
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_with(as_numbers),
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    by_name = {f["name"]: f for f in result["fields"]}
    labels = {c["label"]: c["value"] for c in by_name["install_status"]["choices"]}
    assert labels["Build"] == "11"


def test_the_form_metadata_is_read_only_after_a_403(monkeypatch) -> None:
    # sys_choice readable: no ui/meta read.
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_rows_answer(_alm_asset_choice_rows()),
        ui_meta=_ui_meta_answer,
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "alm_hardware", limit=10, timeout=30, api_url=API, search="state"
    )

    assert "choices_source" not in result and not _ui_meta_calls(mock)


@pytest.mark.asyncio
async def test_no_form_metadata_without_search(monkeypatch) -> None:
    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=_refused,
        ui_meta=_ui_meta_answer,
    )
    await _call_schema(monkeypatch, "alm_hardware", mock)

    assert not _ui_meta_calls(mock) and not _sys_choice_calls(mock)


def test_long_choice_lists_get_a_note_ahead_of_the_fields(monkeypatch) -> None:
    rows = [
        {
            "name": "task",
            "element": "category",
            "value": f"v{i:03d}",
            "label": f"Category label {i:03d}",
            "sequence": str(i),
        }
        for i in range(400)
    ]
    mock = _fixture_sn(
        "change_request", choice={"category": "1"}, sys_choice=_rows_answer(rows)
    )
    monkeypatch.setattr("servicenow_mcp.server.make_sn_request", mock)

    result = fetch_table_schema(
        "change_request", limit=50, timeout=30, api_url=API, search="category"
    )

    assert "Narrow search=" in result["note"]
    assert list(result).index("note") < list(result).index("fields")


@pytest.mark.asyncio
async def test_the_fallback_follows_the_status_not_the_wording(monkeypatch) -> None:
    """A 403 is told by the status api_request records: over HTTP its text is
    reworded, and an instance's own message can say "(403)" on a 500."""

    def refused_reworded(url: str, params: Dict[str, Any]) -> Any:
        raise ServiceNowAPIError("<instance> said no", status=403)

    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=refused_reworded,
        ui_meta=_ui_meta_answer,
    )
    data = json.loads(
        await _call_schema(monkeypatch, "alm_hardware", mock, search="state")
    )
    assert data["choices_source"] == "ui_meta"

    def not_a_refusal(url: str, params: Dict[str, Any]) -> Any:
        raise ServiceNowAPIError("Access denied (403). (quoted)", status=500)

    calls: List[str] = []

    def ui_meta(url: str, params: Dict[str, Any]) -> Any:
        calls.append(url)
        return _ui_meta_answer(url, params)

    mock = _fixture_sn(
        "alm_hardware",
        choice=STATE_CHOICES,
        sys_choice=not_a_refusal,
        ui_meta=ui_meta,
    )
    data = json.loads(
        await _call_schema(monkeypatch, "alm_hardware", mock, search="state")
    )
    assert calls == [] and "choices_source" not in data
