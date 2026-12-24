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

With ``search``, a choice field also carries its ``choices`` (value and label,
in sequence order), read from ``sys_choice``, so a model filters on the stored
value instead of guessing it from the label. ``sys_choice`` needs the
personalize_choices role. After a 403 there, the choices come from the form's
UI metadata (``/api/now/ui/meta/{table}``), an UNDOCUMENTED endpoint (owner
decision, 2026-12-16): see ``_ui_meta_choices``. If that read fails in any way,
``choices_note`` says the values could not be read; the schema itself never
fails because of choices.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from requests import RequestException

from servicenow_mcp.utils.http import (
    ServiceNowAPIError,
    build_url,
    parse_json_response,
    result_rows,
)

logger = logging.getLogger(__name__)

MAX_DEPTH = 10
# choice is read to find the choice fields; it is not returned.
DICTIONARY_FIELDS = "name,element,column_label,internal_type,mandatory,reference,choice"
# Rows read across the hierarchy when search= filters them: search looks at
# every field, so its read does not stop at limit.
SEARCH_BUDGET = 1000
# Some clients shorten long tool results (StarShell keeps the first 10,000
# characters). Fields of parent tables come last, so they are lost first: past
# this size the result says so, ahead of the fields.
LONG_RESULT_CHARS = 8000
LONG_CHOICES_NOTE = (
    "Long result: the choice lists make it long, and a client that shortens "
    "long results drops the last fields first. Narrow search= so fewer fields "
    "match."
)
LONG_RESULT_NOTE = (
    "Long result: fields of parent tables come last, so a client that shortens "
    "long results drops them first. To find one, call get_table_schema with search= "
    "and part of its name or label."
)

# A search= result lists choices only when it returns at most this many choice
# fields, so the result stays small.
MAX_CHOICE_FIELDS = 10
# sys_choice rows read for those fields, at most.
CHOICE_BUDGET = 1000
# Table and field names that may go into a sys_choice query unchanged.
_NAME_RE = re.compile(r"[A-Za-z0-9_]+\Z")
# Not stored values: "" is the form's "-- None --" entry, and a sys_choice row
# with value NULL_OVERRIDE only relabels that entry.
_NOT_A_VALUE = ("", "NULL_OVERRIDE")
CHOICES_FAILED = (
    "Choice values could not be read (the sys_choice request failed). Do not "
    "guess a stored value from a label or from its position in a list; say that "
    "the value is unverified."
)


def _refused(exc: BaseException) -> bool:
    """Whether a request failed with HTTP 403 itself.

    By the status api_request records, not by the text: an instance's own error
    message can say "(403)", and over HTTP the text is reworded.
    """
    return isinstance(exc, ServiceNowAPIError) and exc.status == 403


def choices_refused(table_name: str) -> str:
    """The ``choices_note`` when sys_choice answers 403."""
    return (
        "Choice values could not be read: sys_choice refused this identity "
        "(403). Reading it needs the personalize_choices role. Do not guess a "
        "stored value from a label or from its position in a list. The values "
        f'in use, with their labels: aggregate_records(table_name="{table_name}", '
        'group_by="<field>", display_value="all"). For any other value, say '
        "that it is unverified."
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


def _text(value: Any) -> str:
    """A Table API value as text: {"link", "value"} gives its value."""
    if isinstance(value, dict):
        value = value.get("value")
    return "" if value is None else str(value)


def _has_choices(row: Dict[str, Any]) -> bool:
    """Whether a sys_dictionary row has a choice list.

    ``choice`` is 0 (none), 1 (dropdown with -- None --), 2 (suggestion) or
    3 (dropdown without -- None --); a field of type choice has one too.
    """
    choice = _text(row.get("choice")).strip()
    kind = _reference_value(row.get("internal_type"))
    return choice not in ("", "0") or kind == "choice"


def _sequence(row: Dict[str, Any]) -> int:
    try:
        return int(_text(row.get("sequence")).strip())
    except ValueError:
        return 0


def _read_sys_choice(
    api_url: str, timeout: int, hierarchy: List[str], names: List[str]
) -> Tuple[Dict[str, List[Dict[str, str]]], bool]:
    """Each field's active English choices, and whether the read hit its budget.

    One read for all fields. A table's own choices replace its parent's, so
    each field takes the rows of the most specific table in ``hierarchy``
    that has any. Rows are sorted by sequence (a number sent as a string);
    a value listed twice (once per dependent value) is kept once.
    """
    from servicenow_mcp.server import make_sn_request

    tables = [t for t in hierarchy if _NAME_RE.match(t)]
    elements = [n for n in names if _NAME_RE.match(n)]
    if not tables or not elements:
        return {}, False
    url = build_url(api_url, "table", "sys_choice")
    response = make_sn_request(
        "GET",
        url,
        timeout,
        params={
            "sysparm_query": (
                f"nameIN{','.join(tables)}^elementIN{','.join(elements)}"
                "^inactive=false^language=en^ORDERBYsequence^ORDERBYlabel"
            ),
            "sysparm_fields": "name,element,value,label,sequence",
            "sysparm_limit": CHOICE_BUDGET,
            "sysparm_exclude_reference_link": "true",
        },
    )
    rows = result_rows(parse_json_response(response, url))
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for row in rows:
        if _text(row.get("value")) in _NOT_A_VALUE:
            # Before the pick: a table whose only row relabels "-- None --"
            # does not hide its parent's choices.
            continue
        key = (_text(row.get("name")), _text(row.get("element")))
        grouped.setdefault(key, []).append(row)
    choices: Dict[str, List[Dict[str, str]]] = {}
    for name in elements:
        picked = next(
            (grouped[(t, name)] for t in tables if grouped.get((t, name))), None
        )
        if not picked:
            continue
        seen: Set[str] = set()
        listed: List[Dict[str, str]] = []
        for row in sorted(picked, key=_sequence):
            value = _text(row.get("value"))
            if value in seen:
                continue
            seen.add(value)
            listed.append({"value": value, "label": _text(row.get("label"))})
        if listed:
            choices[name] = listed
    return choices, len(rows) >= CHOICE_BUDGET


# --- UNDOCUMENTED FALLBACK: the form's UI metadata ---------------------------
# GET /api/now/ui/meta/{table} is the web UI's own endpoint for a form's
# metadata. It is NOT in ServiceNow's documented REST API reference; this
# server otherwise builds only on documented surface. The owner decided on
# 2026-12-16 to use it, on the condition that it fails gracefully:
# - it is read only after sys_choice answered 403, once per call;
# - the result says so (choices_source: "ui_meta", and UI_META_NOTE);
# - any failure (an HTTP error, a timeout, HTML, a shape this code does not
#   know, one malformed entry in a list) gives the same result as without it:
#   the sys_choice 403 note, and no partial list.
# Why: a read-only identity (itil, snc_read_only, personalize_dictionary) is
# refused by sys_choice, which needs personalize_choices, but reads
# result.columns[<field>].choices here. On a base system (2026-12-16) 17 of 18
# choice fields across 5 tables gave the same values, labels and order as
# sys_choice; the 18th differed only by sys_choice's NULL_OVERRIDE row.
# Known limits, shared with every request this server makes: under OAuth a
# 401 here refreshes the token and retries once (api_request), and the
# timeout bounds each wait, not redirects plus a slow body together.
# To remove it: delete this section and its one use in _add_choices.
UI_META_TIMEOUT = 10
UI_META_NOTE = (
    "These choices come from the form's UI metadata (/api/now/ui/meta), "
    "because sys_choice refused this identity (403; reading it needs the "
    "personalize_choices role). That endpoint is not part of ServiceNow's "
    "documented REST API. They are the values the form offers: filter on the "
    "value."
)


def _ui_meta_list(entries: Any) -> Optional[List[Dict[str, str]]]:
    """One column's choices in list order, or None if any entry is malformed.

    Each entry must be an object with a text or whole-number ``value`` and a
    text ``label``; one that is not makes the whole list unusable, so a list
    is never returned in part.
    """
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        value, label = entry.get("value"), entry.get("label")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        if not isinstance(label, str):
            return None
    seen: Set[str] = set()
    listed: List[Dict[str, str]] = []
    for entry in sorted(entries, key=_sequence):
        value = str(entry["value"])
        if value in seen or value in _NOT_A_VALUE:
            continue
        seen.add(value)
        listed.append({"value": value, "label": entry["label"]})
    return listed or None


def _ui_meta_choices(
    api_url: str, timeout: int, table_name: str, names: List[str]
) -> Dict[str, List[Dict[str, str]]]:
    """Each field's choices from the form's UI metadata; {} on any failure.

    One read for the table: the platform has already resolved which table's
    choices apply. Nothing raised here reaches the caller.
    """
    from servicenow_mcp.server import make_sn_request

    if not _NAME_RE.match(table_name):
        return {}
    url = build_url(api_url, "ui", "meta", table_name)
    try:
        response = make_sn_request("GET", url, min(timeout, UI_META_TIMEOUT))
        data = parse_json_response(response, url)
        result = data.get("result") if isinstance(data, dict) else None
        columns = result.get("columns") if isinstance(result, dict) else None
        if not isinstance(columns, dict):
            return {}
        choices: Dict[str, List[Dict[str, str]]] = {}
        for name in names:
            column = columns.get(name)
            listed = _ui_meta_list(
                column.get("choices") if isinstance(column, dict) else None
            )
            if listed:
                choices[name] = listed
        return choices
    except Exception as exc:  # noqa: BLE001 - any failure means "no fallback"
        # The class only: an error's text can carry the instance URL.
        logger.debug(
            "ui/meta fallback unavailable for %s: %s", table_name, type(exc).__name__
        )
        return {}


def _add_choices(
    fields: List[Dict[str, Any]],
    choice_names: Set[str],
    hierarchy: List[str],
    *,
    table_name: str,
    api_url: str,
    timeout: int,
) -> Dict[str, str]:
    """Add ``choices`` to the returned choice fields, in place.

    Returns the top-level keys to add to the result (``choices_source``,
    ``choices_note``). Never raises because of choices: the schema is the
    answer, choices are extra.
    """
    targets = [f for f in fields if f["name"] in choice_names]
    if not targets:
        return {}
    if len(targets) > MAX_CHOICE_FIELDS:
        return {
            "choices_note": (
                f"{len(targets)} of these fields are choice fields; choices are "
                f"listed only when search= returns at most {MAX_CHOICE_FIELDS}. "
                "Use a longer search to see a field's choices."
            )
        }
    names = [str(f["name"]) for f in targets]
    keys: Dict[str, str] = {}
    notes: List[str] = []
    try:
        by_name, budget_hit = _read_sys_choice(api_url, timeout, hierarchy, names)
    except (ServiceNowAPIError, RequestException, ValueError, RecursionError) as exc:
        # ValueError and RecursionError: a body the JSON parser rejects in a
        # way parse_json_response does not wrap (deep nesting).
        if not _refused(exc):
            logger.debug("sys_choice read failed: %s", type(exc).__name__)
            return {"choices_note": CHOICES_FAILED}
        # UNDOCUMENTED FALLBACK: see _ui_meta_choices.
        by_name = _ui_meta_choices(api_url, timeout, table_name, names)
        if not by_name:
            return {"choices_note": choices_refused(table_name)}
        budget_hit = False
        keys["choices_source"] = "ui_meta"
        notes.append(UI_META_NOTE)
    missing: List[str] = []
    for field in targets:
        listed = by_name.get(str(field["name"]))
        if listed:
            field["choices"] = listed
        else:
            missing.append(str(field["name"]))
    if budget_hit:
        notes.append(
            f"Only the first {CHOICE_BUDGET} choices were read, so a list may be "
            "incomplete."
        )
    if missing and keys.get("choices_source") == "ui_meta":
        notes.append(
            f"The form's metadata gave no usable choices for {', '.join(missing)}, "
            "and sys_choice refused this identity (it needs personalize_choices). "
            "Do not guess those values. The values in use, with their labels: "
            f'aggregate_records(table_name="{table_name}", group_by="<field>", '
            'display_value="all").'
        )
    elif missing:
        notes.append(
            f"No active choices were found for {', '.join(missing)}: they may "
            "be hidden from this identity or defined elsewhere. Do not guess "
            "those values."
        )
    if notes:
        keys["choices_note"] = " ".join(notes)
    return keys


def fetch_table_schema(
    table_name: str,
    *,
    limit: int,
    timeout: int,
    api_url: str,
    include_inherited: bool = True,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """Return ``{"table", "hierarchy", "field_count"[, "truncated"][, "note"][, "choices_source"][, "choices_note"], "fields"}``.

    Each table in the hierarchy is queried separately, direct table first,
    with a shrinking budget so inherited columns never crowd out the table's
    own columns when ``limit`` is reached. With ``search``, up to
    ``SEARCH_BUDGET`` rows are read across the hierarchy, the fields whose
    name or label contains ``search`` (any case) are kept, and ``limit``
    applies to those; when at most ``MAX_CHOICE_FIELDS`` of them are choice
    fields, each gets its ``choices`` from ``sys_choice``.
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
    choice_names: Set[str] = set()
    budget_hit = False
    remaining = SEARCH_BUDGET if needle else limit
    url = build_url(api_url, "table", "sys_dictionary")
    for table in hierarchy:
        if budget_hit:
            break
        # One row more than the budget tells "exactly full" from "cut". A child
        # table can redefine columns listed already: those use no budget.
        page = remaining + 1 + len(seen)
        try:
            response = make_sn_request(
                "GET",
                url,
                timeout,
                params={
                    "sysparm_query": f"name={table}^internal_type!=collection",
                    "sysparm_fields": DICTIONARY_FIELDS,
                    "sysparm_limit": page,
                    # internal_type and reference as plain names, not
                    # {"link": "https://<instance>/...", "value": ...}
                    "sysparm_exclude_reference_link": "true",
                },
            )
        except ServiceNowAPIError as exc:
            if exc.status != 403:
                raise
            # The base system's sys_dictionary ACLs need personalize_dictionary
            # (admin includes it); itil and snc_read_only are not enough.
            hint = (
                "reading table schemas (sys_dictionary) needs the "
                "personalize_dictionary role"
            )
            raise ServiceNowAPIError(
                f"{exc} | Hint: {hint}",
                status=exc.status,
                details={**exc.details, "hint": hint},
                diagnostics=exc.diagnostics,
            ) from exc
        rows = result_rows(parse_json_response(response, url))
        fresh = []
        for row in rows:
            name = row.get("element")
            # A column a child table redefines (sys_id on every table, an
            # overridden label) is listed once, as the most specific table has it.
            # A dictionary row whose element is not a string is no column.
            if not isinstance(name, str) or not name or name in seen:
                continue
            seen.add(name)
            fresh.append(row)
        for row in fresh[:remaining]:
            fields.append(
                _field(row, _reference_value(row.get("name")) or table, table_name)
            )
            if _has_choices(row):
                choice_names.add(str(row.get("element")))
        # More columns than the budget, or a full page that may hide some:
        # anything further down the hierarchy (or on this table) did not fit.
        budget_hit = len(fresh) > remaining or len(rows) >= page
        remaining -= min(len(fresh), remaining)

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

    choice_keys: Dict[str, str] = {}
    if needle:
        # Only a search= result: the default result stays compact.
        choice_keys = _add_choices(
            fields,
            choice_names,
            hierarchy,
            table_name=table_name,
            api_url=api_url,
            timeout=timeout,
        )
        if len(json.dumps(fields, separators=(",", ":"))) > LONG_RESULT_CHARS:
            # Long choice lists: say so ahead of the fields, as for a long
            # default result.
            notes.append(LONG_CHOICES_NOTE)

    # Built in this order so the metadata keys come before fields.
    result: Dict[str, Any] = {
        "table": table_name,
        "hierarchy": hierarchy,
        "field_count": len(fields),
    }
    if truncated:
        result["truncated"] = True
    if notes:
        result["note"] = " ".join(notes)
    result.update(choice_keys)
    result["fields"] = fields
    return result
