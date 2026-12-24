"""AuditMiddleware: one JSON line per call, never values, never stdout."""

import json
import logging
from typing import Any, List
from unittest.mock import Mock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from servicenow_mcp.middleware import audit
from servicenow_mcp.server import mcp
from servicenow_mcp.tools import catalog_tools, table_tools, update_set_tools
from tests.conftest import init_test_services, sn_response


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: List[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(record.getMessage()))


@pytest.fixture
def captured(tmp_path) -> _Capture:
    audit.configure_audit_log(str(tmp_path / "audit.jsonl"))
    handler = _Capture()
    audit.logger.addHandler(handler)
    yield handler
    audit.logger.removeHandler(handler)


@pytest.fixture
def sn_mock(monkeypatch) -> Mock:
    mock = Mock(
        return_value=sn_response({"result": [{"sys_id": "1", "number": "INC1"}]})
    )
    monkeypatch.setattr(table_tools, "make_sn_request", mock)
    monkeypatch.setattr(catalog_tools, "make_sn_request", mock)
    return mock


@pytest.mark.asyncio
async def test_ok_line_has_keys_not_values(
    captured: _Capture, sn_mock: Mock, capsys
) -> None:
    init_test_services()
    async with Client(mcp) as client:
        await client.call_tool(
            "list_records",
            {
                "table_name": "incident",
                "query": "active=true^user_password=hunter2",
                "limit": 5,
            },
        )
        sn_mock.return_value = sn_response({"result": {"sys_id": "1"}})
        await client.call_tool(
            "create_record",
            {"table_name": "incident", "data": {"short_description": "SECRET-VALUE"}},
        )
        # Refused for its answers, and still logged by their names only.
        with pytest.raises(ToolError):
            await client.call_tool(
                "order_catalog_item",
                {"sys_id": "1", "variables": {"pin": "SECRET-ANSWER"}},
            )
    assert [line["outcome"] for line in captured.lines] == ["ok", "ok", "error"]
    first, second, order = captured.lines
    assert order["data_keys"] == ["pin"]
    assert "SECRET-ANSWER" not in json.dumps(order)
    assert first["event"] == "tool_call" and first["name"] == "list_records"
    assert first["table"] == "incident" and first["limit"] == 5
    assert first["user"] == "admin" and first["auth_mode"] == "service-account"
    assert "hunter2" not in first["query"] and "[REDACTED]" in first["query"]
    assert "read" in first["tags"]
    assert second["data_keys"] == ["short_description"]
    assert "SECRET-VALUE" not in json.dumps(second)
    assert captured.lines[0]["run_id"] == audit.RUN_ID
    assert capsys.readouterr().out == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["update_set_sys_id", "update_set_id"])
async def test_an_update_set_is_logged_under_either_name(
    captured: _Capture, monkeypatch, name: str
) -> None:
    init_test_services()
    answer = Mock(return_value=sn_response({"result": []}))
    monkeypatch.setattr(update_set_tools, "make_sn_request", answer)
    async with Client(mcp) as client:
        await client.call_tool("list_update_set_changes", {name: "a" * 32})
    assert captured.lines[0]["sys_id"] == "a" * 32


@pytest.mark.asyncio
async def test_error_denied_and_unknown_outcomes(
    captured: _Capture, sn_mock: Mock
) -> None:
    init_test_services()
    sn_mock.side_effect = RuntimeError("boom")
    async with Client(mcp) as client:
        with pytest.raises(ToolError):
            await client.call_tool("list_records", {"table_name": "incident"})
        with pytest.raises(ToolError):
            await client.call_tool("list_records", {"table_name": "incident^ORx"})
        with pytest.raises(ToolError):
            await client.call_tool("no_such_tool", {})
    outcomes = [line["outcome"] for line in captured.lines]
    assert outcomes == ["error", "denied", "unknown_tool"]
    # An exception this server did not raise is named by its classes, never by
    # its text, which can quote arguments or data.
    assert captured.lines[0]["error"] == "ToolError <- RuntimeError"
    assert "Invalid table name" in captured.lines[1]["error"]


@pytest.mark.asyncio
async def test_resource_read_line(captured: _Capture, monkeypatch) -> None:
    init_test_services()
    monkeypatch.setattr(
        "servicenow_mcp.server.make_sn_request",
        Mock(return_value=sn_response({"result": []})),
    )
    async with Client(mcp) as client:
        await client.read_resource("servicenow://help/query-syntax")
        await client.read_resource("servicenow://schema/incident")
    assert captured.lines[0]["event"] == "resource_read"
    assert captured.lines[0]["name"] == "servicenow://help/query-syntax"
    assert captured.lines[1]["table"] == "incident"


@pytest.mark.asyncio
async def test_skill_resource_read_line(captured: _Capture) -> None:
    """Every skill load is audited; an unknown URI is labelled unknown_resource."""
    init_test_services()
    async with Client(mcp) as client:
        await client.read_resource("skill://analyzing-access/SKILL.md")
        with pytest.raises(Exception):
            await client.read_resource("skill://no-such-skill/SKILL.md")
    assert captured.lines[0]["event"] == "resource_read"
    assert captured.lines[0]["name"] == "skill://analyzing-access/SKILL.md"
    assert captured.lines[0].get("table") is None  # None fields are not emitted
    assert captured.lines[0]["outcome"] == "ok"
    assert captured.lines[1]["outcome"] == "unknown_resource"


def test_truncated_response_is_detected() -> None:
    """ResponseLimitingMiddleware returns (never raises) a suffixed result."""
    from fastmcp.tools.base import ToolResult
    from mcp.types import TextContent

    plain = ToolResult(content=[TextContent(type="text", text="{}")])
    cut = ToolResult(
        content=[TextContent(type="text", text="{...}" + audit.TRUNCATION_SUFFIX)]
    )
    assert audit._is_truncated(plain) is False
    assert audit._is_truncated(cut) is True


@pytest.mark.asyncio
async def test_off_emits_nothing(sn_mock: Mock) -> None:
    init_test_services()
    assert audit.configure_audit_log("off") is False
    handler = _Capture()
    audit.logger.addHandler(handler)
    try:
        async with Client(mcp) as client:
            await client.call_tool("list_records", {"table_name": "incident"})
    finally:
        audit.logger.removeHandler(handler)
    assert handler.lines == []


@pytest.mark.asyncio
async def test_file_target_writes_json_lines(tmp_path, sn_mock: Mock) -> None:
    init_test_services()
    path = tmp_path / "audit.jsonl"
    assert audit.configure_audit_log(str(path)) is True
    async with Client(mcp) as client:
        await client.call_tool("list_records", {"table_name": "incident"})
    audit.configure_audit_log("off")
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(lines) == 1 and lines[0]["name"] == "list_records"


def test_redact_query_logs_a_huge_query_by_its_length_only() -> None:
    limit = audit.QUERY_MAX_INPUT
    assert audit.redact_query("a" * (limit + 1)) == (
        f"<query of {limit + 1} characters, not logged>"
    )
    kept = audit.redact_query("password=x^" + "a" * (limit - 11))
    assert kept.startswith("password=[REDACTED]^") and kept.endswith("…")


def test_redact_query_masking_is_linear_in_a_run_of_keywords() -> None:
    """Unbounded, the field-name part made a 64 KB run of keywords take ~11 s."""
    import time

    run = "password" * 8000  # 64,000 characters, no operator
    start = time.perf_counter()
    audit._REDACT_RE.sub(r"\1[REDACTED]", run)
    assert time.perf_counter() - start < 1.0


def test_redact_query_masks_sensitive_values() -> None:
    q = "active=true^user_password=abc^api_keyLIKEsecret^nameSTARTSWITHbob"
    assert audit.redact_query(q) == (
        "active=true^user_password=[REDACTED]^api_keyLIKE[REDACTED]^nameSTARTSWITHbob"
    )
    assert len(audit.redact_query("a=" + "b" * 500)) <= audit.QUERY_MAX_CHARS + 1


def test_identity_for_client_credentials(monkeypatch, cc_auth_config) -> None:
    from tests.conftest import make_server_config

    monkeypatch.setattr(
        audit, "_current_config", lambda: make_server_config(auth=cc_auth_config)
    )
    assert audit._identity() == ("service-account", "oauth-client:test-client-id")


def test_identity_for_static_and_oauth_tokens(monkeypatch) -> None:
    from fastmcp.server.auth.auth import AccessToken

    static = AccessToken(
        token="t",
        client_id="static-client-1",
        scopes=[],
        claims={"sn_auth": "service-account"},
    )
    monkeypatch.setattr("fastmcp.server.dependencies.get_access_token", lambda: static)
    assert audit._identity() == ("static-token", "static-client-1")
    # Behind MultiAuth the configured name survives as original_client_id.
    multi = AccessToken(
        token="t",
        client_id='["configured:abc", "ci", null, null]',
        original_client_id="ci",
        scopes=[],
        claims={"sn_auth": "service-account"},
    )
    monkeypatch.setattr("fastmcp.server.dependencies.get_access_token", lambda: multi)
    assert audit._identity() == ("static-token", "ci")
    user = AccessToken(
        token="t", client_id="c", scopes=[], claims={"user_name": "jane"}
    )
    monkeypatch.setattr("fastmcp.server.dependencies.get_access_token", lambda: user)
    assert audit._identity() == ("oauth", "jane")


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        (
            "list_records",
            {"query": "password=hunter2abc", "limit": 1},
            "ValidationError: table_name: missing_argument",
        ),
        (
            "list_records",
            {"table_name": "incident", "query": ["u_password=hunter2abc"]},
            "ValidationError: query: string_type",
        ),
        (
            "create_record",
            {"data": {"u_note": "hunter2abc"}},
            "ValidationError: table_name: missing_argument",
        ),
        (
            "list_records",
            {
                "table_name": "incident",
                "query": "javascript:x()^u_passwordLIKEhunter2abc",
            },
            None,
        ),
        (
            "get_record",
            {"table_name": "incident", "sys_id": "u_pw=hunter2abc"},
            "PolicyError: Invalid sys_id (15 characters): only letters, digits and "
            "underscores are allowed",
        ),
        (
            "list_records",
            {"table_name": "incident", "limit": "u_pw=hunter2abc"},
            "ValidationError: limit: int_parsing",
        ),
        (
            "list_records",
            {"table_name": "incident", "password=hunter2abc": 1},
            "ValidationError: <unexpected argument>: unexpected_keyword_argument",
        ),
        (
            "list_records",
            {"table_name": "incident", "fields": "number,u_pw=hunter2abc"},
            "PolicyError: Invalid fields (22 characters): expected a "
            "comma-separated list of field names",
        ),
        (
            "list_records",
            {"table_name": "incident", "order_by": "number^u_pw=hunter2abc"},
            "PolicyError: Invalid order_by (22 characters): expected a field name, "
            "optionally prefixed with '-'",
        ),
        (
            "get_record",
            {"table_name": "inc/hunter2abc", "sys_id": "a" * 32},
            "PolicyError: Invalid table name (14 characters): only letters, digits "
            "and underscores are allowed",
        ),
    ],
)
async def test_the_audit_error_never_repeats_an_argument_value(
    captured: Any, tool: str, args: dict, expected: Any
) -> None:
    init_test_services(write_enabled=True)
    async with Client(mcp) as client:
        await client.call_tool(tool, args, raise_on_error=False)
    line = captured.lines[-1]
    assert "hunter2abc" not in json.dumps(line)
    if expected is not None:
        assert line["error"] == expected
    else:
        assert line["error"].startswith(
            "PolicyError: Query rejected: unsafe javascript:"
        )
        assert "(at character 1)" in line["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent", "logged"), [(5, 5), ("20", 20), (" 20", 20), (20.0, 20), (True, 1)]
)
async def test_a_limit_validation_accepts_is_logged_as_its_number(
    captured: _Capture, sn_mock: Mock, sent: Any, logged: int
) -> None:
    """The middleware sees arguments before validation coerces them."""
    init_test_services()
    async with Client(mcp) as client:
        await client.call_tool(
            "list_records", {"table_name": "incident", "limit": sent}
        )
    (line,) = captured.lines
    assert line["outcome"] == "ok" and line["limit"] == logged


@pytest.mark.asyncio
@pytest.mark.parametrize("tail", ["", "?z=/", "%2Fx"])
async def test_a_refused_schema_uri_is_logged_as_its_template(
    captured: _Capture, tail: str
) -> None:
    init_test_services()
    async with Client(mcp) as client:
        with pytest.raises(Exception):
            await client.read_resource(f"servicenow://schema/u_pw=hunter2abc{tail}")
    (line,) = captured.lines
    assert "hunter2abc" not in json.dumps(line)
    assert line["name"] == "servicenow://schema/{table_name}"
    assert "table" not in line and line["outcome"] == "denied"


@pytest.mark.parametrize("huge", [10**30, -(10**30), 1e300])
def test_a_huge_limit_is_not_logged(huge: Any) -> None:
    from servicenow_mcp.middleware.audit import _logged_limit

    assert _logged_limit(huge) is None
