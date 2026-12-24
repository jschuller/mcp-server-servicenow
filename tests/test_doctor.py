"""--check: one line per check, GETs only, no secrets, exit 0 when auth + read work."""

from typing import Any, Callable, Dict
from unittest.mock import Mock, patch

import pytest
import requests

from servicenow_mcp import cli, server
from servicenow_mcp.doctor import Doctor, describe_config, run_doctor
from servicenow_mcp.utils.config import ApiKeyConfig, AuthConfig, AuthType, OAuthConfig
from servicenow_mcp.utils.http import ServiceNowAPIError
from tests.conftest import make_server_config, sn_response

SECRET = "SUPER-SECRET-VALUE"
API_KEY_AUTH = AuthConfig(type=AuthType.API_KEY, api_key=ApiKeyConfig(api_key=SECRET))

ME = {"result": [{"user_name": "svc.apikey", "name": "API key user", "sys_id": "u1"}]}
ROLES = {"result": [{"role.name": "itil"}, {"role.name": "snc_read_only"}]}
HELD = {"result": [{"sys_id": "r1"}]}
ONE_GROUP = {"result": [{"sys_id": "g1"}]}


def _html() -> Mock:
    response = sn_response({})
    response.text = "<html>Instance hibernating</html>"
    response.headers = {"Content-Type": "text/html"}
    return response


def router(**overrides: Any) -> Callable[..., Any]:
    """A make_sn_request stand-in keyed by the last URL segment."""
    answers: Dict[str, Any] = {
        "sys_user": ME,
        "sys_user_has_role": None,  # roles vs has_role, decided by fields
        "sys_user_group": ONE_GROUP,
        "sys_user_group/g1": {"result": {"sys_id": "g1"}},
        "sys_dictionary": {"result": []},
        "stats/sys_user_group": {"result": {"stats": {"count": "3"}}},
    }
    answers.update(overrides)
    seen = []

    def fake(method, url, timeout, params=None, json_data=None):
        seen.append((method, url))
        assert method == "GET"
        if "/stats/" in url:
            key = "stats/sys_user_group"
        elif url.endswith("/sys_user_group/g1"):
            key = "sys_user_group/g1"
        else:
            key = url.rsplit("/", 1)[-1]
        answer = answers[key]
        if key == "sys_user_has_role" and answer is None:
            answer = ROLES if params["sysparm_fields"] == "role.name" else HELD
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, Mock):
            return answer
        return sn_response(answer)

    fake.seen = seen  # type: ignore[attr-defined]
    return fake


def _run(monkeypatch, capsys, fake, **config) -> tuple[int, str]:
    monkeypatch.setattr(server, "make_sn_request", fake)
    code = run_doctor(make_server_config(**config))
    return code, capsys.readouterr().out


def test_healthy_api_key_identity(monkeypatch, capsys) -> None:
    fake = router()
    code, out = _run(monkeypatch, capsys, fake, auth=API_KEY_AUTH)

    assert code == 0
    assert "header x-sn-apikey" in out
    assert "ok   identity   svc.apikey (API key user)" in out
    assert "itil, snc_read_only (direct grants)" in out
    assert "snc_read_only: write tools hidden" in out
    assert "result: OK" in out
    assert SECRET not in out
    assert {method for method, _ in fake.seen} == {"GET"}


def test_hibernating_instance_fails_reach(monkeypatch, capsys) -> None:
    code, out = _run(monkeypatch, capsys, router(sys_user=_html()))
    assert code == 1
    assert "FAIL reach" in out and "wake the instance" in out
    assert "https://developer.servicenow.com/dev.do#!/home?wu=true" in out
    assert "identity" not in out


def test_bad_credentials_fail_auth(monkeypatch, capsys) -> None:
    fake = router(sys_user=ServiceNowAPIError("Authentication failed (401). Check"))
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 1
    assert "ok   reach" in out and "FAIL auth" in out


def test_unreachable_oauth_token_endpoint_fails_reach(monkeypatch, capsys) -> None:
    import requests

    fake = router(sys_user=requests.ConnectionError("Connection refused"))
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 1 and "FAIL reach" in out


def test_a_library_error_is_reported_by_class_not_by_its_text(
    monkeypatch, capsys
) -> None:
    """requests' text can quote a response or the key: --check prints the class."""
    import requests

    quoted = "Invalid header value: 'key-canary\\r' for /api?sysparm_query=canary"
    fake = router(sys_user=requests.exceptions.InvalidHeader(quoted))
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 1 and "FAIL reach      InvalidHeader" in out
    assert "canary" not in out


def test_api_key_policy_limit_is_a_warning(monkeypatch, capsys) -> None:
    fake = router(
        **{
            "stats/sys_user_group": ServiceNowAPIError(
                "Authentication failed (401). x", status=401
            )
        }
    )
    code, out = _run(monkeypatch, capsys, fake, auth=API_KEY_AUTH)
    assert code == 0
    assert "warn aggregate" in out and "access-policy limit" in out


def test_record_read_policy_limit_names_the_resource(monkeypatch, capsys) -> None:
    fake = router(
        **{
            "sys_user_group/g1": ServiceNowAPIError(
                "Authentication failed (401). x", status=401
            )
        }
    )
    code, out = _run(monkeypatch, capsys, fake, auth=API_KEY_AUTH)
    assert code == 0
    assert "warn record" in out
    assert "/now/table/{tableName}/{sys_id}" in out and "access-policy" in out


def test_record_read_ok(monkeypatch, capsys) -> None:
    code, out = _run(monkeypatch, capsys, router())
    assert "ok   record" in out


def test_schema_403_names_the_role(monkeypatch, capsys) -> None:
    fake = router(
        sys_dictionary=ServiceNowAPIError("Access denied (403). x", status=403)
    )
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 0
    assert "personalize_dictionary" in out


def test_digits_in_an_id_are_not_a_status(monkeypatch, capsys) -> None:
    def failed() -> ServiceNowAPIError:
        return ServiceNowAPIError(
            "HTTP 500 from x. X-Transaction-ID: 9f1403bd2c401a", status=500
        )

    fake = router(
        **{
            "sys_dictionary": failed(),
            "stats/sys_user_group": failed(),
            "sys_user_group/g1": failed(),
        }
    )
    _, out = _run(monkeypatch, capsys, fake, auth=API_KEY_AUTH)
    assert "HTTP 500" in out
    assert "(403)" not in out and "(401)" not in out
    assert "personalize_dictionary" not in out


def test_failed_table_read_fails(monkeypatch, capsys) -> None:
    fake = router(
        sys_user_group=ServiceNowAPIError("Access denied (403). x", status=403)
    )
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 1
    assert "FAIL table" in out and "result: FAILED" in out


def test_unreadable_roles_warn_that_hiding_fails_open(monkeypatch, capsys) -> None:
    fake = router(
        sys_user_has_role=ServiceNowAPIError("Access denied (403). x", status=403)
    )
    code, out = _run(monkeypatch, capsys, fake)
    assert code == 0
    assert "warn roles" in out and "--read-only" in out


def test_read_only_flag_is_reported(monkeypatch, capsys) -> None:
    code, out = _run(monkeypatch, capsys, router(), read_only=True)
    assert "write tools hidden (--read-only)" in out
    assert "flags: --read-only" in out


def test_config_line_names_skills_off() -> None:
    assert "flags: --skills off" in describe_config(make_server_config(skills=False))
    assert "flags: none" in describe_config(make_server_config())


def test_config_line_never_carries_secrets() -> None:
    oauth = AuthConfig(
        type=AuthType.OAUTH,
        oauth=OAuthConfig(client_id="cid", client_secret=SECRET),
    )
    line = describe_config(make_server_config(auth=oauth))
    assert "client_credentials grant, client cid" in line
    assert SECRET not in line
    basic = describe_config(make_server_config())
    assert "basic, user admin" in basic and "test123" not in basic


def test_doctor_accepts_an_injected_request() -> None:
    doctor = Doctor(make_server_config(), request=router())
    assert doctor.check_table_read() is True
    assert doctor.sample_sys_id == "g1"


class TestCliFlag:
    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch) -> None:
        from tests.test_cli import _CLI_ENV_VARS

        for var in _CLI_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(cli, "load_dotenv", lambda: None)

    def test_config_error_is_reported_on_stdout(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow", "--check"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "FAIL config" in out and "instance URL is required" in out

    def test_check_never_starts_the_server(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "sys.argv",
            [
                "mcp-server-servicenow",
                "--check",
                "--instance-url",
                "dev1",
                "--username",
                "u",
                "--password",
                "p",
            ],
        )
        with (
            patch("servicenow_mcp.doctor.run_doctor", return_value=0) as doctor,
            patch("servicenow_mcp.server.mcp.run") as run,
        ):
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 0
        run.assert_not_called()
        assert doctor.call_args.args[0].instance_url == "https://dev1.service-now.com"


def test_a_long_detail_is_cut_at_a_word_and_marked() -> None:
    from servicenow_mcp.doctor import LINE_MAX, _first_line

    words = " ".join(f"word{i:03d}" for i in range(400))
    line = _first_line(ServiceNowAPIError(words))
    assert line.endswith(" …") and len(line) <= LINE_MAX + 2
    assert line[:-2].split(" ")[-1] in words.split(" ")
    assert _first_line(ServiceNowAPIError("short")) == "short"
    # No space near the end: a plain cut, never a near-empty line.
    assert _first_line(ServiceNowAPIError("Error: " + "x" * 2000)) == (
        "Error: " + "x" * (LINE_MAX - 7) + " …"
    )


def test_a_refusal_is_shown_whole() -> None:
    """URL, ServiceNow's words and the headers come after a long hint."""
    from servicenow_mcp.doctor import _first_line
    from servicenow_mcp.utils.http import api_request, local_error_detail

    answer = requests.Response()
    answer.status_code = 401
    answer.headers["Content-Type"] = "application/json"
    answer.headers["X-Transaction-ID"] = "t123"
    answer._content = b'{"error": {"message": "User Not Authenticated"}}'
    config = make_server_config()
    # --check runs its probes in local_error_detail(), as here.
    with patch("requests.request", return_value=answer), local_error_detail():
        with pytest.raises(ServiceNowAPIError) as caught:
            api_request(
                "GET",
                f"{config.api_url}/table/sys_user",
                auth_manager=server.AuthManager(config.auth, config.instance_url),
            )
    line = _first_line(caught.value)
    assert "/api/now/table/sys_user" in line
    assert "User Not Authenticated" in line and "t123" in line
    assert not line.endswith("…")
