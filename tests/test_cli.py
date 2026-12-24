"""Tests for the CLI entry point: arg parsing, auth wiring, fail-closed startup."""

import argparse
from pathlib import Path
from unittest.mock import patch

import pytest

from servicenow_mcp import cli
from tests.inventory import READ_TOOLS

# Env vars that parse_args() reads — cleared per-test so the host machine's
# environment (or a local .env) can't leak into assertions.
_CLI_ENV_VARS = [
    "SERVICENOW_INSTANCE_URL",
    "SERVICENOW_AUTH_TYPE",
    "SERVICENOW_USERNAME",
    "SERVICENOW_PASSWORD",
    "SERVICENOW_CLIENT_ID",
    "SERVICENOW_CLIENT_SECRET",
    "SERVICENOW_TOKEN_URL",
    "SERVICENOW_API_KEY",
    "SERVICENOW_API_KEY_HEADER",
    "SERVICENOW_TIMEOUT",
    "SERVICENOW_DEBUG",
    "MCP_TRANSPORT",
    "MCP_HOST",
    "PORT",
    "MCP_OAUTH_CLIENT_ID",
    "MCP_OAUTH_CLIENT_SECRET",
    "MCP_BASE_URL",
    "MCP_STATIC_TOKENS",
    "SERVICENOW_READ_ONLY",
    "SERVICENOW_ALLOW_JS_QUERIES",
    "SERVICENOW_AUDIT_LOG",
    "SERVICENOW_SKILLS",
]


@pytest.fixture(autouse=True)
def _fastmcp_home(monkeypatch, tmp_path):
    # The OAuth provider stores client state under FastMCP's home folder.
    import fastmcp

    monkeypatch.setattr(fastmcp.settings, "home", tmp_path / "fastmcp-home")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in _CLI_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    # main() calls load_dotenv(); keep a local .env from polluting tests
    monkeypatch.setattr(cli, "load_dotenv", lambda: None, raising=False)


def _args(**overrides) -> argparse.Namespace:
    defaults = {
        "mcp_static_tokens": None,
        "mcp_oauth_client_id": None,
        "mcp_oauth_client_secret": None,
        "mcp_base_url": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


class TestParseArgs:
    def test_host_defaults_to_loopback(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow"])
        args = cli.parse_args()
        assert args.host == "127.0.0.1"

    def test_host_env_override(self, monkeypatch):
        monkeypatch.setenv("MCP_HOST", "0.0.0.0")
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow"])
        args = cli.parse_args()
        assert args.host == "0.0.0.0"

    def test_transport_defaults_to_stdio(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow"])
        args = cli.parse_args()
        assert args.transport == "stdio"


class TestParseStaticTokens:
    def test_none_when_unset(self):
        assert cli._parse_static_tokens(_args()) is None

    def test_none_when_empty(self):
        assert cli._parse_static_tokens(_args(mcp_static_tokens="")) is None

    def test_none_when_only_separators(self):
        assert cli._parse_static_tokens(_args(mcp_static_tokens=" , ,")) is None

    def test_single_token(self):
        tokens = cli._parse_static_tokens(_args(mcp_static_tokens="secret-a"))
        assert tokens == {
            "secret-a": {
                "client_id": "static-client-1",
                "scopes": [],
                "sn_auth": "service-account",
            }
        }

    def test_multiple_tokens_strip_whitespace(self):
        tokens = cli._parse_static_tokens(
            _args(mcp_static_tokens=" secret-a , secret-b ")
        )
        assert set(tokens) == {"secret-a", "secret-b"}
        assert tokens["secret-b"]["client_id"] == "static-client-2"

    def test_named_tokens_keep_their_name_when_reordered(self):
        first = cli._parse_static_tokens(_args(mcp_static_tokens="ci:tok-a,dev:tok-b"))
        second = cli._parse_static_tokens(_args(mcp_static_tokens="dev:tok-b,ci:tok-a"))
        assert first == second
        assert first["tok-a"]["client_id"] == "ci"
        assert first["tok-b"]["client_id"] == "dev"

    def test_named_and_unnamed_tokens_mix(self):
        tokens = cli._parse_static_tokens(_args(mcp_static_tokens="ci:tok-a,tok-b"))
        assert tokens["tok-a"]["client_id"] == "ci"
        assert tokens["tok-b"]["client_id"] == "static-client-2"

    @pytest.mark.parametrize("entry", ["bad name:tok", ":tok", "-ci:tok"])
    def test_entry_without_a_valid_name_is_one_whole_token(self, entry):
        tokens = cli._parse_static_tokens(_args(mcp_static_tokens=entry))
        assert tokens == {
            entry: {
                "client_id": "static-client-1",
                "scopes": [],
                "sn_auth": "service-account",
            }
        }

    def test_a_name_without_a_token_is_refused(self):
        with pytest.raises(ValueError, match="entry 1 has a name but no token"):
            cli._parse_static_tokens(_args(mcp_static_tokens="ci:"))

    def test_a_token_with_a_stray_colon_is_never_echoed(self, caplog):
        token = "a" * 64
        with caplog.at_level("WARNING"):
            tokens = cli._parse_static_tokens(_args(mcp_static_tokens=token + ":"))
        # 64 characters can't be a name, so the whole entry is the token.
        assert list(tokens) == [token + ":"]
        assert "entry 1 contains ':'" in caplog.text
        assert token not in caplog.text

    @pytest.mark.parametrize("name", ["TeamCityAgent2026", "deadbeef", "ci-prod-01"])
    def test_realistic_names_stay_names(self, name):
        tokens = cli._parse_static_tokens(_args(mcp_static_tokens=f"{name}:{'b' * 40}"))
        assert tokens["b" * 40]["client_id"] == name

    def test_spaces_around_the_colon_are_ignored(self):
        tokens = cli._parse_static_tokens(_args(mcp_static_tokens=" ci : tok-a "))
        assert tokens == {
            "tok-a": {"client_id": "ci", "scopes": [], "sn_auth": "service-account"}
        }

    def test_duplicate_name_is_refused(self):
        with pytest.raises(ValueError, match="entry 2 repeats a name"):
            cli._parse_static_tokens(_args(mcp_static_tokens="ci:tok-a,ci:tok-b"))

    def test_duplicate_token_is_refused_without_echoing_it(self):
        with pytest.raises(ValueError) as exc_info:
            cli._parse_static_tokens(_args(mcp_static_tokens="ci:tok-a,dev:tok-a"))
        assert "tok-a" not in str(exc_info.value)

    def test_short_token_warns_with_position_and_length_only(self, caplog):
        with caplog.at_level("WARNING"):
            cli._parse_static_tokens(_args(mcp_static_tokens="ci:short-token"))
        assert "entry 1 is 11 characters; use at least 32" in caplog.text
        assert "static token ci" not in caplog.text
        assert "short-token" not in caplog.text

    def test_long_token_does_not_warn(self, caplog):
        with caplog.at_level("WARNING"):
            cli._parse_static_tokens(_args(mcp_static_tokens="ci:" + "a" * 32))
        assert "characters; use at least" not in caplog.text


class TestHasMcpOauth:
    def test_false_when_nothing_set(self):
        assert cli._has_mcp_oauth(_args()) is False

    @pytest.mark.parametrize(
        "missing",
        ["mcp_oauth_client_id", "mcp_oauth_client_secret", "mcp_base_url"],
    )
    def test_false_when_any_piece_missing(self, missing):
        kwargs = {
            "mcp_oauth_client_id": "id",
            "mcp_oauth_client_secret": "secret",
            "mcp_base_url": "https://example.com",
        }
        kwargs[missing] = None
        assert cli._has_mcp_oauth(_args(**kwargs)) is False

    def test_true_when_all_present(self):
        assert (
            cli._has_mcp_oauth(
                _args(
                    mcp_oauth_client_id="id",
                    mcp_oauth_client_secret="secret",
                    mcp_base_url="https://example.com",
                )
            )
            is True
        )


_BASIC_ARGV = [
    "mcp-server-servicenow",
    "--instance-url",
    "https://test.service-now.com",
    "--auth-type",
    "basic",
    "--username",
    "admin",
    "--password",
    "secret",
]


class TestFailClosed:
    """A non-stdio listener must never start without MCP endpoint auth."""

    def test_http_without_mcp_auth_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(
            "sys.argv", [*_BASIC_ARGV, "--transport", "streamable-http"]
        )
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 1
        mock_run.assert_not_called()
        assert "refusing to start" in capsys.readouterr().err

    def test_stdio_without_mcp_auth_is_allowed(self, monkeypatch):
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            cli.main()
        mock_run.assert_called_once_with(transport="stdio")

    def test_http_with_static_tokens_starts_listener(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                *_BASIC_ARGV,
                "--transport",
                "streamable-http",
                "--mcp-static-tokens",
                "tok-1,tok-2",
            ],
        )
        from servicenow_mcp.server import mcp

        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            cli.main()
        mock_run.assert_called_once_with(
            transport="streamable-http", host="127.0.0.1", port=8080
        )
        # Static tokens compose into MultiAuth on the server
        assert mcp.auth is not None
        assert type(mcp.auth).__name__ == "MultiAuth"

    def test_http_writes_warn_about_the_shared_identity(self, monkeypatch, caplog):
        monkeypatch.setattr(
            "sys.argv",
            [
                *_BASIC_ARGV,
                "--transport",
                "streamable-http",
                "--mcp-static-tokens",
                "tok-1",
            ],
        )
        with patch("servicenow_mcp.server.mcp.run"), caplog.at_level("WARNING"):
            cli.main()
        assert "write tools are enabled over HTTP" in caplog.text
        assert (
            "all 1 static token(s) write as the one configured service account"
            in caplog.text
        )

    def test_http_read_only_does_not_warn_about_writes(self, monkeypatch, caplog):
        monkeypatch.setattr(
            "sys.argv",
            [
                *_BASIC_ARGV,
                "--transport",
                "streamable-http",
                "--mcp-static-tokens",
                "tok-1",
                "--read-only",
            ],
        )
        with patch("servicenow_mcp.server.mcp.run"), caplog.at_level("WARNING"):
            cli.main()
        assert "write tools are enabled" not in caplog.text

    def test_startup_turns_off_fastmcp_update_check(self, monkeypatch):
        import fastmcp

        monkeypatch.setattr(fastmcp.settings, "check_for_updates", "stable")
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        with patch("servicenow_mcp.server.mcp.run"):
            cli.main()
        assert fastmcp.settings.check_for_updates == "off"

    def test_stdio_does_not_warn_about_writes(self, monkeypatch, caplog):
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        with patch("servicenow_mcp.server.mcp.run"), caplog.at_level("WARNING"):
            cli.main()
        assert "write tools are enabled" not in caplog.text

    def test_http_with_oauth_proxy_starts_listener(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                "mcp-server-servicenow",
                "--instance-url",
                "https://test.service-now.com",
                "--transport",
                "streamable-http",
                "--host",
                "0.0.0.0",
                "--port",
                "9090",
                "--mcp-oauth-client-id",
                "cid",
                "--mcp-oauth-client-secret",
                "csecret",
                "--mcp-base-url",
                "https://mcp.example.com",
            ],
        )
        from servicenow_mcp.server import mcp

        with (
            patch(
                "servicenow_mcp.auth.sn_oauth_provider.ServiceNowProvider"
            ) as mock_provider,
            patch("servicenow_mcp.server.mcp.run") as mock_run,
        ):
            cli.main()
        mock_provider.assert_called_once_with(
            instance_url="https://test.service-now.com",
            client_id="cid",
            client_secret="csecret",
            base_url="https://mcp.example.com",
        )
        mock_run.assert_called_once_with(
            transport="streamable-http", host="0.0.0.0", port=9090
        )
        assert mcp.auth is mock_provider.return_value

    def test_missing_instance_url_exits(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow"])
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 1
        mock_run.assert_not_called()


class TestSafetyFlags:
    def test_flags_parse_into_config(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                *_BASIC_ARGV,
                "--read-only",
                "--allow-js-queries",
                "--audit-log",
                "off",
            ],
        )
        config = cli.create_config(cli.parse_args())
        assert config.read_only is True
        assert config.allow_js_queries is True
        assert config.audit_log == "off"

    def test_defaults(self, monkeypatch):
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        config = cli.create_config(cli.parse_args())
        assert config.read_only is False
        assert config.allow_js_queries is False
        assert config.audit_log == "stderr"

    def test_env_vars(self, monkeypatch):
        monkeypatch.setenv("SERVICENOW_READ_ONLY", "true")
        monkeypatch.setenv("SERVICENOW_AUDIT_LOG", "/tmp/audit.jsonl")
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        config = cli.create_config(cli.parse_args())
        assert config.read_only is True
        assert config.audit_log == "/tmp/audit.jsonl"

    @pytest.mark.parametrize("flag", ["--table-allowlist", "--table-denylist"])
    def test_removed_table_list_flags_fail(self, monkeypatch, flag):
        """0.8.0 removed the table lists; argparse refuses the old flags."""
        monkeypatch.setattr("sys.argv", [*_BASIC_ARGV, flag, "sys_user*"])
        with pytest.raises(SystemExit) as exc_info:
            cli.parse_args()
        assert exc_info.value.code == 2

    def test_unexpanded_plugin_placeholders_are_ignored(self, monkeypatch):
        """Claude Code passes unset plugin env vars through as literal ${VAR}."""
        monkeypatch.setenv("SERVICENOW_TIMEOUT", "${SERVICENOW_TIMEOUT}")
        monkeypatch.setenv("SERVICENOW_READ_ONLY", "${SERVICENOW_READ_ONLY}")
        monkeypatch.setenv("SERVICENOW_AUDIT_LOG", "${SERVICENOW_AUDIT_LOG}")
        monkeypatch.setenv("SERVICENOW_TOKEN_URL", "")
        monkeypatch.setenv("SERVICENOW_API_KEY_HEADER", "${SERVICENOW_API_KEY_HEADER}")
        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        args = cli.parse_args()
        assert args.timeout == 30
        assert args.read_only is False
        assert args.audit_log == "stderr"
        assert args.token_url is None
        assert args.api_key_header == "x-sn-apikey"

    def test_read_only_hides_write_tools(self, monkeypatch):
        import asyncio

        from fastmcp import Client

        from servicenow_mcp.server import mcp

        monkeypatch.setattr("sys.argv", [*_BASIC_ARGV, "--read-only"])
        with patch("servicenow_mcp.server.mcp.run"):
            cli.main()

        async def count():
            async with Client(mcp) as client:
                return len(await client.list_tools())

        assert asyncio.run(count()) == len(READ_TOOLS)

    def test_server_instructions_on_wire(self, monkeypatch):
        """The model-facing instructions name the skill resources (SEP-2640 pattern)."""
        import asyncio

        from fastmcp import Client

        from servicenow_mcp.server import SERVER_INSTRUCTIONS, mcp

        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        with patch("servicenow_mcp.server.mcp.run"):
            cli.main()

        async def instructions():
            async with Client(mcp) as client:
                return client.instructions

        wire = asyncio.run(instructions())
        assert wire == SERVER_INSTRUCTIONS
        assert "skill://analyzing-access/SKILL.md" in wire
        assert "servicenow://help/query-syntax" in wire

    def test_audit_log_configured(self, monkeypatch):
        from servicenow_mcp.middleware import audit

        monkeypatch.setattr("sys.argv", list(_BASIC_ARGV))
        with patch("servicenow_mcp.server.mcp.run"):
            cli.main()
        assert audit.is_enabled() is True
        monkeypatch.setattr("sys.argv", [*_BASIC_ARGV, "--audit-log", "off"])
        with patch("servicenow_mcp.server.mcp.run"):
            cli.main()
        assert audit.is_enabled() is False


class TestInstanceUrl:
    @pytest.mark.parametrize(
        "raw",
        [
            "https://dev1.service-now.com",
            "https://dev1.service-now.com/",
            "  https://dev1.service-now.com  ",
            "dev1.service-now.com",
            "dev1",
            "https://dev1.service-now.com/now/nav/ui/home?x=1#frag",
            "HTTPS://Dev1.Service-Now.com/",
        ],
    )
    def test_pasted_forms_normalise(self, raw):
        assert cli.normalize_instance_url(raw) == "https://dev1.service-now.com"

    def test_explicit_scheme_and_port_are_kept(self):
        assert cli.normalize_instance_url("http://localhost:8080/x") == (
            "http://localhost:8080"
        )

    def test_no_host_is_an_error(self):
        with pytest.raises(ValueError, match="Invalid ServiceNow instance URL"):
            cli.normalize_instance_url("https://")

    def test_config_and_token_url_use_the_normalised_url(self, monkeypatch, caplog):
        monkeypatch.setattr(
            "sys.argv",
            [*_OAUTH_ARGV[:2], "dev1/now/nav/ui/home", *_OAUTH_ARGV[3:]],
        )
        with caplog.at_level("INFO"):
            config = cli.create_config(cli.parse_args())
        assert config.instance_url == "https://dev1.service-now.com"
        assert config.auth.oauth.token_url == (
            "https://dev1.service-now.com/oauth_token.do"
        )
        assert "normalised to https://dev1.service-now.com" in caplog.text


_OAUTH_ARGV = [
    "mcp-server-servicenow",
    "--instance-url",
    "https://test.service-now.com",
    "--auth-type",
    "oauth",
    "--client-id",
    "cid",
    "--client-secret",
    "csecret",
]


class TestCredentialHeaderValues:
    """A key that cannot be an HTTP header is refused at start, never repeated."""

    _ARGV = ["x", "--instance-url", "dev1", "--auth-type", "api_key", "--api-key"]

    @pytest.mark.parametrize(
        "bad",
        ["key-canary\r", "key-canary\n", " key-canary", "key-canary ", "key\x7fcanary"],
    )
    def test_api_key_with_a_line_ending_or_control_character(self, monkeypatch, bad):
        monkeypatch.setattr("sys.argv", [*self._ARGV, bad])
        with pytest.raises(ValueError) as refused:
            cli.create_config(cli.parse_args())
        assert str(refused.value).startswith("SERVICENOW_API_KEY (--api-key) holds ")
        assert "canary" not in str(refused.value)

    def test_api_key_from_the_environment_is_trimmed(self, monkeypatch):
        """An environment value loses its surrounding white space when it is read."""
        monkeypatch.setenv("SERVICENOW_API_KEY", "key-from-env\r\n")
        monkeypatch.setattr("sys.argv", self._ARGV[:-1])
        config = cli.create_config(cli.parse_args())
        assert config.auth.api_key.api_key == "key-from-env"

    def test_header_name(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv", [*self._ARGV, "k", "--api-key-header", "x-key: canary"]
        )
        with pytest.raises(ValueError) as refused:
            cli.create_config(cli.parse_args())
        assert str(refused.value) == (
            "SERVICENOW_API_KEY_HEADER (--api-key-header) is not a valid HTTP "
            "header name"
        )

    def test_a_good_key_and_header_pass(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv", [*self._ARGV, "now_Ab12-_.~", "--api-key-header", "X-Key_1"]
        )
        config = cli.create_config(cli.parse_args())
        assert config.auth.api_key.header_name == "X-Key_1"

    def test_main_reports_it_as_a_configuration_error(self, monkeypatch, caplog):
        monkeypatch.setattr("sys.argv", [*self._ARGV, "key-canary\r"])
        with caplog.at_level("ERROR"), pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == 1
        assert "Configuration error: SERVICENOW_API_KEY (--api-key)" in caplog.text
        assert "canary" not in caplog.text


class TestLibraryLogging:
    """urllib3 and httpx2 log request lines with their query strings on their own."""

    @pytest.fixture(autouse=True)
    def _restore(self):
        import logging

        loggers = [logging.getLogger(name) for name in cli.LIBRARY_LOG_LEVELS]
        levels = [logger.level for logger in loggers]
        yield
        for logger, level in zip(loggers, levels):
            logger.setLevel(level)

    def test_quiet_by_default_and_back_under_debug(self):
        import logging

        cli.configure_library_logging(debug=False)
        # urllib3's "Failed to parse headers (url=...)" is a WARNING; httpx2's
        # "HTTP Request: GET <url>" is INFO.
        assert not logging.getLogger("urllib3.connection").isEnabledFor(logging.WARNING)
        assert not logging.getLogger("urllib3.connectionpool").isEnabledFor(
            logging.WARNING
        )
        assert not logging.getLogger("httpx2").isEnabledFor(logging.INFO)
        cli.configure_library_logging(debug=True)
        assert logging.getLogger("urllib3").level == logging.NOTSET
        assert logging.getLogger("httpx2").level == logging.NOTSET

    @pytest.mark.parametrize(("flag", "debug"), [([], False), (["--debug"], True)])
    def test_main_applies_it_before_anything_runs(self, monkeypatch, flag, debug):
        monkeypatch.setattr("sys.argv", ["x", *flag, "--check"])
        monkeypatch.setattr(cli, "run_check", lambda args: 0)
        with (
            patch.object(cli, "configure_library_logging") as configured,
            pytest.raises(SystemExit),
        ):
            cli.main()
        configured.assert_called_once_with(debug)

    def test_debug_help_says_what_it_prints(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["x", "--help"])
        with pytest.raises(SystemExit):
            cli.parse_args()
        text = " ".join(capsys.readouterr().out.split())
        assert "full query string (filter values included)" in text
        assert "do not use it with data you would not put in a log" in text


class TestOAuthGrantSelection:
    def test_no_user_credentials_selects_client_credentials(self, monkeypatch):
        monkeypatch.setattr("sys.argv", list(_OAUTH_ARGV))
        config = cli.create_config(cli.parse_args())
        assert config.auth.oauth.grant_type == "client_credentials"
        assert config.auth.oauth.token_url == (
            "https://test.service-now.com/oauth_token.do"
        )

    def test_user_credentials_select_the_password_grant(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv", [*_OAUTH_ARGV, "--username", "svc", "--password", "pw"]
        )
        config = cli.create_config(cli.parse_args())
        assert config.auth.oauth.grant_type == "password"

    @pytest.mark.parametrize("half", [["--username", "svc"], ["--password", "pw"]])
    def test_half_set_user_credentials_are_an_error(self, monkeypatch, half):
        monkeypatch.setattr("sys.argv", [*_OAUTH_ARGV, *half])
        with pytest.raises(
            ValueError, match="SERVICENOW_USERNAME and SERVICENOW_PASSWORD"
        ):
            cli.create_config(cli.parse_args())

    def test_client_secret_still_required(self, monkeypatch):
        monkeypatch.setattr("sys.argv", _OAUTH_ARGV[:-2])
        with pytest.raises(ValueError, match="client-id and client-secret"):
            cli.create_config(cli.parse_args())

    def test_startup_log_names_the_grant(self, monkeypatch, caplog):
        monkeypatch.setattr("sys.argv", list(_OAUTH_ARGV))
        with patch("servicenow_mcp.server.mcp.run"), caplog.at_level("INFO"):
            cli.main()
        assert "OAuth client_credentials grant" in caplog.text


class TestStaticTokensNeedServiceAccount:
    _HTTP_STATIC = [
        "mcp-server-servicenow",
        "--instance-url",
        "https://test.service-now.com",
        "--transport",
        "streamable-http",
        "--mcp-static-tokens",
        "tok-1",
    ]

    def test_without_creds_exits_with_clear_message(self, monkeypatch, caplog):
        monkeypatch.setattr("sys.argv", list(self._HTTP_STATIC))
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        assert exc_info.value.code == 1
        mock_run.assert_not_called()
        assert "MCP_STATIC_TOKENS requires ServiceNow service-account" in caplog.text

    def test_api_key_counts_as_service_account(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [*self._HTTP_STATIC, "--auth-type", "api_key", "--api-key", "k-1"],
        )
        from servicenow_mcp import server

        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            cli.main()
        mock_run.assert_called_once()
        assert server.get_auth_manager().config.type.value == "api_key"

    def test_oauth_proxy_plus_static_builds_auth_manager(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                *self._HTTP_STATIC,
                "--mcp-oauth-client-id",
                "cid",
                "--mcp-oauth-client-secret",
                "csecret",
                "--mcp-base-url",
                "https://mcp.example.com",
                "--username",
                "svc",
                "--password",
                "pw",
            ],
        )
        from servicenow_mcp import server

        with (
            patch("servicenow_mcp.auth.sn_oauth_provider.ServiceNowProvider"),
            patch("servicenow_mcp.server.mcp.run") as mock_run,
        ):
            cli.main()
        mock_run.assert_called_once()
        assert server.get_auth_manager().config.basic.username == "svc"
        assert type(server.mcp.auth).__name__ == "MultiAuth"

    def test_oauth_proxy_plus_static_without_creds_exits(self, monkeypatch):
        monkeypatch.setattr(
            "sys.argv",
            [
                *self._HTTP_STATIC,
                "--mcp-oauth-client-id",
                "cid",
                "--mcp-oauth-client-secret",
                "csecret",
                "--mcp-base-url",
                "https://mcp.example.com",
            ],
        )
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit):
                cli.main()
        mock_run.assert_not_called()


class TestDotenv:
    """Only the server and --check load a .env; the offline modes never read it."""

    @pytest.fixture
    def loads(self, monkeypatch):
        calls: list[str] = []

        def fake_load_dotenv() -> bool:
            calls.append("loaded")
            monkeypatch.setenv(
                "SERVICENOW_INSTANCE_URL", "https://dotenv.service-now.com"
            )
            return True

        monkeypatch.setattr(cli, "load_dotenv", fake_load_dotenv)
        return calls

    @pytest.mark.parametrize(
        "argv",
        [
            ["--help"],
            ["--version"],
            ["--validate-skills", str(Path(cli.__file__).parent / "skills")],
            ["--eval-summary", "/nonexistent/eval-run"],
            ["--eval-baseline", "/nonexistent/plugin", "/nonexistent/out"],
        ],
    )
    def test_offline_modes_skip_it(self, monkeypatch, loads, argv):
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow", *argv])
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit):
                cli.main()
        assert loads == []
        mock_run.assert_not_called()

    def test_check_reads_it(self, monkeypatch, loads):
        seen: list[str | None] = []
        monkeypatch.setattr(
            cli, "run_check", lambda args: seen.append(args.instance_url) or 0
        )
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow", "--check"])
        with pytest.raises(SystemExit) as exc_info:
            cli.main()
        assert exc_info.value.code == 0
        assert loads == ["loaded"]
        assert seen == ["https://dotenv.service-now.com"]

    def test_server_reads_it(self, monkeypatch, loads, caplog):
        monkeypatch.setattr("sys.argv", ["mcp-server-servicenow"])
        with patch("servicenow_mcp.server.mcp.run") as mock_run:
            with pytest.raises(SystemExit) as exc_info:
                cli.main()
        # The .env gave the instance URL; the credentials are still missing.
        assert exc_info.value.code == 1
        assert loads == ["loaded"]
        mock_run.assert_not_called()
        assert "instance URL" not in caplog.text
        assert "Username and password required" in caplog.text


class TestBaseUrlGuardAllowlists:
    """--mcp-base-url's host passes FastMCP's loopback Host/Origin guard (4.2.9+)."""

    @pytest.fixture(autouse=True)
    def _no_configured_lists(self, monkeypatch):
        import fastmcp

        monkeypatch.setattr(fastmcp.settings, "http_allowed_hosts", None)
        monkeypatch.setattr(fastmcp.settings, "http_allowed_origins", None)
        monkeypatch.setattr(fastmcp.settings, "http_host_origin_protection", None)

    def test_loopback_bind_allows_the_base_url_host_and_origin(self):
        got = cli._base_url_guard_allowlists("127.0.0.1", "https://mcp.example.com")
        assert got == {
            "allowed_hosts": ["127.0.0.1", "mcp.example.com"],
            "allowed_origins": ["https://mcp.example.com"],
        }

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5", "mcp.local"])
    def test_other_binds_get_nothing(self, host):
        # FastMCP runs no Host check on these binds, so there is nothing to add.
        assert cli._base_url_guard_allowlists(host, "https://mcp.example.com") == {}

    @pytest.mark.parametrize(
        "base", [None, "", "mcp.example.com", "ftp://mcp.example.com"]
    )
    def test_no_usable_base_url_gets_nothing(self, base):
        assert cli._base_url_guard_allowlists("127.0.0.1", base) == {}

    @pytest.mark.parametrize(
        "host", ["localhost", "LOCALHOST", "::1", "[::1]", "127.0.0.2"]
    )
    def test_every_loopback_spelling_counts(self, host):
        assert cli._base_url_guard_allowlists(host, "https://mcp.example.com")

    def test_port_and_userinfo(self):
        got = cli._base_url_guard_allowlists(
            "127.0.0.1", "https://user@mcp.example.com:8443/base"
        )
        assert got["allowed_hosts"][-1] == "mcp.example.com"
        assert got["allowed_origins"] == ["https://mcp.example.com:8443"]

    def test_idn_host_is_sent_as_punycode(self):
        got = cli._base_url_guard_allowlists("127.0.0.1", "https://bücher.example")
        assert got["allowed_hosts"][-1] == "xn--bcher-kva.example"
        assert got["allowed_origins"] == ["https://xn--bcher-kva.example"]

    def test_idn_host_uses_the_mapping_clients_use(self):
        # Python's "idna" codec would allow strasse.example, another domain.
        got = cli._base_url_guard_allowlists("127.0.0.1", "https://straße.example")
        assert got["allowed_hosts"][-1] == "xn--strae-oqa.example"
        assert got["allowed_origins"] == ["https://xn--strae-oqa.example"]

    @pytest.mark.parametrize(
        "base",
        [
            "https://mcp.example.com:abc",
            "https://mcp.example.com:99999",
            "https://[::1",
            "https://mcp.example.com]",
        ],
    )
    def test_malformed_port_gets_nothing(self, base):
        assert cli._base_url_guard_allowlists("127.0.0.1", base) == {}

    def test_wildcard_host_is_not_widened(self):
        assert (
            cli._base_url_guard_allowlists("127.0.0.1", "https://*.example.com") == {}
        )

    def test_guard_turned_off_gets_nothing(self, monkeypatch):
        import fastmcp

        monkeypatch.setattr(fastmcp.settings, "http_host_origin_protection", False)
        assert (
            cli._base_url_guard_allowlists("127.0.0.1", "https://mcp.example.com") == {}
        )

    def test_configured_lists_are_kept(self, monkeypatch):
        import fastmcp

        monkeypatch.setattr(fastmcp.settings, "http_allowed_hosts", ["other.example"])
        monkeypatch.setattr(
            fastmcp.settings, "http_allowed_origins", ["https://other.example"]
        )
        got = cli._base_url_guard_allowlists("127.0.0.1", "https://mcp.example.com")
        assert got["allowed_hosts"] == ["other.example", "127.0.0.1", "mcp.example.com"]
        assert got["allowed_origins"] == [
            "https://other.example",
            "https://mcp.example.com",
        ]


class TestBaseUrlGuardServed:
    """The app cli.main() would serve, driven with raw ASGI requests (nothing listens)."""

    @pytest.fixture(autouse=True)
    def _no_configured_lists(self, monkeypatch):
        import fastmcp

        monkeypatch.setattr(fastmcp.settings, "http_allowed_hosts", None)
        monkeypatch.setattr(fastmcp.settings, "http_allowed_origins", None)
        monkeypatch.setattr(fastmcp.settings, "http_host_origin_protection", None)

    @staticmethod
    async def _call(app, bind, method, path, host, origin=None):
        import asyncio
        import json

        headers = [(b"host", host.encode())]
        body = b""
        if method == "POST":
            headers += [
                (b"content-type", b"application/json"),
                (b"accept", b"application/json, text/event-stream"),
            ]
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
        if origin:
            headers.append((b"origin", origin.encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "server": (bind, 8765),
            "client": ("127.0.0.1", 50000),
            "root_path": "",
        }
        sent = False
        status: dict = {}

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.sleep(3600)

        async def send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]

        try:
            await asyncio.wait_for(app(scope, receive, send), 5)
        except asyncio.TimeoutError:
            pass
        return status.get("code")

    def _served_app(self, monkeypatch, bind, base="https://mcp.example.com"):
        import uvicorn

        captured = {}

        async def fake_serve(server, sockets=None):
            captured["app"] = server.config.app

        monkeypatch.setattr(uvicorn.Server, "serve", fake_serve)
        monkeypatch.setattr(
            "sys.argv",
            [
                *_BASIC_ARGV,
                "--transport",
                "streamable-http",
                "--host",
                bind,
                "--port",
                "8765",
                "--mcp-oauth-client-id",
                "cid",
                "--mcp-oauth-client-secret",
                "csecret",
                "--mcp-base-url",
                base,
            ],
        )
        cli.main()
        return captured["app"]

    async def _codes(self, app, bind):
        wk = "/.well-known/oauth-protected-resource/mcp"
        async with app.router.lifespan_context(app):
            return {
                "base host /mcp": await self._call(
                    app, bind, "POST", "/mcp", "mcp.example.com"
                ),
                "base host + origin /mcp": await self._call(
                    app,
                    bind,
                    "POST",
                    "/mcp",
                    "mcp.example.com",
                    "https://mcp.example.com",
                ),
                "base host well-known": await self._call(
                    app, bind, "GET", wk, "mcp.example.com"
                ),
                "bind host well-known": await self._call(
                    app, bind, "GET", wk, f"{bind}:8765"
                ),
                "foreign host /mcp": await self._call(
                    app, bind, "POST", "/mcp", "evil.example"
                ),
                "foreign origin /mcp": await self._call(
                    app, bind, "POST", "/mcp", "mcp.example.com", "https://evil.example"
                ),
            }

    def test_loopback_bind_accepts_the_base_url_and_still_refuses_others(
        self, monkeypatch, caplog
    ):
        caplog.set_level("INFO", logger="servicenow_mcp.cli")
        import asyncio

        # cli.main() runs its own event loop, so the test itself is synchronous.
        app = self._served_app(monkeypatch, "127.0.0.1")
        codes = asyncio.run(self._codes(app, "127.0.0.1"))
        assert "also accepting mcp.example.com (from --mcp-base-url)" in caplog.text
        assert codes["base host well-known"] == 200
        assert codes["bind host well-known"] == 200
        assert codes["base host /mcp"] not in (403, 421)
        assert codes["base host + origin /mcp"] not in (403, 421)
        # The guard is still on for everything else.
        assert codes["foreign host /mcp"] == 421
        assert codes["foreign origin /mcp"] == 403

    @pytest.mark.parametrize(
        "setting, value",
        [
            ("http_allowed_hosts", ["mcp.example.com"]),
            (
                "http_allowed_origins",
                ["https://mcp.example.com", "https://app.example.com"],
            ),
        ],
    )
    def test_log_names_the_base_host_when_already_configured(
        self, monkeypatch, caplog, setting, value
    ):
        import fastmcp

        caplog.set_level("INFO", logger="servicenow_mcp.cli")
        monkeypatch.setattr(fastmcp.settings, setting, value)
        self._served_app(monkeypatch, "127.0.0.1")
        assert "also accepting mcp.example.com (from --mcp-base-url)" in caplog.text

    def test_log_names_an_idn_host_in_punycode(self, monkeypatch, caplog):
        caplog.set_level("INFO", logger="servicenow_mcp.cli")
        self._served_app(monkeypatch, "127.0.0.1", base="https://bücher.example")
        assert (
            "also accepting xn--bcher-kva.example (from --mcp-base-url)" in caplog.text
        )

    def test_any_interface_bind_is_still_not_host_checked(self, monkeypatch):
        import asyncio

        app = self._served_app(monkeypatch, "0.0.0.0")
        codes = asyncio.run(self._codes(app, "0.0.0.0"))
        assert codes["foreign host /mcp"] != 421
        assert codes["base host well-known"] == 200
