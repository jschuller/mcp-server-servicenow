"""Regression tests for list_url: the list view link for a query.

The cases come from a WorkArena L1 filter-and-sort run (120 tasks) in which a
model wrote list links by hand. Five of its nine misses were encoding mistakes
in those links, not wrong filters:

- OR filter whose values hold spaces, pasted unencoded: a URL ends at the
  first space, so the link kept only part of the filter.
- ``assignment_groupISEMPTY`` and ``assigned_toISEMPTY`` hand-encoded as
  ``assignmentgroupISEMPTY`` and ``assignedtoISEMPTY``: the instance ignores a
  term on a column that doesn't exist, so the link showed unfiltered rows.
- A reference matched through the referenced record (``caller_id.name=...``,
  ``location.name=...``) in an OR filter. The list filter for "Caller is X" is
  ``caller_id=<sys_id>``; the dot-walk also matches every other user of that
  name, and two locations in that run shared one name.

The sys_ids below are made up.
"""

from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from servicenow_mcp.tools import table_tools
from servicenow_mcp.tools.table_tools import list_url, list_url_note
from tests.conftest import sn_response

USER = "0123456789abcdef0123456789abcdef"
GROUP = "fedcba9876543210fedcba9876543210"


def _query_of(url: str) -> str:
    """The sysparm_query a browser sends for this link."""
    assert " " not in url and "^" not in url and '"' not in url
    # The page and its query are one encoded path segment of the outer page.
    page = urlparse(unquote(urlparse(url).path.rsplit("/", 1)[1]))
    return parse_qs(page.query, keep_blank_values=True)["sysparm_query"][0]


@pytest.mark.parametrize(
    "query",
    [
        # OR filter, values with spaces (change_request).
        f"assigned_to={USER}^ORnumber=CHG0000086^ORtype=emergency^ORstate=0"
        "^ORshort_description=Change default router on unix201",
        # Empty reference in an AND filter (incident).
        f"caller_id={USER}^assignment_groupISEMPTY",
        "short_description=SAP Sales app is not accessible^state=2"
        "^number=INC0021039^assigned_toISEMPTY",
        # Empty string value, as the list writes "Asset tag is ''".
        f"asset_tag=^ORmodel_category={GROUP}^ORsubstatus=stolen",
        # A double quote, a comma and an ampersand in values.
        'display_name=Apple MacBook Pro 15"^companyISEMPTY',
        "name=Druva inSync, for Mac & PC^typeISEMPTY",
        # A caret inside a value is escaped as ^^.
        "short_descriptionLIKEa^^b",
        "ORDERBYDESCnumber",
    ],
)
def test_list_url_round_trips_the_query(query: str) -> None:
    url = list_url("https://test.service-now.com/api/now", "incident", query)
    assert url.startswith(
        "https://test.service-now.com/now/nav/ui/classic/params/target/"
        "incident_list.do%3Fsysparm_query%3D"
    )
    assert _query_of(url) == query


def test_list_url_keeps_underscores_before_isempty() -> None:
    url = list_url(
        "https://test.service-now.com/api/now",
        "incident",
        f"caller_id={USER}^assignment_groupISEMPTY",
    )
    assert "assignment_groupISEMPTY" in url
    assert "assignmentgroupISEMPTY" not in url


def test_list_url_encodes_the_table_name() -> None:
    url = list_url("https://test.service-now.com/api/now", "../x?y", "a=1")
    assert url.startswith(
        "https://test.service-now.com/now/nav/ui/classic/params/target/"
        "..%252Fx%253Fy_list.do%3F"
    )


@pytest.mark.parametrize(
    ("query", "named"),
    [
        (
            "caller_id.name=Fred Luddy^ORshort_description=Need Oracle 10GR2 installed"
            "^ORcategory=software^ORpriority=1",
            ["caller_id.name"],
        ),
        (
            f"asset_tag=^ORmodel_category={GROUP}^ORlocation.name=815 E Street, San Diego,CA"
            "^ORasset_function=primary",
            ["location.name"],
        ),
        (
            "assigned_to.user_name=abel^caller_id.name=x",
            ["assigned_to.user_name", "caller_id.name"],
        ),
    ],
)
def test_list_url_note_names_reference_dot_walks(query: str, named: list) -> None:
    note = list_url_note(query)
    assert note is not None
    for name in named:
        assert name in note
    assert "sys_id" in note
    # Values are never echoed: query text can come from a record.
    assert "Fred" not in note and "815" not in note and "abel" not in note


@pytest.mark.parametrize(
    "query",
    [
        f"caller_id={USER}^ORshort_description=x",
        "caller_id.nameLIKEfred",
        "caller_id.name!=Fred",
        "caller_id.nameISEMPTY",
        # Another table's terms: the subquery's own fields, not this list's.
        "RLQUERYtask_sla.task,>=1,m2m^sla.name=x^ENDRLQUERY",
        "",
    ],
)
def test_list_url_note_is_quiet_without_a_reference_equality(query: str) -> None:
    assert list_url_note(query) is None


def _setup(monkeypatch: pytest.MonkeyPatch, payload: dict) -> Mock:
    make_sn_request = Mock(return_value=sn_response(payload))
    monkeypatch.setattr(
        table_tools,
        "get_config",
        lambda: SimpleNamespace(
            api_url="https://test.service-now.com/api/now", timeout=30
        ),
    )
    monkeypatch.setattr(table_tools, "make_sn_request", make_sn_request)
    return make_sn_request


def test_list_records_returns_list_url_with_the_order_clause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(monkeypatch, {"result": []})
    result = table_tools.list_records(
        table_name="change_request",
        query="type=emergency^ORshort_description=Change default router",
        order_by="-number",
    )
    assert _query_of(result["list_url"]) == (
        "type=emergency^ORshort_description=Change default router^ORDERBYDESCnumber"
    )
    assert "change_request_list.do" in result["list_url"]
    assert "list_url_note" not in result


def test_list_records_without_query_has_no_list_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(monkeypatch, {"result": []})
    result = table_tools.list_records(table_name="incident")
    assert "list_url" not in result


def test_list_records_adds_the_dot_walk_note(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup(monkeypatch, {"result": []})
    result = table_tools.list_records(
        table_name="incident", query="caller_id.name=Fred Luddy^ORpriority=1"
    )
    assert "caller_id.name" in result["list_url_note"]


@pytest.mark.parametrize(
    "payload",
    [
        {"result": {"stats": {"count": "43"}}},
        {"result": [{"stats": {"count": "2"}, "groupby_fields": []}]},
    ],
)
def test_aggregate_records_returns_list_url(
    monkeypatch: pytest.MonkeyPatch, payload: dict
) -> None:
    _setup(monkeypatch, payload)
    query = f"caller_id={USER}^assignment_groupISEMPTY"
    result = table_tools.aggregate_records(table_name="incident", query=query)
    assert _query_of(result["list_url"]) == query


def test_aggregate_records_without_query_has_no_list_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(monkeypatch, {"result": {"stats": {"count": "1"}}})
    result = table_tools.aggregate_records(table_name="incident")
    assert "list_url" not in result
