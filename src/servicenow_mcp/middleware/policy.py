"""Policy middleware — identifier and query validation.

Everything here inspects *caller-supplied* tool arguments and resource URIs
before the tool body runs. Queries the server issues on its own behalf (for
example the ``user_name=javascript:gs.getUserName()`` lookup used for the
current user and for OAuth token verification) never pass through this
middleware and are unaffected.

Which tables and records a caller may read is ServiceNow's decision (ACLs, roles,
REST API access policies), not this module's: these checks only stop a tool
argument from rewriting a URL path or an encoded query.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional
from urllib.parse import unquote

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

from servicenow_mcp.utils.config import ServerConfig


class PolicyError(ToolError):
    """Raised when a call violates the server's safety policy."""


# Table names, sys_ids and other identifiers that end up in URL paths or in
# encoded queries. ServiceNow identifiers are [a-z0-9_]; anything else (``/``,
# ``?``, ``^``, ``..``) is a traversal or query-injection attempt. Patterns end in
# ``\Z``, not ``$``, which also matches before a final newline.
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+\Z")
ORDER_BY_RE = re.compile(r"^-?[A-Za-z0-9_.]+\Z")
FIELD_LIST_RE = re.compile(r"^\s*[A-Za-z0-9_.]+(\s*,\s*[A-Za-z0-9_.]+)*\s*$")
STATE_RE = re.compile(r"^[A-Za-z_ ]+\Z")

JS_PREFIX_RE = re.compile(r"javascript:", re.IGNORECASE)
# The only server-side script allowed in an encoded query: GlideSystem date
# helpers. Either a relative helper with a numeric (or empty) argument —
# gs.daysAgo(7), gs.daysAgoStart(1), gs.beginningOfToday(),
# gs.beginningOfLastWeek(), gs.monthsAgoStart(1), gs.nowDateTime() ... — or
# gs.dateGenerate() with a literal date and 'start', 'end' or a literal time,
# which is how the list UI writes ON and BETWEEN ranges. Each helper must end
# the value: at ``^``, at the ``@`` that separates the ends of a range, or at
# the end of the query.
_RELATIVE_DATE_HELPER = (
    r"gs\.(?:beginningOf|endOf|daysAgo|hoursAgo|minutesAgo|monthsAgo|yearsAgo|"
    r"quartersAgo|now|nowDateTime)[A-Za-z0-9]*\(\s*-?\d*\s*\)"
)
_DATE_GENERATE = (
    r"gs\.dateGenerate\(\s*['\"]\d{4}-\d{2}-\d{2}['\"]\s*,"
    r"\s*['\"](?:start|end|\d{2}:\d{2}:\d{2})['\"]\s*\)"
)
SAFE_JS_RE = re.compile(
    rf"javascript:(?:{_RELATIVE_DATE_HELPER}|{_DATE_GENERATE})(?=[\^@]|\Z)",
    re.IGNORECASE,
)

CLASS_TOOLS = frozenset({"list_ci", "get_ci", "create_ci", "update_ci"})
FIXED_TABLES: Dict[str, str] = {
    "get_catalog_item": "sc_cat_item",
    "order_catalog_item": "sc_cat_item",
    "get_ci_relationships": "cmdb_rel_ci",
    "get_current_user": "sys_user",
    "get_system_properties": "sys_properties",
    "list_update_sets": "sys_update_set",
    "get_update_set": "sys_update_set",
    "create_update_set": "sys_update_set",
    "set_current_update_set": "sys_update_set",
    "list_update_set_changes": "sys_update_xml",
}
IDENTIFIER_ARGS = (
    "sys_id",
    "update_set_sys_id",
    "update_set_id",  # also accepted for update_set_sys_id
    "requested_for",
    "relation_type",
    "field_name",
)
FIELD_LIST_ARGS = (
    "fields",
    "group_by",
    "avg_fields",
    "min_fields",
    "max_fields",
    "sum_fields",
)
QUERY_ARGS = ("query", "having")
SCHEMA_URI_PREFIX = "servicenow://schema/"


def schema_uri_table(uri: str) -> Optional[str]:
    """The table name a ``servicenow://schema/...`` URI asks for, or None.

    Read the way FastMCP reads it: the query string is dropped and the path is
    percent-decoded. Everything after the prefix counts, so an odd URI is
    checked, and refused, rather than passed on unchecked.
    """
    if not uri.startswith(SCHEMA_URI_PREFIX):
        return None
    return unquote(re.split(r"[?#]", uri[len(SCHEMA_URI_PREFIX) :], maxsplit=1)[0])


def loggable_uri(uri: str) -> str:
    """A resource URI as a log line may show it: no query string, no refused text."""
    table = schema_uri_table(uri)
    if table is None:
        return re.split(r"[?#]", uri, maxsplit=1)[0]
    return SCHEMA_URI_PREFIX + (table if IDENTIFIER_RE.match(table) else "{table_name}")


def _current_config() -> Optional[ServerConfig]:
    # Imported lazily: server.py registers this middleware at import time.
    try:
        from servicenow_mcp.server import get_config_or_none
    except Exception:
        return None
    return get_config_or_none()


def resolve_table(tool_name: str, arguments: Dict[str, Any]) -> Optional[str]:
    """Return the ServiceNow table a tool call targets, or None if unknown."""
    table = arguments.get("table_name")
    if isinstance(table, str):
        return table
    if tool_name in CLASS_TOOLS:
        class_name = arguments.get("class_name")
        return class_name if isinstance(class_name, str) else "cmdb_ci"
    return FIXED_TABLES.get(tool_name)


def _described(value: Any) -> str:
    """A refused value by its size, never its text: the refusal reaches the
    audit line, and the caller already has its own input."""
    if isinstance(value, str):
        return f"({len(value)} character{'' if len(value) == 1 else 's'})"
    return f"({type(value).__name__}, not a string)"


def check_identifier(name: str, value: Any) -> None:
    """Reject identifiers that could rewrite a URL path or an encoded query."""
    if value is None:
        return
    if not isinstance(value, str) or not IDENTIFIER_RE.match(value):
        raise PolicyError(
            f"Invalid {name} {_described(value)}: only letters, digits and "
            "underscores are allowed"
        )


def find_unsafe_js(value: str) -> Optional[str]:
    """Return the first unsafe ``javascript:`` expression in *value*, or None.

    Every occurrence is checked — a safe helper earlier in the query does not
    excuse an unsafe one later.
    """
    start = unsafe_js_start(value)
    return None if start is None else value[start : start + 80]


def unsafe_js_start(value: str) -> Optional[int]:
    """Where the first unsafe ``javascript:`` expression in *value* starts."""
    for match in JS_PREFIX_RE.finditer(value):
        if not SAFE_JS_RE.match(value, match.start()):
            return match.start()
    return None


def check_query(name: str, value: Any, config: ServerConfig) -> None:
    """Reject caller-supplied encoded queries containing arbitrary server-side script."""
    if value is None or config.allow_js_queries:
        return
    if not isinstance(value, str):
        return
    start = unsafe_js_start(value)
    if start is not None:
        # The query-syntax resource is served only with the skills on.
        see = " (servicenow://help/query-syntax)" if config.skills else ""
        raise PolicyError(
            f"Query rejected: unsafe javascript: expression in {name} "
            f"(at character {start + 1}). Only GlideSystem date helpers such as "
            "javascript:gs.daysAgo(7), javascript:gs.beginningOfToday() or "
            "javascript:gs.dateGenerate('2026-10-01','start') are allowed; use the "
            f"RELATIVE* operators or ON/BETWEEN ranges instead{see}, "
            "or start the server with --allow-js-queries (SERVICENOW_ALLOW_JS_QUERIES=true). "
            "To filter on records of another table, query that table first, then pass "
            "their sys_ids with the IN operator (fieldINsys_id1,sys_id2)."
        )


def validate_tool_call(
    tool_name: str, arguments: Dict[str, Any], config: ServerConfig
) -> None:
    """Apply every policy check to one tool invocation."""
    table = resolve_table(tool_name, arguments)
    if table is not None:
        check_identifier("table name", table)

    for arg in IDENTIFIER_ARGS:
        if arg in arguments:
            check_identifier(arg, arguments[arg])

    state = arguments.get("state")
    if state is not None and (not isinstance(state, str) or not STATE_RE.match(state)):
        raise PolicyError(
            f"Invalid state {_described(state)}: expected letters, spaces and "
            "underscores"
        )

    order_by = arguments.get("order_by")
    if order_by is not None and (
        not isinstance(order_by, str) or not ORDER_BY_RE.match(order_by)
    ):
        raise PolicyError(
            f"Invalid order_by {_described(order_by)}: expected a field name, "
            "optionally prefixed with '-'"
        )

    for arg in FIELD_LIST_ARGS:
        value = arguments.get(arg)
        if value is not None and (
            not isinstance(value, str) or not FIELD_LIST_RE.match(value)
        ):
            raise PolicyError(
                f"Invalid {arg} {_described(value)}: expected a comma-separated "
                "list of field names"
            )

    for arg in QUERY_ARGS:
        if arg in arguments:
            check_query(arg, arguments[arg], config)


class PolicyMiddleware(Middleware):
    """Validate identifiers and harden caller queries on every call."""

    async def on_call_tool(
        self, context: MiddlewareContext, call_next: CallNext
    ) -> Any:
        config = _current_config()
        if config is not None:
            validate_tool_call(
                context.message.name, dict(context.message.arguments or {}), config
            )
        return await call_next(context)

    async def on_read_resource(
        self, context: MiddlewareContext, call_next: CallNext
    ) -> Any:
        table = schema_uri_table(str(context.message.uri))
        if table is not None:
            check_identifier("table name", table)
        return await call_next(context)
