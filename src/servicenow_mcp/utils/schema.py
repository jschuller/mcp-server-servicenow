"""Table schema (sys_dictionary) fetching with super_class inheritance.

Shared by the ``get_table_schema`` tool and the ``servicenow://schema/{table}``
resource. ServiceNow stores each table's *own* columns under its name in
``sys_dictionary``; inherited columns (``incident`` → ``task``) live under the
parent. Without walking ``sys_db_object.super_class`` an ``incident`` schema
looks like it has no ``number`` or ``short_description``.

The result is compact: clients such as ServiceNow's StarShell cut a tool
result at 10,000 characters, and a large table's full dictionary (change_request
has 113 fields) would lose its inherited fields there. Each field carries
name, label and type; reference, mandatory and defined_in appear only when
they say something. The metadata keys come before ``fields``, so a client that
cuts the text still keeps them.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set

from servicenow_mcp.utils.http import (
    ServiceNowAPIError,
    build_url,
    parse_json_response,
    result_rows,
)

logger = logging.getLogger(__name__)

MAX_DEPTH = 10
DICTIONARY_FIELDS = "name,element,column_label,internal_type,mandatory,reference"
# Rows read across the hierarchy when search= filters them: search looks at
# every field, so its read does not stop at limit.
SEARCH_BUDGET = 1000
# Some clients shorten long tool results (StarShell keeps the first 10,000
# characters). Fields of parent tables come last, so they are lost first: past
# this size the result says so, ahead of the fields.
LONG_RESULT_CHARS = 8000
LONG_RESULT_NOTE = (
    "Long result: fields of parent tables come last, so a client that shortens "
    "long results drops them first. To find one, call get_table_schema with search= "
    "and part of its name or label."
)


def _reference_value(value: Any) -> str:
    """Table API reference fields arrive as {"link", "value"} or as a string."""
    if isinstance(value, dict):
        return str(value.get("value") or "")
    if isinstance(value, str):
        return value
    return ""


def table_hierarchy(api_url: str, table_name: str, timeout: int) -> List[str]:
    """Return [table, parent, grandparent, ...] by walking sys_db_object by sys_id.

    Degrades to ``[table_name]`` when ``sys_db_object`` is unreadable (403 for
    non-admin OAuth users) or the table is unknown.
    """
    return _walk_hierarchy(api_url, table_name, timeout)[0]


def _walk_hierarchy(
    api_url: str, table_name: str, timeout: int
) -> tuple[List[str], bool]:
    """The hierarchy, and whether the walk was refused part-way."""
    from servicenow_mcp.server import make_sn_request

    chain = [table_name]
    try:
        url = build_url(api_url, "table", "sys_db_object")
        response = make_sn_request(
            "GET",
            url,
            timeout,
            params={
                "sysparm_query": f"name={table_name}",
                "sysparm_fields": "name,super_class",
                "sysparm_limit": 1,
            },
        )
        rows = result_rows(parse_json_response(response, url))
        if not rows:
            return chain, False
        parent_id = _reference_value(rows[0].get("super_class"))
        depth = 0
        while parent_id and depth < MAX_DEPTH:
            url = build_url(api_url, "table", "sys_db_object", parent_id)
            response = make_sn_request(
                "GET", url, timeout, params={"sysparm_fields": "name,super_class"}
            )
            data = parse_json_response(response, url)
            row = data.get("result") if isinstance(data, dict) else None
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(row, dict) or not isinstance(name, str) or not name:
                return chain, True  # a parent we can't read: say so
            if name in chain:
                break  # a cycle
            chain.append(name)
            parent_id = _reference_value(row.get("super_class"))
            depth += 1
        if parent_id and depth >= MAX_DEPTH:
            return chain, True  # deeper than the cap: the rest is unchecked
    except ServiceNowAPIError as exc:
        logger.debug("super_class walk unavailable for %s: %s", table_name, exc)
        return chain, True
    return chain, False


def _field(row: Dict[str, Any], defined_in: str, table_name: str) -> Dict[str, Any]:
    """One compact field: keys that say nothing are left out."""
    field: Dict[str, Any] = {
        "name": row.get("element"),
        "label": row.get("column_label") or "",
        "type": _reference_value(row.get("internal_type")),
    }
    reference = _reference_value(row.get("reference"))
    if reference:
        field["reference"] = reference
    if str(row.get("mandatory")).lower() == "true":
        field["mandatory"] = True
    if defined_in != table_name:
        field["defined_in"] = defined_in
    return field


def _matches(field: Dict[str, Any], needle: str) -> bool:
    return needle in str(field["name"]).lower() or needle in str(field["label"]).lower()


def fetch_table_schema(
    table_name: str,
    *,
    limit: int,
    timeout: int,
    api_url: str,
    include_inherited: bool = True,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """Return ``{"table", "hierarchy", "field_count"[, "truncated"][, "note"], "fields"}``.

    Each table in the hierarchy is queried separately, direct table first,
    with a shrinking budget so inherited columns never crowd out the table's
    own columns when ``limit`` is reached. With ``search``, up to
    ``SEARCH_BUDGET`` rows are read across the hierarchy, the fields whose
    name or label contains ``search`` (any case) are kept, and ``limit``
    applies to those.
    """
    from servicenow_mcp.server import make_sn_request

    term = (search or "").strip()
    needle = term.lower()
    hierarchy, walk_refused = (
        _walk_hierarchy(api_url, table_name, timeout)
        if include_inherited
        else ([table_name], False)
    )

    fields: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    budget_hit = False
    remaining = SEARCH_BUDGET if needle else limit
    url = build_url(api_url, "table", "sys_dictionary")
    for table in hierarchy:
        if remaining <= 0:
            budget_hit = True
            break
        try:
            response = make_sn_request(
                "GET",
                url,
                timeout,
                params={
                    "sysparm_query": f"name={table}^internal_type!=collection",
                    "sysparm_fields": DICTIONARY_FIELDS,
                    # One row more than the budget tells "exactly full" from "cut".
                    "sysparm_limit": remaining + 1,
                    # internal_type and reference as plain names, not
                    # {"link": "https://<instance>/...", "value": ...}
                    "sysparm_exclude_reference_link": "true",
                },
            )
        except ServiceNowAPIError as exc:
            if "(403)" not in str(exc):
                raise
            # The base system's sys_dictionary ACLs need personalize_dictionary
            # (admin includes it); itil and snc_read_only are not enough.
            raise ServiceNowAPIError(
                f"{exc} | Hint: reading table schemas (sys_dictionary) needs the "
                "personalize_dictionary role"
            ) from exc
        rows = result_rows(parse_json_response(response, url))
        cut = len(rows) > remaining
        kept = 0
        for row in rows[:remaining]:
            name = row.get("element")
            # A column a child table redefines (sys_id on every table, an
            # overridden label) is listed once, as the most specific table has it.
            if not name or name in seen:
                continue
            seen.add(name)
            fields.append(
                _field(row, _reference_value(row.get("name")) or table, table_name)
            )
            kept += 1
        if cut:
            # More rows than the budget: anything further down the hierarchy
            # (or on this table) did not fit.
            budget_hit = True
            remaining = 0
        else:
            remaining -= kept

    notes: List[str] = []
    if walk_refused:
        notes.append(
            "Parent tables could not be read (sys_db_object unavailable), so the "
            "hierarchy may be incomplete and inherited fields are missing."
        )
    truncated = budget_hit
    if needle:
        matches = [f for f in fields if _matches(f, needle)]
        if budget_hit:
            notes.append(
                f"Only the first {SEARCH_BUDGET} fields were searched, so some "
                "matches may be missing."
            )
        if not matches:
            notes.append(
                f"No field name or label contains {term!r}. Try a shorter "
                "search, or leave search out to list the fields."
            )
        elif len(matches) > limit:
            truncated = True
            notes.append(
                f"{len(matches)} fields match; the first {limit} are shown. "
                "Use a longer search, or raise limit."
            )
        fields = matches[:limit]
    elif budget_hit:
        notes.append(
            f"Only the first {len(fields)} fields are shown (limit={limit}). "
            "To find a field by name or label, pass search= with part of it, "
            "or raise limit."
        )

    if not needle and any("defined_in" in f for f in fields):
        if len(json.dumps(fields, separators=(",", ":"))) > LONG_RESULT_CHARS:
            notes.append(LONG_RESULT_NOTE)

    result: Dict[str, Any] = {
        "table": table_name,
        "hierarchy": hierarchy,
        "field_count": len(fields),
    }
    if truncated:
        result["truncated"] = True
    if notes:
        result["note"] = " ".join(notes)
    result["fields"] = fields
    return result
