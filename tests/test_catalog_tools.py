"""Service Catalog tools: an item's questions, and an order that starts fulfilment."""

import json
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import Mock

import pytest

from servicenow_mcp.tools import catalog_tools, cmdb_tools, table_tools
from servicenow_mcp.utils.http import ServiceNowAPIError, record_url

API = "https://test.service-now.com/api/now"
ITEM = "a" * 32
REQUEST = "b" * 32

# The shape a Brazil instance returns: a group's questions sit in "children".
TABLET = {
    "sys_id": ITEM,
    "name": "Tablet",
    "short_description": "A tablet",
    "type": "catalog_item",
    "price": "$499.00",
    "description": "<p>long html</p>",
    "picture": "x.png",
    "variables": [
        {
            "name": "colour",
            "label": "Choose the colour",
            "friendly_type": "multiple_choice",
            "mandatory": True,
            "value": "space_grey",
            "choices": [
                {"value": "space_grey", "label": "Space Grey", "price": 0.0},
                {"value": "pink", "label": "Pink", "price": 0.0},
            ],
        },
        {
            "name": "reason",
            "label": "Why do you need it?",
            "friendly_type": "single_line_text",
            "mandatory": True,
            "value": "",
            "choices": [],
        },
        {
            "name": "optional_label",
            "label": "Optional Software",
            "friendly_type": "container_start",
            "value": None,
            "children": [
                {
                    "name": "acrobat",
                    "label": "Adobe Acrobat",
                    "friendly_type": "check_box",
                    "mandatory": False,
                    "value": "false",
                }
            ],
        },
        {
            "name": "pin",
            "label": "PIN",
            "friendly_type": "masked",
            "value": "do-not-show",
        },
    ],
}


def _response(result: Any) -> Mock:
    response = Mock()
    response.text = json.dumps({"result": result})
    response.headers = {"Content-Type": "application/json"}
    response.json.return_value = {"result": result}
    return response


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Mock:
    def answer(method: str, url: str, *_: Any, **__: Any) -> Mock:
        if method == "GET":
            return _response(TABLET)
        return _response({"request_id": REQUEST, "request_number": "REQ0010001"})

    mock = Mock(side_effect=answer)
    monkeypatch.setattr(catalog_tools, "make_sn_request", mock)
    monkeypatch.setattr(
        catalog_tools, "get_config", lambda: SimpleNamespace(api_url=API, timeout=30)
    )
    return mock


def _posts(sent: Mock) -> list:
    return [call for call in sent.call_args_list if call.args[0] == "POST"]


def test_item_is_compact_with_nested_questions_in_the_flat_list(sent: Mock) -> None:
    item = catalog_tools.get_catalog_item(sys_id=ITEM)
    assert sent.call_args.args[1] == (
        f"https://test.service-now.com/api/sn_sc/servicecatalog/items/{ITEM}"
    )
    assert "description" not in item and "picture" not in item
    assert [v["name"] for v in item["variables"]] == [
        "colour",
        "reason",
        "acrobat",
        "pin",
    ]
    colour = item["variables"][0]
    assert colour["mandatory"] is True and colour["default"] == "space_grey"
    assert colour["choices"][1] == {"value": "pink", "label": "Pink"}
    assert "do-not-show" not in json.dumps(item)


def test_order_posts_order_now_once_and_links_the_request(sent: Mock) -> None:
    result = catalog_tools.order_catalog_item(
        sys_id=ITEM,
        quantity=3,
        variables={"colour": "pink", "reason": "travel", "acrobat": "true"},
        requested_for="c" * 32,
    )
    (post,) = _posts(sent)
    assert post.args[1].endswith(f"/items/{ITEM}/order_now")
    assert post.kwargs["json_data"] == {
        "sysparm_quantity": 3,
        "variables": {"colour": "pink", "reason": "travel", "acrobat": "true"},
        "sysparm_requested_for": "c" * 32,
    }
    assert result == {
        "request_number": "REQ0010001",
        "request_sys_id": REQUEST,
        "item": "Tablet",
        "quantity": 3,
        "request_url": record_url(API, "sc_request", REQUEST),
    }


@pytest.mark.parametrize(
    ("variables", "says"),
    [
        ({"colour": "pink"}, "reason (Why do you need it?) is mandatory"),
        ({"colour": "Pink", "reason": "x"}, "pink (Pink)"),
        ({"Choose the colour": "pink", "reason": "x"}, "colour (Choose the colour)"),
    ],
)
def test_a_wrong_answer_orders_nothing_and_says_what_is_right(
    sent: Mock, variables: dict, says: str
) -> None:
    with pytest.raises(ServiceNowAPIError) as caught:
        catalog_tools.order_catalog_item(sys_id=ITEM, variables=variables)
    assert str(caught.value).startswith("Nothing was ordered.")
    assert says in str(caught.value)
    assert not _posts(sent)


def test_a_mandatory_default_is_sent_and_an_optional_one_is_not(sent: Mock) -> None:
    # Without it the API answers 400 "Mandatory Variables are required".
    catalog_tools.order_catalog_item(sys_id=ITEM, variables={"reason": "x"})
    (post,) = _posts(sent)
    assert post.kwargs["json_data"]["variables"] == {
        "colour": "space_grey",
        "reason": "x",
    }


FOR_SOMEONE = {
    **TABLET,
    "variables": [
        {
            "name": "who_for",
            "label": "Requested for",
            "friendly_type": "requested_for",
            "mandatory": True,
            "value": "javascript:gs.getUserID();",
        },
        {"name": "note", "label": "Read this", "friendly_type": "rich_text_label"},
    ],
}


@pytest.fixture
def for_someone(sent: Mock) -> Mock:
    plain = sent.side_effect
    sent.side_effect = lambda method, *a, **k: (
        _response(FOR_SOMEONE) if method == "GET" else plain(method, *a, **k)
    )
    return sent


def test_requested_for_goes_into_the_items_own_question(for_someone: Mock) -> None:
    # ServiceNow ignores sysparm_requested_for here and orders for the caller.
    catalog_tools.order_catalog_item(sys_id=ITEM, requested_for="c" * 32)
    (post,) = _posts(for_someone)
    assert post.kwargs["json_data"] == {
        "sysparm_quantity": 1,
        "variables": {"who_for": "c" * 32},
    }


def test_two_different_requested_for_users_order_nothing(for_someone: Mock) -> None:
    with pytest.raises(ServiceNowAPIError, match="different users"):
        catalog_tools.order_catalog_item(
            sys_id=ITEM, variables={"who_for": "d" * 32}, requested_for="c" * 32
        )
    assert not _posts(for_someone)


def test_a_scripted_default_is_neither_shown_nor_sent(for_someone: Mock) -> None:
    item = catalog_tools.get_catalog_item(sys_id=ITEM)
    assert [v["name"] for v in item["variables"]] == ["who_for"]
    assert "javascript" not in json.dumps(item)
    catalog_tools.order_catalog_item(sys_id=ITEM)
    (post,) = _posts(for_someone)
    assert post.kwargs["json_data"]["variables"] == {}


@pytest.mark.parametrize(
    ("kind", "status", "maybe"),
    [
        ("timeout", None, True),
        ("connection", None, True),
        ("http", 500, True),
        ("http", 400, False),
        # Never sent: a bad credential, or --read-only (no kind).
        ("credentials", None, False),
        (None, None, False),
    ],
)
def test_an_unanswered_order_says_it_may_exist(
    sent: Mock, kind: Optional[str], status: Optional[int], maybe: bool
) -> None:
    def answer(method: str, *_: Any, **__: Any) -> Mock:
        if method == "GET":
            return _response(TABLET)
        raise ServiceNowAPIError(
            "no answer", status=status, details={"kind": kind} if kind else None
        )

    sent.side_effect = answer
    with pytest.raises(ServiceNowAPIError) as caught:
        catalog_tools.order_catalog_item(sys_id=ITEM, variables={"reason": "x"})
    assert ("may have been placed" in str(caught.value)) is maybe
    assert caught.value.status == status


def test_a_record_producer_is_not_ordered(
    sent: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent.side_effect = lambda *_, **__: _response(
        {**TABLET, "type": "record_producer", "variables": []}
    )
    with pytest.raises(ServiceNowAPIError, match="record_producer"):
        catalog_tools.order_catalog_item(sys_id=ITEM)
    assert not _posts(sent)


@pytest.mark.parametrize("tool", ["create_record", "update_record", "create_ci"])
def test_a_field_missing_from_the_saved_record_is_named(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    module = cmdb_tools if tool == "create_ci" else table_tools
    monkeypatch.setattr(
        module,
        "make_sn_request",
        Mock(return_value=_response({"sys_id": "x", "name": "a"})),
    )
    monkeypatch.setattr(
        module, "get_config", lambda: SimpleNamespace(api_url=API, timeout=30)
    )
    call = {
        "create_record": {"table_name": "incident"},
        "update_record": {"table_name": "incident", "sys_id": "x"},
        "create_ci": {"class_name": "cmdb_ci"},
    }[tool]
    lost = getattr(module, tool)(data={"name": "a", "problem": "secret text"}, **call)
    assert lost["warning"].startswith("Not in the saved record: problem.")
    assert "secret text" not in lost["warning"]
    assert "warning" not in getattr(module, tool)(data={"name": "a"}, **call)


@pytest.mark.parametrize(
    "answer",
    [{}, {"cart_id": "a" * 32}, [{"request_number": "REQ1"}], None, "HTML", ""],
)
def test_an_accepted_order_with_an_unclear_answer_may_exist(
    sent: Mock, answer: Any
) -> None:
    def reply(method: str, *_: Any, **__: Any) -> Mock:
        if method == "GET":
            return _response(TABLET)
        response = _response(answer)
        if isinstance(answer, str):
            response.text = answer
            response.status_code = 200
            response.headers = {"Content-Type": "text/html"}
        return response

    sent.side_effect = reply
    with pytest.raises(ServiceNowAPIError, match="may have been placed"):
        catalog_tools.order_catalog_item(sys_id=ITEM, variables={"reason": "x"})


def test_requested_for_must_be_a_sys_id(sent: Mock) -> None:
    with pytest.raises(ServiceNowAPIError, match="sys_id, not a name") as caught:
        catalog_tools.order_catalog_item(sys_id=ITEM, requested_for="abel_tuter")
    assert "abel_tuter" not in str(caught.value)
    assert not sent.called


def test_a_long_list_of_choices_is_cut(sent: Mock) -> None:
    choices = [{"value": f"v{i}", "label": f"Choice {i}"} for i in range(5000)]
    question = {"name": "site", "label": "Site", "friendly_type": "select_box"}
    item = {**TABLET, "variables": [{**question, "choices": choices}]}
    sent.side_effect = lambda *_, **__: _response(item)
    with pytest.raises(ServiceNowAPIError, match="4975 more") as caught:
        catalog_tools.order_catalog_item(sys_id=ITEM, variables={"site": "x"})
    assert len(str(caught.value)) < 1500
