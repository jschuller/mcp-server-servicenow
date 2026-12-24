"""ServiceNow Service Catalog tools: read an item's options, place an order.

An order goes through the Service Catalog API's ``order_now``, which creates
the request and its item and starts the approvals and fulfilment that the item
defines. Rows written by hand into ``sc_request`` and ``sc_req_item`` start
none of that: they only look like an order.
"""

import logging
from typing import Annotated, Any, Dict, List, Optional

from pydantic import Field

from servicenow_mcp.server import get_config, make_sn_request, mcp
from servicenow_mcp.tools import annotations
from servicenow_mcp.utils.http import (
    ServiceNowAPIError,
    build_url,
    instance_base,
    parse_json_response,
    record_url,
)
from servicenow_mcp.utils.records import record_result

logger = logging.getLogger(__name__)

# friendly_type values that lay out the form and hold no answer.
_LAYOUT_TYPES = frozenset(
    {
        "container_start",
        "container_end",
        "container_split",
        "break",
        "label",
        "rich_text_label",
        "html",
    }
)
_ITEM_FIELDS = (
    "sys_id",
    "name",
    "short_description",
    "type",
    "price",
    "recurring_price",
    "recurring_frequency",
)
_ORDERABLE = "catalog_item"
_REQUESTED_FOR = "requested_for"
_MAYBE_ORDERED = (
    "the order may have been placed. Before ordering again, look for it: "
    'list_records on sc_request with order_by="-sys_created_on" and limit=5.'
)


def _item_url(api_url: str, sys_id: str, *action: str) -> str:
    return build_url(
        instance_base(api_url) + "/api/sn_sc/servicecatalog/items", sys_id, *action
    )


def _variables(raw: Any) -> List[Dict[str, Any]]:
    """The item's questions, flat and compact.

    A container (a group such as "Optional Software") holds its questions in
    ``children``: they are ordered by name like any other, so the nesting goes.
    """
    found: List[Dict[str, Any]] = []
    for var in raw if isinstance(raw, list) else []:
        if not isinstance(var, dict):
            continue
        kind = str(var.get("friendly_type") or "")
        if kind not in _LAYOUT_TYPES and var.get("name"):
            entry: Dict[str, Any] = {
                "name": var["name"],
                "label": var.get("label") or "",
                "type": kind,
            }
            if var.get("mandatory"):
                entry["mandatory"] = True
            if var.get("reference"):
                entry["reference"] = var["reference"]
            default = var.get("value")
            if str(default or "").lower().startswith("javascript:"):
                # ServiceNow works it out when nothing is sent; as an answer it
                # would be stored as text, so a model must not see one to copy.
                entry["default_set_by_servicenow"] = True
            elif default not in (None, "") and "mask" not in kind:
                entry["default"] = default
            choices = []
            for choice in var.get("choices") or []:
                option = {"value": choice.get("value"), "label": choice.get("label")}
                if choice.get("price"):
                    option["price"] = choice["price"]
                choices.append(option)
            if choices:
                entry["choices"] = choices
            found.append(entry)
        found.extend(_variables(var.get("children")))
    return found


def _read_item(sys_id: str) -> Dict[str, Any]:
    config = get_config()
    url = _item_url(config.api_url, sys_id)
    response = make_sn_request("GET", url, config.timeout)
    raw = record_result(parse_json_response(response, url))
    item = {key: raw[key] for key in _ITEM_FIELDS if raw.get(key) not in (None, "")}
    item["variables"] = _variables(raw.get("variables"))
    return item


def _problems(asked: List[Dict[str, Any]], given: Dict[str, Any]) -> List[str]:
    """What is wrong with the answers, each with what would be right.

    ServiceNow takes an order with an unknown variable or choice and drops the
    answer without an error, so these are refused before anything is ordered.
    The messages quote the item's own names and choices, never a given value.
    """
    by_name = {var["name"]: var for var in asked}
    problems = []
    unknown = len([name for name in given if name not in by_name])
    if unknown:
        problems.append(
            f"{unknown} name(s) in variables are not questions of this item, which "
            "takes: "
            + (
                ", ".join(f"{v['name']} ({v['label']})" for v in asked)
                or "no variables"
            )
        )
    for var in asked:
        name, choices = var["name"], var.get("choices")
        value = given.get(name, var.get("default"))
        if name not in given and var.get("default_set_by_servicenow"):
            continue
        if var.get("mandatory") and value in (None, ""):
            problems.append(f"{name} ({var['label']}) is mandatory")
        elif name in given and choices and value not in (None, ""):
            if str(value) not in {str(choice["value"]) for choice in choices}:
                problems.append(
                    f"{name} takes one of these values: "
                    + ", ".join(f"{c['value']} ({c['label']})" for c in choices)
                )
    return problems


def _with_requested_for(
    asked: List[Dict[str, Any]], answers: Dict[str, Any], user: str
) -> bool:
    """Put ``user`` into the item's own "requested for" question, if it has one.

    ServiceNow ignores ``sysparm_requested_for`` on such an item, without an
    error, and orders for the caller. True when the question took it.
    """
    names = [var["name"] for var in asked if var["type"] == _REQUESTED_FOR]
    for name in names:
        if answers.get(name) not in (None, "", user):
            raise ServiceNowAPIError(
                f"Nothing was ordered. requested_for and the answer to {name} name "
                "different users: send one of them."
            )
        answers[name] = user
    return bool(names)


def _filled(asked: List[Dict[str, Any]], answers: Dict[str, Any]) -> Dict[str, Any]:
    """The answers plus the plain default of each mandatory question left out.

    The order form sends those; the API refuses the order without them.
    """
    defaults = {
        var["name"]: var["default"]
        for var in asked
        if var.get("mandatory") and var["name"] not in answers and "default" in var
    }
    return {**defaults, **answers}


ItemId = Annotated[
    str,
    Field(
        description=(
            "sys_id of the catalog item: list_records on sc_cat_item with "
            "query='active=true^nameLIKE<name>' finds it"
        )
    ),
]


@mcp.tool(tags={"read", "catalog"}, annotations=annotations.READ)
def get_catalog_item(sys_id: ItemId) -> Dict[str, Any]:
    """Get a Service Catalog item with the questions (variables) an order answers.

    Each variable has the name order_catalog_item takes, its label and type,
    and, where they apply, mandatory, default and choices. Read this before
    ordering an item that has options.
    """
    return _read_item(sys_id)


@mcp.tool(tags={"write", "catalog"}, annotations=annotations.CREATE)
def order_catalog_item(
    sys_id: ItemId,
    quantity: Annotated[int, Field(ge=1, description="How many to order")] = 1,
    variables: Annotated[
        Optional[Dict[str, Any]],
        Field(
            description=(
                "Answers by variable name, choices by value, both from "
                "get_catalog_item. A checkbox takes 'true' or 'false'"
            )
        ),
    ] = None,
    requested_for: Annotated[
        Optional[str],
        Field(description="sys_id of the user the order is for (default: the caller)"),
    ] = None,
) -> Dict[str, Any]:
    """Order a Service Catalog item, like Order Now in the catalog.

    Places a real order: one call is one request, and it starts the item's
    approvals and fulfilment. Use this, never create_record on sc_request or
    sc_req_item, which starts none of that. Nothing is ordered when an answer
    is missing, unknown or not one of the choices: the error says which.
    Returns the request's number and link.
    """
    config = get_config()
    item = _read_item(sys_id)
    kind = item.get("type")
    if kind and kind != _ORDERABLE:
        raise ServiceNowAPIError(
            f"Nothing was ordered: this is a {kind}, not a catalog item. Record "
            "producers and order guides are submitted in the catalog itself."
        )
    asked = item["variables"]
    answers = dict(variables or {})
    as_answer = bool(requested_for) and _with_requested_for(
        asked, answers, str(requested_for)
    )
    problems = _problems(asked, answers)
    if problems:
        raise ServiceNowAPIError("Nothing was ordered. " + "; ".join(problems) + ".")

    body: Dict[str, Any] = {
        "sysparm_quantity": quantity,
        "variables": _filled(asked, answers),
    }
    if requested_for and not as_answer:
        body["sysparm_requested_for"] = requested_for
    url = _item_url(config.api_url, sys_id, "order_now")
    try:
        response = make_sn_request("POST", url, config.timeout, json_data=body)
    except ServiceNowAPIError as exc:
        unanswered = exc.details.get("kind") in ("timeout", "connection", "request")
        if not unanswered and (exc.status or 0) < 500:
            raise  # refused, or never sent
        raise ServiceNowAPIError(
            f"{exc} | Hint: {_MAYBE_ORDERED}",
            status=exc.status,
            details={**exc.details, "hint": _MAYBE_ORDERED},
            diagnostics=exc.diagnostics,
        ) from exc
    order = record_result(parse_json_response(response, url))
    request_id = order.get("request_id") or order.get("sys_id")
    result = {
        "request_number": order.get("request_number") or order.get("number"),
        "request_sys_id": request_id,
        "item": item.get("name"),
        "quantity": quantity,
    }
    if request_id:
        result["request_url"] = record_url(config.api_url, "sc_request", request_id)
    return result
