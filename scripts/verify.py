"""Build and run the server, then end with PASS or FAIL evidence (the project's /verify skill).

    uv run --frozen --extra dev python scripts/verify.py            # offline: free, no instance
    uv run --frozen --extra dev python scripts/verify.py --live     # also a live instance
    uv run --frozen --extra dev python scripts/verify.py --evals    # also the behaviour evals

Offline (always): lint, types, unit-tests, contract, eval-mocks, skills, app-stdio, result-size,
dist-files and private-names.
No instance is contacted: the app starts against an instance under .invalid with dummy
credentials, and result-size answers get_table_schema from
tests/fixtures/sys_dictionary_change_request.json, with reference fields as the Table API
sends them. dist-files builds the sdist and the wheel (uv build) and compares their file lists
with scripts/dist-files.txt; after an intended change, --write-dist-files rewrites that list.
private-names searches the tracked files and the built sdist and wheel for the names in a list
kept outside the repository (VERIFY_PRIVATE_NAMES, else ~/.config/mcp-server-servicenow/
private-names.txt; one name per line, "allow <glob>" exempts tracked paths). It prints counts
and paths, never a name, and SKIP when there is no list. A .env file is never read, and SERVICENOW_* and MCP_* variables are removed from
the environment of these checks.

--live reads SERVICENOW_INSTANCE_URL and the credentials from the environment only, never
from a file, and runs mcp-server-servicenow --check, scripts/stdio_smoke.py --profile readonly
and the result-size probe against the instance over stdio. It changes nothing. Everything it
prints has the instance and the credential values replaced by placeholders.

--evals runs the behaviour-eval line from RELEASING.md with a 5 USD ceiling; it spends model
usage, so run it only when asked.

Output: one "PASS|FAIL|SKIP <check> (<secs>s) - <evidence>" line per check (every check runs,
even after a failure), then the last 30 lines of each failing check's output, then one verdict
line: "VERIFY: PASS|FAIL - scripts/verify.py (<tiers>) - <passed>/<run> checks[; failed:
<names>][; skipped: <names>]". A skipped check neither passes nor fails. The exit code is 0
only for PASS.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
SCRIPT = "scripts/verify.py"
LINT_PATHS = ("src/", "tests/", "scripts/")
TAIL_LINES = 30

# ServiceNow's StarShell harness cuts every tool result at this many characters.
RESULT_LIMIT = 10_000
SIZE_TABLE = "change_request"
# An inherited task field ("Effective number"): when the result is cut, it is one of the
# fields the model never sees.
SIZE_FIELD = "task_effective_number"
SIZE_FIXTURE = REPO / "tests" / "fixtures" / "sys_dictionary_change_request.json"
FAKE_INSTANCE = "https://example.service-now.com"
OFFLINE_INSTANCE = "https://verify.invalid"
# The files the sdist and the wheel must hold, version-free ("sdist <path>", "wheel <path>").
DIST_FILES = REPO / "scripts" / "dist-files.txt"
# Names that must not reach the public repository or PyPI. The list itself stays private.
PRIVATE_NAMES_ENV = "VERIFY_PRIVATE_NAMES"
PRIVATE_NAMES_DEFAULT = "~/.config/mcp-server-servicenow/private-names.txt"

CREDENTIAL_SETS = (
    ("SERVICENOW_API_KEY",),
    ("SERVICENOW_USERNAME", "SERVICENOW_PASSWORD"),
    ("SERVICENOW_CLIENT_ID", "SERVICENOW_CLIENT_SECRET"),
)
# Settings whose values are not names or secrets; every other SERVICENOW_* and MCP_* value
# is replaced in what --live prints.
PLAIN_SETTINGS = {
    "SERVICENOW_AUTH_TYPE",
    "SERVICENOW_API_KEY_HEADER",
    "SERVICENOW_TIMEOUT",
    "SERVICENOW_DEBUG",
    "SERVICENOW_READ_ONLY",
    "SERVICENOW_ALLOW_JS_QUERIES",
    "SERVICENOW_AUDIT_LOG",
    "SERVICENOW_SKILLS",
}
# RELEASING.md, "Behaviour evals".
EVALS_COMMAND = (
    "claude plugin eval . --trust-plugin --runs 1 --ablation none --model sonnet "
    "--no-publish --max-cost-usd 5"
).split()
EVALS_EXIT = {
    0: "every case reached the threshold",
    1: "a case scored below the threshold",
    2: "the 5 USD ceiling stopped the run (partial results)",
}

# (passed, evidence, output): output is printed, as a tail, only when the check fails.
Outcome = Tuple[bool, str, str]


@dataclass
class Check:
    name: str
    passed: bool
    seconds: float
    evidence: str
    output: str = ""
    report: str = ""  # printed after the list whether or not the check passed
    skipped: bool = False  # could not run here (SKIP): neither passed nor failed


class Skip(Exception):
    """Raised by a check that cannot run here; its message is the evidence."""


# --- the evidence block -------------------------------------------------------------------


def one_line(text: str, limit: int = 400) -> str:
    """Evidence fits on its check's line."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def check_line(check: Check) -> str:
    status = "SKIP" if check.skipped else "PASS" if check.passed else "FAIL"
    return f"{status} {check.name} ({check.seconds:.1f}s) - {one_line(check.evidence)}"


def verdict_line(checks: Sequence[Check], tiers: Sequence[str]) -> str:
    ran = [c for c in checks if not c.skipped]
    failed = [c.name for c in ran if not c.passed]
    skipped = [c.name for c in checks if c.skipped]
    status = "PASS" if ran and not failed else "FAIL"
    line = (
        f"VERIFY: {status} - {SCRIPT} ({'+'.join(tiers)}) - "
        f"{len(ran) - len(failed)}/{len(ran)} checks"
    )
    if failed:
        line += "; failed: " + ", ".join(failed)
    if skipped:
        line += "; skipped: " + ", ".join(skipped)
    return line


def exit_code(checks: Sequence[Check]) -> int:
    """0 only when at least one check ran and every check that ran passed."""
    ran = [c for c in checks if not c.skipped]
    return 0 if ran and all(c.passed for c in ran) else 1


def tail(text: str, lines: int = TAIL_LINES) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def last_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        line = line.strip().strip("=").strip()
        if line:
            return line
    return "(no output)"


def judge_size(
    text: str, is_error: bool, limit: int = RESULT_LIMIT
) -> Tuple[bool, str]:
    """Whether a schema result reaches the model whole through a client that cuts at ``limit``."""
    if is_error:
        return False, f"the tool returned an error: {one_line(text, 300)}"
    at = text.find(SIZE_FIELD)
    size = f"{len(text):,} chars"
    if at < 0:
        return False, f"{size}; {SIZE_FIELD} is missing"
    where = f"{SIZE_FIELD} at char {at:,}"
    if at + len(SIZE_FIELD) > limit:
        where += ", past the cut"
    if len(text) >= limit:
        return False, f"{size}, over the {limit:,} limit; {where}"
    return True, f"{size}, under the {limit:,} limit; {where}"


# --- environments -------------------------------------------------------------------------


def scrubbed_env(env: Mapping[str, str]) -> Dict[str, str]:
    """The environment without any ServiceNow or MCP setting, and with .env loading off."""
    clean = {k: v for k, v in env.items() if not k.startswith(("SERVICENOW_", "MCP_"))}
    clean["PYTHON_DOTENV_DISABLED"] = "1"
    return clean


def offline_server_env(env: Mapping[str, str]) -> Dict[str, str]:
    clean = scrubbed_env(env)
    clean.update(
        SERVICENOW_INSTANCE_URL=OFFLINE_INSTANCE,
        SERVICENOW_AUTH_TYPE="basic",
        SERVICENOW_USERNAME="verify",
        SERVICENOW_PASSWORD="verify",
    )
    return clean


def live_env(env: Mapping[str, str]) -> Dict[str, str]:
    """The caller's environment, with .env loading off: credentials come from here only."""
    return {**env, "PYTHON_DOTENV_DISABLED": "1"}


def live_env_problem(env: Mapping[str, str]) -> Optional[str]:
    """One line saying why --live cannot run here, or None."""
    if not env.get("SERVICENOW_INSTANCE_URL", "").strip():
        return (
            "SERVICENOW_INSTANCE_URL is not set; start verify.py under a secret-store "
            "launcher that sets it and the credentials"
        )
    if not any(all(env.get(k, "").strip() for k in group) for group in CREDENTIAL_SETS):
        return (
            "no ServiceNow credentials in the environment: set SERVICENOW_API_KEY, "
            "SERVICENOW_USERNAME and SERVICENOW_PASSWORD, or SERVICENOW_CLIENT_ID and "
            "SERVICENOW_CLIENT_SECRET"
        )
    return None


def redactor(env: Mapping[str, str]) -> Callable[[str], str]:
    """Replace the instance and every ServiceNow or MCP value that names or unlocks something."""
    secrets: Dict[str, str] = {}
    for key, value in env.items():
        value = value.strip()
        if not key.startswith(("SERVICENOW_", "MCP_")) or key in PLAIN_SETTINGS:
            continue
        if len(value) < 3:
            continue
        secrets[value] = f"<{key}>"
        host = None
        if "URL" in key:
            # The CLI also takes an instance without a scheme, with a path or a
            # trailing slash, and prints it back as https://host.
            host = urlsplit(value if "://" in value else "https://" + value).hostname
        if host:
            secrets[host] = (
                "<instance>" if key == "SERVICENOW_INSTANCE_URL" else f"<{key}>"
            )
            label = host.split(".")[0]
            if key == "SERVICENOW_INSTANCE_URL" and len(label) >= 4:
                secrets[label] = "<instance>"
    ordered = sorted(secrets, key=len, reverse=True)

    def redact(text: str) -> str:
        for value in ordered:
            text = text.replace(value, secrets[value])
        return text

    return redact


# --- subprocesses -------------------------------------------------------------------------


def run(
    cmd: Sequence[str], *, timeout: float, env: Optional[Mapping[str, str]] = None
) -> Tuple[int, str]:
    """Run a command in the repository; stdout and stderr together."""
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=REPO,
            env=dict(env) if env is not None else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.output or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return 124, f"{out}\n(timed out after {timeout:.0f}s)"
    except OSError as exc:
        return 127, f"cannot run {cmd[0]}: {exc}"
    return proc.returncode, proc.stdout


def describe(exc: BaseException) -> str:
    text = str(exc).strip()
    if isinstance(exc, TimeoutError) and not text:
        text = "no answer in time"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def python(*args: str) -> List[str]:
    return [sys.executable, *args]


def server_launcher() -> Tuple[List[str], str]:
    """The real CLI the way a client starts it, and a label for the evidence.

    ``uv run`` sets UV for its children, so under ``uv run`` the app starts with
    ``uv run --frozen`` (never without --frozen: uv.lock stays as it is). Started some
    other way, the venv's own entry point runs: the same CLI without uv in front.
    """
    uv = os.environ.get("UV")
    if uv and Path(uv).is_file():
        return (
            [uv, "run", "--frozen", "--project", str(REPO), "mcp-server-servicenow"],
            "uv run --frozen mcp-server-servicenow",
        )
    script = shutil.which(
        "mcp-server-servicenow", path=str(Path(sys.executable).parent)
    )
    if script:
        return [script], "the venv's mcp-server-servicenow"
    return python("-m", "servicenow_mcp.cli"), "python -m servicenow_mcp.cli"


async def stdio_session(
    cmd: Sequence[str],
    env: Mapping[str, str],
    log: Path,
    action: Callable[[Any], Awaitable[Any]],
    timeout: float = 120,
) -> Any:
    """Start the server over stdio, run ``action(client)`` and stop the server."""
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport

    transport = StdioTransport(
        cmd[0],
        list(cmd[1:]),
        env=dict(env),
        cwd=str(REPO),
        keep_alive=False,
        log_file=log,
    )

    async def session() -> Any:
        async with Client(transport) as client:
            return await action(client)

    return await asyncio.wait_for(session(), timeout)


def result_text(result: Any) -> str:
    return "".join(
        block.text for block in result.content if getattr(block, "type", None) == "text"
    )


async def call_schema(client: Any) -> Tuple[str, bool]:
    result = await client.call_tool(
        "get_table_schema", {"table_name": SIZE_TABLE}, raise_on_error=False
    )
    return result_text(result), bool(result.is_error)


# --- the fake Table API behind result-size -------------------------------------------------


class FakeRequestError(Exception):
    """get_table_schema sent a request the fake does not model."""


class FakeResponse:
    status_code = 200
    ok = True
    reason = "OK"

    def __init__(self, url: str, payload: Dict[str, Any], total: int) -> None:
        from requests.structures import CaseInsensitiveDict

        self.url = url
        self.text = json.dumps(payload)
        self.content = self.text.encode("utf-8")
        self.headers = CaseInsensitiveDict(
            {
                "Content-Type": "application/json;charset=UTF-8",
                "X-Total-Count": str(total),
            }
        )

    def json(self) -> Any:
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        return None


class FakeTableAPI:
    """sys_db_object and sys_dictionary for one table's hierarchy, as the Table API answers.

    Reference fields come back as {"link", "value"} unless the request sets
    sysparm_exclude_reference_link=true, as on an instance: for change_request that link
    is most of the result (30,430 characters here, within a few hundred of what an instance
    returns). A request it does not model raises FakeRequestError, so a new request shape
    fails the check with a reason instead of measuring the wrong thing.
    """

    PARAMS = {
        "sysparm_query",
        "sysparm_fields",
        "sysparm_limit",
        "sysparm_offset",
        "sysparm_exclude_reference_link",
        "sysparm_display_value",
        "sysparm_no_count",
        "sysparm_suppress_pagination_header",
    }
    IGNORED_TERM = re.compile(
        r"ORDERBY(DESC)?\w+|internal_type!=collection|active=true"
    )
    # sys_dictionary columns that are references, and the table each one points at.
    DICTIONARY_REFERENCES = {
        "internal_type": "sys_glide_object",
        "reference": "sys_db_object",
    }

    def __init__(self, fixture: Mapping[str, Any], instance: str) -> None:
        self.instance = instance.rstrip("/")
        self.hierarchy: List[str] = list(fixture["hierarchy"])
        self.dictionary: Dict[str, List[Dict[str, Any]]] = fixture[
            "sys_dictionary_rows_by_table"
        ]
        # Placeholder sys_ids, obviously not an instance's.
        self.ids = {t: f"{i + 1:032d}" for i, t in enumerate(self.hierarchy)}
        self.links: Set[bool] = set()
        self.missing: Set[str] = set()
        self.errors: List[str] = []

    def __call__(
        self,
        method: str,
        url: str,
        timeout: int = 30,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
    ) -> FakeResponse:
        try:
            return self._answer(method, url, dict(params or {}))
        except FakeRequestError as exc:
            self.errors.append(str(exc))
            raise

    def _answer(self, method: str, url: str, params: Dict[str, Any]) -> FakeResponse:
        def refuse(why: str) -> FakeRequestError:
            return FakeRequestError(
                f"the fake Table API in {SCRIPT} does not model {why} "
                f"({method} {urlsplit(url).path} {params}); extend FakeTableAPI"
            )

        if method.upper() != "GET":
            raise refuse("a write")
        unknown = sorted(set(params) - self.PARAMS)
        if unknown:
            raise refuse(f"the parameters {', '.join(unknown)}")
        if str(params.get("sysparm_display_value", "false")).lower() != "false":
            raise refuse("display values")
        path = urlsplit(url).path
        prefix = "/api/now/table/"
        if not path.startswith(prefix):
            raise refuse("this API")
        table, _, sys_id = path[len(prefix) :].partition("/")
        links = str(params.get("sysparm_exclude_reference_link", "")).lower() != "true"
        if table == "sys_db_object":
            rows = self._db_objects(params, sys_id, refuse)
        elif table == "sys_dictionary" and not sys_id:
            names = self._names(params, refuse)
            rows = [r for t in self.hierarchy if t in names for r in self.dictionary[t]]
            self.links.add(links)
        else:
            raise refuse(f"the table {table}")
        rows = [self._shape(table, row, params, links) for row in rows]
        if sys_id:
            if not rows:
                raise refuse(f"the sys_id {sys_id}")
            return FakeResponse(url, {"result": rows[0]}, 1)
        offset = int(params.get("sysparm_offset") or 0)
        limit = int(params.get("sysparm_limit") or 10_000)
        return FakeResponse(url, {"result": rows[offset : offset + limit]}, len(rows))

    def _names(
        self, params: Mapping[str, Any], refuse: Callable[[str], Exception]
    ) -> Set[str]:
        names: Set[str] = set()
        for term in str(params.get("sysparm_query") or "").split("^"):
            term = (
                term[2:]
                if term.startswith("OR") and not term.startswith("ORDERBY")
                else term
            )
            if not term or self.IGNORED_TERM.fullmatch(term):
                continue
            if term.startswith("nameIN"):
                names.update(term[len("nameIN") :].split(","))
            elif term.startswith("name="):
                names.add(term[len("name=") :])
            else:
                raise refuse(f"the query term {term!r}")
        if not names:
            raise refuse("a query without a table name")
        return names

    def _db_objects(
        self, params: Mapping[str, Any], sys_id: str, refuse: Callable[[str], Exception]
    ) -> List[Dict[str, Any]]:
        rows = [
            {
                "sys_id": self.ids[t],
                "name": t,
                "super_class": self.ids[self.hierarchy[i + 1]]
                if i + 1 < len(self.hierarchy)
                else "",
            }
            for i, t in enumerate(self.hierarchy)
        ]
        if sys_id:
            return [r for r in rows if r["sys_id"] == sys_id]
        names = self._names(params, refuse)
        return [r for r in rows if r["name"] in names]

    def _shape(
        self, table: str, row: Mapping[str, Any], params: Mapping[str, Any], links: bool
    ) -> Dict[str, Any]:
        wanted = [f.strip() for f in str(params.get("sysparm_fields") or "").split(",")]
        wanted = [f for f in wanted if f] or list(row)
        shaped: Dict[str, Any] = {}
        for key in wanted:
            if table == "sys_db_object" and key == "super_class.name":
                parent = row.get("super_class") or ""
                shaped[key] = next((t for t, i in self.ids.items() if i == parent), "")
            elif key in row:
                shaped[key] = (
                    self._reference(table, key, row[key]) if links else row[key]
                )
            else:
                self.missing.add(f"{table}.{key}")
        return shaped

    def _reference(self, table: str, key: str, value: Any) -> Any:
        if not value:
            return value
        if table == "sys_dictionary" and key in self.DICTIONARY_REFERENCES:
            target = self.DICTIONARY_REFERENCES[key]
            link = f"{self.instance}/api/now/table/{target}?name={value}"
            return {"link": link, "value": value}
        if table == "sys_db_object" and key == "super_class":
            link = f"{self.instance}/api/now/table/sys_db_object/{value}"
            return {"link": link, "value": value}
        return value

    def describe(self) -> str:
        counts = " + ".join(f"{t} {len(self.dictionary[t])}" for t in self.hierarchy)
        if self.links == {True}:
            refs = "reference links on, as sent without sysparm_exclude_reference_link"
        elif self.links == {False}:
            refs = "reference links excluded by the request"
        else:
            refs = "reference links mixed" if self.links else "sys_dictionary not read"
        text = f"fixture: {counts} fields; {refs}"
        if self.missing:
            text += "; fields not in the fixture: " + ", ".join(sorted(self.missing))
        return text


async def offline_schema_call(fake: FakeTableAPI) -> Tuple[str, bool]:
    """Call get_table_schema in-process, as scripts/contract.py reads the contract."""
    from contextlib import ExitStack
    from unittest.mock import patch

    import requests
    from fastmcp import Client

    import servicenow_mcp.server as server
    from servicenow_mcp.utils.config import (
        AuthConfig,
        AuthType,
        BasicAuthConfig,
        ServerConfig,
    )

    server.init_services(
        ServerConfig(
            instance_url=FAKE_INSTANCE,
            auth=AuthConfig(
                type=AuthType.BASIC,
                basic=BasicAuthConfig(username="verify", password="verify"),
            ),
        )
    )
    import servicenow_mcp.resources  # noqa: F401  (registers resources and skills)
    import servicenow_mcp.tools.catalog_tools  # noqa: F401
    import servicenow_mcp.tools.cmdb_tools  # noqa: F401
    import servicenow_mcp.tools.system_tools  # noqa: F401
    import servicenow_mcp.tools.table_tools  # noqa: F401
    import servicenow_mcp.tools.update_set_tools  # noqa: F401

    def no_network(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(
            f"{SCRIPT} is offline: a request went around the fake Table API"
        )

    original = server.make_sn_request
    bound = [
        name
        for name, module in list(sys.modules.items())
        if name.startswith("servicenow_mcp")
        and getattr(module, "make_sn_request", None) is original
    ]
    with ExitStack() as stack:
        for name in bound:
            stack.enter_context(patch(f"{name}.make_sn_request", fake))
        stack.enter_context(
            patch(
                "servicenow_mcp.middleware.read_only_identity.has_role",
                return_value=False,
            )
        )
        stack.enter_context(patch.object(requests.Session, "request", no_network))
        async with Client(server.mcp) as client:
            return await call_schema(client)


# --- offline checks -----------------------------------------------------------------------


def check_lint() -> Outcome:
    env = scrubbed_env(os.environ)
    code_a, out_a = run(
        python("-m", "ruff", "check", *LINT_PATHS), timeout=300, env=env
    )
    code_b, out_b = run(
        python("-m", "ruff", "format", "--check", *LINT_PATHS), timeout=300, env=env
    )
    evidence = f"ruff check: {last_line(out_a)}; ruff format: {last_line(out_b)}"
    output = "\n".join(
        f"$ ruff {what} {' '.join(LINT_PATHS)}\n{out}"
        for what, code, out in (
            ("check", code_a, out_a),
            ("format --check", code_b, out_b),
        )
        if code
    )
    return code_a == 0 and code_b == 0, evidence, output


def check_types() -> Outcome:
    code, out = run(python("-m", "mypy"), timeout=600, env=scrubbed_env(os.environ))
    return code == 0, f"mypy: {last_line(out)}", out


def check_unit_tests() -> Outcome:
    code, out = run(
        python("-m", "pytest", "-q", "--ignore=tests/integration"),
        timeout=1200,
        env=scrubbed_env(os.environ),
    )
    return code == 0, f"pytest --ignore=tests/integration: {last_line(out)}", out


def check_contract() -> Outcome:
    code, out = run(
        python("scripts/contract.py"), timeout=300, env=scrubbed_env(os.environ)
    )
    if code == 0:
        return True, "docs/contract.json and docs/tools.md match the server", out
    return False, last_line(out), out


def check_skills() -> Outcome:
    """CI's strict skill validation of the three trees it checks (citations need the network: CI only)."""
    env = scrubbed_env(os.environ)
    results: List[str] = []
    failed: List[str] = []
    output: List[str] = []
    for path in ("src/servicenow_mcp/skills", ".", "examples"):
        code, out = run(
            python("-m", "servicenow_mcp.cli", "--validate-skills", path, "--strict"),
            timeout=180,
            env=env,
        )
        results.append(f"{path}: {last_line(out)}")
        if code:
            failed.append(path)
            output.append(f"$ --validate-skills {path} --strict\n{out}")
    if failed:
        return False, "; ".join(results), "\n".join(output)
    return True, "; ".join(results), ""


def plugin_dirs() -> List[Path]:
    examples = REPO / "examples"
    found = [REPO]
    if examples.is_dir():
        found += sorted(
            p
            for p in examples.iterdir()
            if (p / ".claude-plugin" / "plugin.json").is_file()
        )
    return found


# Top-level folders a mock regeneration never reads: left out of the temporary copy.
_COPY_SKIP = {
    ".git", ".venv", "examples", "node_modules", "dist", "build",
    ".mypy_cache", ".ruff_cache", ".pytest_cache", "__pycache__",
}  # fmt: skip


def _copy_plugin(plugin: Path, copy: Path) -> None:
    """Copy a plugin as committed so far, without the folders the generator ignores."""

    def ignore(folder: str, names: List[str]) -> List[str]:
        if Path(folder) == plugin:
            return [n for n in names if n in _COPY_SKIP]
        return [n for n in names if n == "__pycache__"]

    shutil.copytree(plugin, copy, ignore=ignore)


def mock_changes(copy: Path, plugin: Path) -> List[str]:
    """What regenerating evals/mocks in ``copy`` would add to or change in ``plugin``, as committed."""
    changed: List[str] = []
    mocks = copy / "evals" / "mocks"
    for new in sorted(p for p in mocks.rglob("*") if p.is_file()):
        rel = new.relative_to(copy).as_posix()
        committed = plugin / rel
        if not committed.is_file():
            changed.append(f"{rel} would be added")
        elif committed.read_bytes() != new.read_bytes():
            changed.append(f"{rel} is stale")
    return changed


def check_eval_mocks() -> Outcome:
    """Regenerate each plugin's mocks in a copy; nothing under evals/mocks may change or appear."""
    env = scrubbed_env(os.environ)
    fresh: List[str] = []
    problems: List[str] = []
    output: List[str] = []
    with tempfile.TemporaryDirectory(prefix="verify-mocks-") as tmp:
        for plugin in plugin_dirs():
            label = "." if plugin == REPO else plugin.relative_to(REPO).as_posix()
            copy = Path(tmp) / (plugin.name if plugin != REPO else "root")
            _copy_plugin(plugin, copy)
            code, out = run(
                python("-m", "servicenow_mcp.cli", "--eval-mocks", str(copy)),
                timeout=180,
                env=env,
            )
            mocks = copy / "evals" / "mocks"
            if code or not list(mocks.glob("*/_tools.json")):
                problems.append(f"{label}: --eval-mocks failed (exit {code})")
                output.append(f"$ --eval-mocks {label}\n{out}")
                continue
            changed = mock_changes(copy, plugin)
            if changed:
                problems.append(f"{label}: " + ", ".join(changed))
            else:
                fresh.append(label)
    if problems:
        fix = "regenerate: uv run --frozen mcp-server-servicenow --eval-mocks <plugin dir>"
        output.append(fix)
        return False, "; ".join(problems) + f"; {fix}", "\n".join(output)
    return (
        True,
        f"evals/mocks is current in {len(fresh)} plugins: {', '.join(fresh)}",
        "",
    )


def check_app_stdio() -> Outcome:
    sys.path.insert(0, str(REPO))
    from tests.inventory import ALL_TOOLS, READ_TOOLS

    cmd, label = server_launcher()

    async def inspect(client: Any) -> Tuple[List[str], int, str, str]:
        tools = [t.name for t in await client.list_tools()]
        resources = await client.list_resources()
        info = client.server_info
        server = f"{info.name} {info.version}" if info else "no server info"
        server += f", protocol {client.protocol_version}"
        return tools, len(resources), client.instructions or "", server

    with tempfile.TemporaryDirectory(prefix="verify-app-") as tmp:
        log = Path(tmp) / "server.log"
        try:
            tools, resources, instructions, server = asyncio.run(
                stdio_session(cmd, offline_server_env(os.environ), log, inspect)
            )
        except Exception as exc:
            stderr = log.read_text(errors="replace") if log.exists() else ""
            evidence = f"{label} over stdio did not answer: {describe(exc)}"
            return (
                False,
                evidence,
                f"{traceback.format_exc()}\nserver stderr:\n{stderr}",
            )
    got = set(tools)
    read = len(got & READ_TOOLS)
    evidence = (
        f"{label} over stdio (instance {OFFLINE_INSTANCE}): {len(tools)} tools "
        f"({read} read, {len(got) - read} write), {resources} resources, "
        f"instructions {len(instructions):,} chars, {server}"
    )
    problems = []
    if got != ALL_TOOLS:
        missing, extra = sorted(ALL_TOOLS - got), sorted(got - ALL_TOOLS)
        problems.append(
            f"tools differ from tests/inventory.py: missing {missing}, extra {extra}"
        )
    if not instructions:
        problems.append("no server instructions")
    if problems:
        return False, f"{evidence}; " + "; ".join(problems), "\n".join(problems)
    return True, evidence, ""


def check_result_size() -> Outcome:
    fixture = json.loads(SIZE_FIXTURE.read_text(encoding="utf-8"))
    fake = FakeTableAPI(fixture, FAKE_INSTANCE)
    text, is_error = asyncio.run(offline_schema_call(fake))
    if fake.errors:
        return False, fake.errors[0], "\n".join(fake.errors)
    passed, evidence = judge_size(text, is_error)
    evidence = (
        f"get_table_schema(table_name={SIZE_TABLE!r}): {evidence} ({fake.describe()})"
    )
    output = (
        f"{evidence}\nStarShell keeps characters 0-{RESULT_LIMIT - 1:,}; the result ends:\n"
        f"...{text[-300:]}"
    )
    return passed, evidence, "" if passed else output


# --- live checks --------------------------------------------------------------------------


# --- what ships: the built files and the private names --------------------------------------

_BUILD: Dict[str, Path] = {}


def built_dists() -> Tuple[Path, Path]:
    """Build the sdist and the wheel once per run (uv build, in a temporary folder)."""
    if "dir" not in _BUILD:
        out = Path(tempfile.mkdtemp(prefix="verify-dist-"))
        atexit.register(shutil.rmtree, out, True)
        code, text = run(
            ["uv", "build", "--out-dir", str(out)],
            timeout=600,
            env=scrubbed_env(os.environ),
        )
        if code:
            shutil.rmtree(out, ignore_errors=True)
            raise RuntimeError(f"uv build failed: {last_line(text)}")
        _BUILD["dir"] = out
    out = _BUILD["dir"]
    sdists, wheels = sorted(out.glob("*.tar.gz")), sorted(out.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        raise RuntimeError(f"uv build made {len(sdists)} sdists, {len(wheels)} wheels")
    return sdists[0], wheels[0]


def dist_contents(sdist: Path, wheel: Path) -> Iterator[Tuple[str, bytes]]:
    """("sdist <path>" | "wheel <path>", bytes) for every file, without the version.

    The sdist's top folder (name-version/) is dropped, and the wheel's name-version.dist-info/
    becomes <dist-info>/, so the list does not change with a version bump.
    """
    with tarfile.open(sdist) as tar:
        for member in tar.getmembers():
            if member.isfile():
                data = tar.extractfile(member)
                body = data.read() if data else b""
                yield "sdist " + member.name.split("/", 1)[-1], body
    with zipfile.ZipFile(wheel) as whl:
        for name in whl.namelist():
            if name.endswith("/"):
                continue
            top, _, rest = name.partition("/")
            path = f"<dist-info>/{rest}" if top.endswith(".dist-info") else name
            yield "wheel " + path, whl.read(name)


def read_dist_files(path: Path) -> List[str]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return sorted(
        s for s in (line.strip() for line in lines) if s and not s.startswith("#")
    )


DIST_FILES_HEADER = """\
# The files the sdist and the wheel hold, version-free: "sdist <path>" or "wheel <path>".
# /verify's dist-files check builds both and compares them with this list, so a file that
# starts shipping (or stops) shows up in review. The sdist is an allowlist
# (pyproject.toml, [tool.hatch.build.targets.sdist] only-include). After an intended change:
#   uv run --frozen --extra dev python scripts/verify.py --write-dist-files
"""


def write_dist_files() -> int:
    names = sorted(name for name, _ in dist_contents(*built_dists()))
    DIST_FILES.write_text(DIST_FILES_HEADER + "\n".join(names) + "\n", encoding="utf-8")
    print(f"wrote {DIST_FILES.relative_to(REPO)}: {len(names)} files")
    return 0


def compare_dist_files(actual: Sequence[str], expected: Sequence[str]) -> Outcome:
    counts = ", ".join(
        f"{kind} {sum(1 for a in actual if a.startswith(kind + ' '))} files"
        for kind in ("sdist", "wheel")
    )
    listed = DIST_FILES.relative_to(REPO)
    added = sorted(set(actual) - set(expected))
    removed = sorted(set(expected) - set(actual))
    if not added and not removed:
        return True, f"{counts}; match {listed}", ""
    parts = []
    if added:
        parts.append(f"built but not listed: {', '.join(added)}")
    if removed:
        parts.append(f"listed but not built: {', '.join(removed)}")
    hint = f"intended? run scripts/verify.py --write-dist-files and commit {listed}"
    output = "\n".join([f"+ {a}" for a in added] + [f"- {r}" for r in removed] + [hint])
    return False, f"{counts}; " + "; ".join(parts), output


def check_dist_files() -> Outcome:
    actual = sorted(name for name, _ in dist_contents(*built_dists()))
    return compare_dist_files(actual, read_dist_files(DIST_FILES))


def private_names_path(env: Mapping[str, str]) -> Path:
    return Path(env.get(PRIVATE_NAMES_ENV) or PRIVATE_NAMES_DEFAULT).expanduser()


def read_private_names(text: str) -> Tuple[List[str], List[str]]:
    """(names, allowed path globs) from the private list; names are matched case-blind."""
    names: List[str] = []
    allowed: List[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("allow "):
            allowed.append(line[len("allow ") :].strip())
        else:
            names.append(line.lower())
    return names, allowed


def name_hits(
    items: Iterable[Tuple[str, bytes]], names: Sequence[str]
) -> Dict[str, int]:
    """Path -> number of name occurrences in the path and the body, if any."""
    hits: Dict[str, int] = {}
    for path, body in items:
        text = path.lower() + "\n" + body.decode("utf-8", "replace").lower()
        count = sum(text.count(name) for name in names)
        if count:
            hits[path] = count
    return hits


def without_names(path: str, names: Sequence[str]) -> str:
    """The path as it may be printed: a listed name in it becomes a placeholder."""
    for name in sorted(names, key=len, reverse=True):
        path = re.sub(re.escape(name), "<private>", path, flags=re.IGNORECASE)
    return path


def tracked_files() -> Iterator[Tuple[str, bytes]]:
    code, out = run(["git", "ls-files", "-z"], timeout=60)
    if code:
        raise RuntimeError(f"git ls-files failed: {last_line(out)}")
    for rel in filter(None, out.split("\0")):
        path = REPO / rel
        if path.is_file() and not path.is_symlink():
            yield rel, path.read_bytes()


def private_name_report(
    names: Sequence[str],
    allowed: Sequence[str],
    tree: Mapping[str, int],
    built: Mapping[str, int],
) -> Outcome:
    """The verdict from hit counts alone: no name is ever part of the evidence or output."""
    exempt = sorted(p for p in tree if any(fnmatch.fnmatch(p, g) for g in allowed))
    bad_tree = {p: n for p, n in tree.items() if p not in exempt}
    evidence = (
        f"{len(names)} private names; tracked files: {sum(bad_tree.values())} hits in "
        f"{len(bad_tree)} files ({len(exempt)} allowed files skipped); built sdist and "
        f"wheel: {sum(built.values())} hits in {len(built)} files"
    )
    found = {**bad_tree, **built}
    if not found:
        return True, evidence, ""
    shown = [(without_names(p, names), n) for p, n in sorted(found.items())]
    where = ", ".join(p for p, _ in shown)
    output = "\n".join(f"{p}: {n} hits" for p, n in shown)
    return False, f"{evidence}: {where}", output


def check_private_names() -> Outcome:
    path = private_names_path(os.environ)
    if not path.is_file():
        raise Skip(f"no private list ({PRIVATE_NAMES_ENV}, or {PRIVATE_NAMES_DEFAULT})")
    names, allowed = read_private_names(path.read_text(encoding="utf-8"))
    if not names:
        raise Skip("the private list holds no names")
    tree = name_hits(tracked_files(), names)
    built = name_hits(dist_contents(*built_dists()), names)
    return private_name_report(names, allowed, tree, built)


def failure_tail(text: str, redact: Callable[[str], str], chars: int = 1500) -> str:
    """The end of a failing result, redacted first: a value cut in half by the slice would escape redaction."""
    return redact(text)[-chars:]


def live_checks(env: Mapping[str, str]) -> List[Tuple[str, Callable[[], Outcome]]]:
    problem = live_env_problem(env)
    if problem:
        return [("live", lambda: (False, problem, ""))]
    redact = redactor(env)
    run_env = live_env(env)
    cmd, label = server_launcher()

    def check() -> Outcome:
        code, out = run([*cmd, "--check"], timeout=300, env=run_env)
        out = redact(out)
        evidence = f"mcp-server-servicenow --check: {last_line(out)}"
        failed = [line for line in out.splitlines() if line.startswith("FAIL")]
        if failed:
            evidence += f"; first: {failed[0]}"
        return code == 0, evidence, out

    def smoke() -> Outcome:
        code, out = run(
            python("scripts/stdio_smoke.py", "--profile", "readonly"),
            timeout=1200,
            env=run_env,
        )
        out = redact(out)
        summary = next(
            (
                line.strip()
                for line in reversed(out.splitlines())
                if re.fullmatch(r"\d+/\d+ passed", line.strip())
            ),
            last_line(out),
        )
        fails = sum(line.startswith("FAIL ") for line in out.splitlines())
        evidence = f"stdio_smoke.py --profile readonly: {summary}, {fails} FAIL lines"
        return code == 0, evidence, out

    def size() -> Outcome:
        with tempfile.TemporaryDirectory(prefix="verify-live-") as tmp:
            log = Path(tmp) / "server.log"
            try:
                text, is_error = asyncio.run(
                    stdio_session(cmd, run_env, log, call_schema, timeout=300)
                )
            except Exception as exc:
                stderr = log.read_text(errors="replace") if log.exists() else ""
                why = redact(describe(exc))
                return (
                    False,
                    f"{label} over stdio did not answer: {why}",
                    redact(stderr),
                )
        # Measure the text as the instance sent it; redact only what is printed.
        passed, evidence = judge_size(text, is_error)
        evidence = redact(
            f"get_table_schema(table_name={SIZE_TABLE!r}) live: {evidence}"
        )
        return passed, evidence, "" if passed else failure_tail(text, redact)

    return [("live-check", check), ("live-smoke", smoke), ("live-result-size", size)]


# --- evals --------------------------------------------------------------------------------


def check_evals() -> Outcome:
    if not shutil.which(EVALS_COMMAND[0]):
        return False, f"{EVALS_COMMAND[0]} is not on PATH", ""
    results = REPO / "evals" / "results"
    before = set(results.iterdir()) if results.is_dir() else set()
    code, out = run(EVALS_COMMAND, timeout=7200, env=scrubbed_env(os.environ))
    after = set(results.iterdir()) if results.is_dir() else set()
    new = sorted(p.name for p in after - before)
    where = f"; results in evals/results/{new[-1]}" if new else ""
    meaning = EVALS_EXIT.get(code, "the run failed")
    return code == 0, f"claude plugin eval (exit {code}): {meaning}{where}", out


# --- main ---------------------------------------------------------------------------------


def run_check(name: str, fn: Callable[[], Outcome]) -> Check:
    started = time.monotonic()
    try:
        passed, evidence, output = fn()
    except Skip as skip:
        return Check(name, True, time.monotonic() - started, str(skip), skipped=True)
    except Exception as exc:
        passed, evidence = False, f"error: {type(exc).__name__}: {exc}"
        output = traceback.format_exc()
    return Check(name, passed, time.monotonic() - started, evidence, output)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="also check a live instance (SERVICENOW_* variables from the environment)",
    )
    parser.add_argument(
        "--evals",
        action="store_true",
        help="also run the behaviour evals (spends model usage, 5 USD ceiling)",
    )
    parser.add_argument(
        "--write-dist-files",
        action="store_true",
        help=f"build the sdist and wheel, rewrite {DIST_FILES.relative_to(REPO)} and stop",
    )
    args = parser.parse_args(argv)
    if args.write_dist_files:
        return write_dist_files()

    plan: List[Tuple[str, Callable[[], Outcome]]] = [
        ("lint", check_lint),
        ("types", check_types),
        ("unit-tests", check_unit_tests),
        ("contract", check_contract),
        ("eval-mocks", check_eval_mocks),
        ("skills", check_skills),
        ("app-stdio", check_app_stdio),
        ("result-size", check_result_size),
        ("dist-files", check_dist_files),
        ("private-names", check_private_names),
    ]
    tiers = ["offline"]
    if args.live:
        tiers.append("live")
        plan += live_checks(os.environ)
    if args.evals:
        tiers.append("evals")
        plan.append(("evals", check_evals))

    print(f"{SCRIPT}: {'+'.join(tiers)}, {len(plan)} checks", flush=True)
    checks: List[Check] = []
    for name, fn in plan:
        check = run_check(name, fn)
        if name == "evals" and check.passed:
            check.report = tail(check.output, 20)
        checks.append(check)
        print(check_line(check), flush=True)
    for check in checks:
        if not check.passed and check.output.strip():
            print(f"\n--- FAIL {check.name}: last {TAIL_LINES} lines ---")
            print(tail(check.output))
        if check.report:
            print(f"\n--- {check.name}: summary ---")
            print(check.report)
    print()
    print(verdict_line(checks, tiers), flush=True)
    return exit_code(checks)


if __name__ == "__main__":
    sys.path.insert(0, str(REPO / "src"))
    sys.exit(main())
