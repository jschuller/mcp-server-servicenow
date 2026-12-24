"""scripts/stdio_smoke.py: what counts as a refused write, and the order checks."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from fastmcp.exceptions import ToolError

SCRIPT = Path(__file__).parent.parent / "scripts" / "stdio_smoke.py"


@pytest.fixture
def smoke(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("stdio_smoke", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(sleep=no_sleep))
    return module


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Access denied (403). The user may lack permissions", True),
        ("Authentication failed (401). Check", True),
        ("Not found (404). There is no such record, or an ACL hides it", False),
        ("Request timed out", False),
    ],
)
def test_a_404_is_not_a_refused_write(
    smoke: ModuleType, text: str, expected: bool
) -> None:
    assert smoke.refused(Exception(text)) is expected


class Orders:
    """The server as the order checks see it: two items, and a flow per order.

    A flow is QUEUED on the first look and WAITING after it; a rejection ends
    it. Deleting the request alone leaves it waiting, as ServiceNow does. The
    adapter costs nothing, so its request's flow is done at once and a second
    flow waits on the item.
    """

    ITEMS = {"Apple iPhone 13": "phone", "USB-C power adapter": "adapter"}

    def __init__(self, bug: str = "") -> None:
        self.bug = bug
        self.requests: dict[str, dict[str, Any]] = {}
        self.flows: dict[str, str] = {}
        self.log: list[str] = []

    async def __aenter__(self) -> "Orders":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def call_tool(self, name: str, args: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(structured_content=getattr(self, name)(**args))

    def get_current_user(self) -> dict[str, Any]:
        return {"user_sys_id": "me"}

    def get_catalog_item(self, sys_id: str) -> dict[str, Any]:
        def ask(name: str, *values: str, **more: Any) -> dict[str, Any]:
            choices = [{"value": v, "label": v} for v in values]
            return {"name": name, "mandatory": True, "choices": choices, **more}

        return {
            "variables": [
                ask("is_this_a_replacement_for_a_lost_or_broken_iphone", "yes", "no"),
                ask("monthly_data_allowance", "500MB", "Unlimited"),
                ask("color", "green", "red", default="green"),
                ask("storage", "128", "256", default="128"),
            ]
        }

    def order_catalog_item(
        self,
        sys_id: str,
        variables: dict[str, Any],
        quantity: int = 1,
        requested_for: str = "me",
    ) -> dict[str, Any]:
        if sys_id == "phone" and self.bug != "takes anything":
            for wrong, says in (
                (not variables, "x is mandatory"),
                ("colour" in variables, "1 name(s) are not questions of this item"),
                (variables.get("storage") == "64", "storage takes one of these"),
            ):
                if wrong:
                    raise ToolError(f"Nothing was ordered. {says}")
        kept = dict(variables)
        if sys_id == "phone":
            kept.setdefault("color", "green")
        else:
            kept["requested_for"] = requested_for
            if self.bug == "requested for is lost":
                kept["requested_for"] = requested_for = "me"
        key = f"req{len(self.log)}"
        self.log.append(f"order {sys_id}")
        self.requests[key] = {
            "sys_id": key,
            "number": key.upper(),
            "requested_for": requested_for,
            "cat_item": sys_id,
            "quantity": str(quantity),
            "kept": kept,
        }
        if self.bug != "no flow":
            self.flows[key] = "QUEUED" if sys_id == "phone" else "COMPLETE"
            if sys_id == "adapter":
                self.flows[f"item-{key}"] = "QUEUED"
        if self.bug == "answer is lost":
            raise ToolError("Request timed out | Hint: may have been placed")
        return {"request_number": key.upper(), "request_sys_id": key}

    def list_records(
        self, table_name: str, query: str, fields: str, **_: Any
    ) -> dict[str, Any]:
        rows = getattr(self, f"_{table_name}")(query)
        names = fields.split(",")
        return {"records": [{n: row[n] for n in names} for row in rows]}

    def _sys_user(self, _query: str) -> list[dict[str, Any]]:
        return [{"sys_id": "other"}]

    def _sc_cat_item(self, query: str) -> list[dict[str, Any]]:
        name = re.search(r"name=([^^]+)", query)[1]
        return [{"sys_id": self.ITEMS[name]}] if name in self.ITEMS else []

    def _named(self, query: str) -> list[dict[str, Any]]:
        return [r for key, r in self.requests.items() if query.endswith(f"={key}")]

    def _sc_request(self, query: str) -> list[dict[str, Any]]:
        if query == "opened_by=me":
            return list(self.requests.values())
        return self._named(query)

    def _sc_req_item(self, query: str) -> list[dict[str, Any]]:
        return [
            {**row, "sys_id": f"item-{row['sys_id']}"} for row in self._named(query)
        ]

    def _sc_item_option_mtom(self, query: str) -> list[dict[str, Any]]:
        return [
            {
                "sc_item_option.item_option_new.name": name,
                "sc_item_option.value": value,
            }
            for row in self._named(query)
            for name, value in row["kept"].items()
        ]

    def _sys_flow_context(self, query: str) -> list[dict[str, Any]]:
        sources = re.search(r"source_record(?:=|IN)([^^]+)", query)[1].split(",")
        states = re.search(r"\^stateIN(.+)", query)[1].split(",")
        found = [
            {"sys_id": f"flow-{key}", "name": "flow", "state": state}
            for key, state in self.flows.items()
            if key in sources and state in states
        ]
        for key, state in self.flows.items():
            if state == "QUEUED":
                self.flows[key] = "ERROR" if self.bug == "flow fails" else "WAITING"
        return found

    def _of(self, request: str) -> list[str]:
        return [key for key in self.flows if key in (request, f"item-{request}")]

    def _running(self, request: str) -> str:
        live = {self.flows[key] for key in self._of(request)} - {"COMPLETE", "ERROR"}
        return ",".join(sorted(live)) or "no flow"

    def update_record(
        self, table_name: str, sys_id: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        assert (table_name, data) == ("sc_request", {"approval": "rejected"})
        self.log.append(f"reject while {self._running(sys_id)}")
        first = self.log.count(self.log[-1]) == 1
        if self.bug == "rejection fails" or (
            self.bug == "first rejection fails" and first
        ):
            raise ToolError("Request timed out")
        if self.bug != "flow never ends":
            for key in self._of(sys_id):
                if self.flows[key] in ("QUEUED", "WAITING"):
                    self.flows[key] = "CANCELLED"
        return {}

    def delete_record(self, table_name: str, sys_id: str) -> dict[str, Any]:
        self.log.append(f"delete while {self._running(sys_id)}")
        del self.requests[sys_id]
        return {}


async def run_orders(
    smoke: ModuleType, monkeypatch: pytest.MonkeyPatch, bug: str = ""
) -> tuple[Orders, list[bool]]:
    server = Orders(bug)
    monkeypatch.setattr(smoke, "Client", lambda _transport: server)
    results: list[bool] = []
    await smoke.section_g(results)
    return server, results


async def test_each_order_is_rejected_once_its_flow_waits_then_deleted(
    smoke: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, results = await run_orders(smoke, monkeypatch)
    assert all(results)
    ends = ["reject while WAITING", "delete while CANCELLED"]
    assert server.log == ["order phone", *ends, "order adapter", *ends]


@pytest.mark.parametrize(
    ("bug", "failed"),
    [
        (
            "requested for is lost",
            [
                "order USB-C power adapter: one request, one item, for the other user",
                "order USB-C power adapter: answers and defaults stored",
            ],
        ),
        (
            "takes anything",
            [
                "order refused: a missing answer",
                "order refused: an unknown question",
                "order refused: an unknown choice",
            ],
        ),
        (
            "flow fails",
            [
                "order Apple iPhone 13: its flow waits for an approval",
                "order USB-C power adapter: its flow waits for an approval",
            ],
        ),
        (
            "no flow",
            [
                "order Apple iPhone 13: its flow waits for an approval",
                "order USB-C power adapter: its flow waits for an approval",
            ],
        ),
        (
            "flow never ends",
            [
                "order Apple iPhone 13: deleted, no flow left running",
                "order USB-C power adapter: deleted, no flow left running",
            ],
        ),
    ],
)
async def test_a_wrong_order_fails_its_check_and_is_still_deleted(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bug: str,
    failed: list[str],
) -> None:
    server, results = await run_orders(smoke, monkeypatch, bug)
    lines = [
        line.removeprefix("FAIL ").split("  [")[0]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("FAIL ")
    ]
    assert lines == failed
    assert results.count(False) == len(failed)
    assert server.requests == {}


async def test_without_the_demo_items_nothing_is_ordered(
    smoke: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Orders, "ITEMS", {})
    server, results = await run_orders(smoke, monkeypatch)
    assert results == [False]
    assert server.log == []


async def test_a_rejection_that_fails_once_is_sent_again(
    smoke: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, results = await run_orders(smoke, monkeypatch, "first rejection fails")
    assert all(results)
    assert "WAITING" not in server.flows.values()


async def test_an_order_that_cannot_be_rejected_stays_and_is_named(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server, _ = await run_orders(smoke, monkeypatch, "rejection fails")
    out = capsys.readouterr().out
    assert len(server.requests) == 2
    assert out.count("NOT cleaned up") == 2
    assert "FAIL orders: no request left behind" in out


@pytest.mark.parametrize(
    ("late", "said"), [(0, "[req0]"), (3, "[req0]"), (99, "[none seen yet]")]
)
async def test_an_order_whose_answer_is_lost_is_named(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    late: int,
    said: str,
) -> None:
    looks = iter(range(1000))
    rows = Orders._sc_request

    def arrives_late(self: Orders, query: str) -> list[dict[str, Any]]:
        return rows(self, query) if self.requests and next(looks) >= late else []

    monkeypatch.setattr(Orders, "_sc_request", arrives_late)
    with pytest.raises(ToolError, match="timed out"):
        await run_orders(smoke, monkeypatch, "answer is lost")
    out = capsys.readouterr().out
    assert f"INFO requests NOT cleaned up: look for those opened by me  {said}" in out


async def test_a_dead_server_does_not_hide_the_first_error(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def gone(self: Orders, _query: str) -> list[dict[str, Any]]:
        if self.requests:
            raise RuntimeError("Connection closed")
        return []

    monkeypatch.setattr(Orders, "_sc_request", gone)
    with pytest.raises(ToolError, match="timed out"):
        await run_orders(smoke, monkeypatch, "answer is lost")
    assert "NOT cleaned up" in capsys.readouterr().out


async def test_an_interrupted_wait_still_rejects_before_it_deletes(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    until, calls = smoke._until, iter(range(100))

    async def interrupted(check: Any, *args: Any) -> bool:
        if next(calls) == 1:  # the wait at the start of the first cleanup
            raise KeyboardInterrupt
        return await until(check, *args)

    monkeypatch.setattr(smoke, "_until", interrupted)
    server = Orders()
    monkeypatch.setattr(smoke, "Client", lambda _transport: server)
    with pytest.raises(KeyboardInterrupt):
        await smoke.section_g([])
    assert server.log[-2:] == ["reject while WAITING", "delete while CANCELLED"]
    assert "NOT cleaned up" in capsys.readouterr().out


async def test_a_wrongly_accepted_order_that_stays_is_named(
    smoke: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(Orders, "update_record", Mock(side_effect=ToolError("no")))
    await run_orders(smoke, monkeypatch, "takes anything")
    assert capsys.readouterr().out.count("NOT cleaned up") == 5
