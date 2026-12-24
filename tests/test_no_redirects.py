"""No request that carries a credential follows a redirect to another host."""

import pytest
import requests

from servicenow_mcp import cli
from servicenow_mcp.auth.auth_manager import AuthError, AuthManager
from servicenow_mcp.doctor import run_doctor
from servicenow_mcp.utils.config import (
    ApiKeyConfig,
    AuthConfig,
    AuthType,
    BasicAuthConfig,
    OAuthConfig,
)
from servicenow_mcp.utils.http import ServiceNowAPIError, api_request
from tests.conftest import make_server_config

HERE = "https://inst.example"
API_KEY = AuthConfig(type=AuthType.API_KEY, api_key=ApiKeyConfig(api_key="dummy-key"))
BASIC = AuthConfig(
    type=AuthType.BASIC, basic=BasicAuthConfig(username="u", password="dummy")
)
OAUTH = AuthConfig(
    type=AuthType.OAUTH, oauth=OAuthConfig(client_id="c", client_secret="dummy-secret")
)


@pytest.fixture
def redirecting(monkeypatch):
    """Every request is answered with a redirect; returns the URLs that were asked."""
    asked: list[str] = []
    state = {"status": 302, "to": "http://other.test/x"}

    def send(self, request, **kwargs):
        asked.append(request.url)
        response = requests.Response()
        # A followed redirect ends here, so a regression fails instead of looping.
        response.status_code = 200 if len(asked) > 1 else state["status"]
        response.headers["Location"] = state["to"]
        response._content = b"{}"
        response.url, response.request = request.url, request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return asked, state


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("auth", [API_KEY, BASIC], ids=["api_key", "basic"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_redirect_is_an_error_not_a_second_request(
    redirecting, status, auth, method
) -> None:
    asked, state = redirecting
    state["status"] = status
    with pytest.raises(ServiceNowAPIError, match="redirect") as caught:
        api_request(
            method,
            f"{HERE}/api/now/table/incident",
            auth_manager=AuthManager(auth, HERE),
            json_data={"a": "b"} if method == "POST" else None,
        )
    assert len(asked) == 1 and asked[0].startswith(HERE)
    assert caught.value.status == status
    assert "SERVICENOW_INSTANCE_URL" in str(caught.value)
    assert "other.test" not in str(caught.value)


@pytest.mark.parametrize("status", [302, 307, 308])
def test_a_token_request_is_not_redirected(redirecting, status) -> None:
    asked, state = redirecting
    state["status"] = status
    with pytest.raises(AuthError, match="redirect") as caught:
        AuthManager(OAUTH, HERE).get_headers()
    assert asked == [f"{HERE}/oauth_token.do"]
    assert "set SERVICENOW_INSTANCE_URL" in str(caught.value)
    assert "dummy-secret" not in str(caught.value)


def test_a_redirected_token_url_is_the_setting_named(redirecting) -> None:
    oauth = OAuthConfig(
        client_id="c", client_secret="dummy-secret", token_url="http://t.example/tok"
    )
    with pytest.raises(AuthError, match="set SERVICENOW_TOKEN_URL"):
        AuthManager(AuthConfig(type=AuthType.OAUTH, oauth=oauth), HERE).get_headers()


def test_a_redirected_default_token_url_names_the_instance_url(
    redirecting, monkeypatch, capsys
) -> None:
    """Through the CLI, which fills in the token URL when none is set."""
    monkeypatch.setattr("servicenow_mcp.cli.load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("SERVICENOW_TOKEN_URL", raising=False)
    argv = ["x", "--check", "--instance-url", "http://inst.example"]
    argv += ["--auth-type", "oauth", "--client-id", "c", "--client-secret", "dummy"]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    out = capsys.readouterr().out
    assert stopped.value.code == 1
    assert "set SERVICENOW_INSTANCE_URL" in out and "SERVICENOW_TOKEN_URL" not in out


@pytest.mark.parametrize("auth", [API_KEY, OAUTH], ids=["api_key", "oauth"])
def test_check_reports_a_redirect_as_not_reached(redirecting, capsys, auth) -> None:
    """No credential was judged, so --check must not call it an auth failure."""
    assert run_doctor(make_server_config(instance_url=HERE, auth=auth)) == 1
    out = capsys.readouterr().out
    assert "FAIL reach" in out and "FAIL auth" not in out


def test_a_refresh_is_not_redirected(redirecting) -> None:
    asked, state = redirecting
    state["status"] = 307
    manager = AuthManager(OAUTH, HERE)
    manager._refresh_token = "dummy-refresh"
    with pytest.raises(Exception):
        manager.refresh_token()
    assert all(url.startswith(HERE) for url in asked)
