"""scripts/verify.py: the evidence block, the size judgement, redaction and the fake Table API.

The checks themselves run the gates (this suite among them), so main() is never called here.
"""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location(
        "verify_script", ROOT / "scripts" / "verify.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = _load_script()


def _check(name: str, passed: bool) -> Any:
    return verify.Check(name, passed, 1.25, f"evidence for {name}")


# --- the evidence block -------------------------------------------------------------------


def test_check_line() -> None:
    assert verify.check_line(_check("lint", True)) == (
        "PASS lint (1.2s) - evidence for lint"
    )
    failed = verify.Check("types", False, 0.04, "mypy:\n  2 errors\n")
    assert verify.check_line(failed) == "FAIL types (0.0s) - mypy: 2 errors"


def test_verdict_pass() -> None:
    checks = [_check(n, True) for n in ("lint", "types", "unit-tests")]
    assert verify.verdict_line(checks, ["offline"]) == (
        "VERIFY: PASS - scripts/verify.py (offline) - 3/3 checks"
    )
    assert verify.exit_code(checks) == 0


def test_verdict_fail_names_every_failed_check() -> None:
    checks = [
        _check("lint", True),
        _check("result-size", False),
        _check("live", False),
    ]
    assert verify.verdict_line(checks, ["offline", "live"]) == (
        "VERIFY: FAIL - scripts/verify.py (offline+live) - 1/3 checks; "
        "failed: result-size, live"
    )
    assert verify.exit_code(checks) == 1


def test_no_checks_is_not_a_pass() -> None:
    assert verify.verdict_line([], ["offline"]).startswith("VERIFY: FAIL")
    assert verify.exit_code([]) == 1


def test_tail_and_last_line() -> None:
    text = "\n".join(f"line {i}" for i in range(50)) + "\n\n"
    assert verify.tail(text).splitlines() == [f"line {i}" for i in range(20, 50)]
    assert verify.last_line("a\n===== 817 passed in 1.0s =====\n\n") == (
        "817 passed in 1.0s"
    )
    assert verify.last_line("") == "(no output)"


# --- result size --------------------------------------------------------------------------


def test_judge_size_passes_a_short_result_that_names_the_field() -> None:
    text = '{"fields": [{"name": "task_effective_number"}]}'
    passed, evidence = verify.judge_size(text, False)
    assert passed
    assert evidence.startswith(f"{len(text)} chars, under the 10,000 limit")


@pytest.mark.parametrize(
    ("text", "is_error", "reason"),
    [
        ('{"fields": [{"name": "number"}]}', False, "task_effective_number is missing"),
        ("Error calling tool: 403", True, "the tool returned an error"),
        ("x" * 9_979 + "task_effective_number", False, "over the 10,000 limit"),
        ("x" * 12_000 + "task_effective_number", False, "past the cut"),
    ],
)
def test_judge_size_fails(text: str, is_error: bool, reason: str) -> None:
    passed, evidence = verify.judge_size(text, is_error)
    assert not passed
    assert reason in evidence


# --- --live without a value in sight ------------------------------------------------------


def test_live_env_problem() -> None:
    url = {"SERVICENOW_INSTANCE_URL": "https://example.service-now.com"}
    assert "SERVICENOW_INSTANCE_URL is not set" in verify.live_env_problem({})
    assert "no ServiceNow credentials" in verify.live_env_problem(url)
    half = {**url, "SERVICENOW_USERNAME": "reader"}
    assert "no ServiceNow credentials" in verify.live_env_problem(half)
    assert verify.live_env_problem({**url, "SERVICENOW_API_KEY": "k" * 32}) is None
    both = {**half, "SERVICENOW_PASSWORD": "p" * 12}
    assert verify.live_env_problem(both) is None


def test_redactor_hides_the_instance_and_credentials() -> None:
    env = {
        "SERVICENOW_INSTANCE_URL": "https://example.service-now.com",
        "SERVICENOW_USERNAME": "integration.reader",
        "SERVICENOW_API_KEY": "abcdef0123456789",
        "SERVICENOW_AUTH_TYPE": "api_key",
        "SERVICENOW_TIMEOUT": "30",
        "HOME": "/home/someone",
    }
    redact = verify.redactor(env)
    text = (
        "profile=readonly instance=https://example.service-now.com auth=api_key\n"
        "user integration.reader on example.service-now.com (example) key "
        "abcdef0123456789\n13/30 passed; HOME /home/someone"
    )
    out = redact(text)
    for value in ("example", "integration.reader", "abcdef0123456789"):
        assert value not in out
    assert "instance=<SERVICENOW_INSTANCE_URL>" in out
    assert "on <instance> (<instance>)" in out
    assert "auth=api_key" in out and "13/30 passed" in out


@pytest.mark.parametrize(
    "instance",
    ["acme-test.example.com", "acme-test.example.com/", "acme-test.example.com/path"],
)
def test_redactor_handles_an_instance_without_a_scheme(instance: str) -> None:
    redact = verify.redactor({"SERVICENOW_INSTANCE_URL": instance})
    text = "GET https://acme-test.example.com/api/now/table/x failed on acme-test"
    out = redact(text)
    assert "acme-test" not in out
    assert "<instance>" in out


def test_failure_tail_redacts_before_it_cuts() -> None:
    redact = verify.redactor(
        {"SERVICENOW_INSTANCE_URL": "https://acme-test.example.com"}
    )
    host = "acme-test.example.com"
    # The host straddles the cut: slicing first would leave "test.example.com".
    text = "x" * 100 + host + "y" * (1500 - len(host) // 2)
    tail = verify.failure_tail(text, redact)
    fragments = {host[i : i + 6] for i in range(len(host) - 5)}
    assert not [f for f in fragments if f in tail]
    assert tail.startswith("<instance>") and len(tail) == 1500


def test_mock_changes_reports_stale_and_added_files(tmp_path: Path) -> None:
    plugin, copy = tmp_path / "plugin", tmp_path / "copy"
    for root, files in (
        (plugin, {"_tools.json": "old", "fixtures/a.json": "same"}),
        (
            copy,
            {"_tools.json": "new", "fixtures/a.json": "same", "fixtures/b.json": "{}"},
        ),
    ):
        for rel, body in files.items():
            path = root / "evals" / "mocks" / "servicenow" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)

    assert verify.mock_changes(copy, plugin) == [
        "evals/mocks/servicenow/_tools.json is stale",
        "evals/mocks/servicenow/fixtures/b.json would be added",
    ]
    assert verify.mock_changes(plugin, plugin) == []


def test_offline_server_env_drops_settings_and_dotenv() -> None:
    env = verify.offline_server_env(
        {"SERVICENOW_API_KEY": "real", "MCP_STATIC_TOKENS": "t", "PATH": "/bin"}
    )
    assert "SERVICENOW_API_KEY" not in env and "MCP_STATIC_TOKENS" not in env
    assert env["SERVICENOW_INSTANCE_URL"].endswith(".invalid")
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    assert env["PATH"] == "/bin"


# --- the fake Table API -------------------------------------------------------------------


@pytest.fixture
def fake() -> Any:
    fixture = json.loads(verify.SIZE_FIXTURE.read_text(encoding="utf-8"))
    return verify.FakeTableAPI(fixture, verify.FAKE_INSTANCE)


def _task_row(fake: Any, **params: Any) -> dict:
    url = f"{verify.FAKE_INSTANCE}/api/now/table/sys_dictionary"
    rows = fake("GET", url, 30, params={"sysparm_query": "name=task", **params}).json()
    return next(r for r in rows["result"] if r["element"] == "task_effective_number")


def test_fake_sends_reference_links_unless_excluded(fake: Any) -> None:
    linked = _task_row(fake)
    assert linked["internal_type"] == {
        "link": f"{verify.FAKE_INSTANCE}/api/now/table/sys_glide_object?name=string",
        "value": "string",
    }
    plain = _task_row(fake, sysparm_exclude_reference_link="true")
    assert plain["internal_type"] == "string"
    assert _task_row(fake, sysparm_fields="element,column_label") == {
        "element": "task_effective_number",
        "column_label": "Effective number",
    }


def test_fake_walks_the_hierarchy(fake: Any) -> None:
    url = f"{verify.FAKE_INSTANCE}/api/now/table/sys_db_object"
    first = fake("GET", url, 30, params={"sysparm_query": "name=change_request"})
    parent_id = first.json()["result"][0]["super_class"]["value"]
    parent = fake("GET", f"{url}/{parent_id}", 30, params={}).json()["result"]
    assert parent["name"] == "task" and parent["super_class"] == ""


def test_fake_refuses_what_it_does_not_model(fake: Any) -> None:
    url = f"{verify.FAKE_INSTANCE}/api/now/table/sys_dictionary"
    with pytest.raises(verify.FakeRequestError, match="extend FakeTableAPI"):
        fake("GET", url, 30, params={"sysparm_query": "name=task^mandatory=true"})
    with pytest.raises(verify.FakeRequestError):
        fake("GET", url, 30, params={"sysparm_query": "name=task", "sysparm_view": "x"})
    assert len(fake.errors) == 2
