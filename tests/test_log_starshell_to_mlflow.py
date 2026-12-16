"""scripts/log_starshell_to_mlflow.py: one StarShell arm, one MLflow run, offline with a fake client."""

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


logger = _load("log_starshell_to_mlflow")
FILTER_RE = re.compile(
    r"^tags\.`starshell\.results` = '([^']+)' and attributes\.status = 'FINISHED'$"
)
ENTITIES = SimpleNamespace(
    Metric=lambda key, value, ts, step: SimpleNamespace(key=key, value=value),
    Param=lambda key, value: SimpleNamespace(key=key, value=value),
    Dataset=lambda **kw: SimpleNamespace(**kw),
    DatasetInput=lambda dataset, tags: SimpleNamespace(dataset=dataset, tags=tags),
    InputTag=lambda key, value: (key, value),
)


class FakeClient:
    def __init__(
        self, fail_on: Optional[str] = None, note: Optional[str] = None
    ) -> None:
        self.experiments: Dict[str, SimpleNamespace] = {}
        if note is not None:
            self.experiments["mcp-servicenow-evals"] = SimpleNamespace(
                experiment_id="1",
                tags={"mlflow.note.content": note},
                lifecycle_stage="active",
            )
        self.runs: List[Dict[str, Any]] = []
        self.fail_on = fail_on

    def get_experiment_by_name(self, name: str) -> Optional[SimpleNamespace]:
        return self.experiments.get(name)

    def create_experiment(self, name: str, tags: Dict[str, str]) -> str:
        self.experiments[name] = SimpleNamespace(
            experiment_id="1", tags=dict(tags), lifecycle_stage="active"
        )
        return "1"

    def set_experiment_tag(self, experiment_id: str, key: str, value: str) -> None:
        for exp in self.experiments.values():
            exp.tags[key] = value

    def search_runs(self, ids: List[str], filter_string: str, max_results: int) -> Any:
        match = FILTER_RE.match(filter_string)
        assert match, filter_string
        return [
            SimpleNamespace(info=SimpleNamespace(run_id=r["id"]))
            for r in self.runs
            if r["tags"].get("starshell.results") == match.group(1)
            and r["status"] == "FINISHED"
        ][:max_results]

    def create_run(
        self, experiment_id: str, start_time: int, tags: Any, run_name: str
    ) -> Any:
        run = {"id": f"run{len(self.runs) + 1}", "tags": dict(tags), "run_name": run_name,
               "status": "RUNNING", "metrics": {}, "params": {}, "inputs": [], "artifacts": {}}  # fmt: skip
        self.runs.append(run)
        return SimpleNamespace(info=SimpleNamespace(run_id=run["id"]))

    def _run(self, run_id: str) -> Dict[str, Any]:
        return next(r for r in self.runs if r["id"] == run_id)

    def log_batch(self, run_id: str, metrics: Any, params: Any) -> None:
        if self.fail_on == "log_batch":
            raise RuntimeError("log_batch failed")
        self._run(run_id)["metrics"].update({m.key: m.value for m in metrics})
        self._run(run_id)["params"].update({p.key: p.value for p in params})

    def log_inputs(self, run_id: str, datasets: Any) -> None:
        self._run(run_id)["inputs"].extend(datasets)

    def log_dict(
        self, run_id: str, dictionary: Dict[str, Any], artifact_file: str
    ) -> None:
        self._run(run_id)["artifacts"][artifact_file] = dictionary

    def set_terminated(self, run_id: str, status: str) -> None:
        self._run(run_id)["status"] = status


def _task(folder: Path, name: str, seed: int, score: Any, cut: int = 0) -> None:
    task_id = f"workarena.servicenow.{name}.{seed}"
    d = folder / task_id
    d.mkdir(parents=True)
    (d / "outcome.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "task_name": f"workarena.servicenow.{name}",
                "score": score,
                "num_tool_calls": 3,
                "agent_time_s": 10.5,
                "goal": "SECRET GOAL TEXT",
                "last_agent_message": "SECRET ANSWER",
                "usage": {"input_tokens": 1000, "output_tokens": 50},
            }
        )  # fmt: skip
    )
    (d / "trace.json").write_text(json.dumps(["x" + " OUTPUT TRUNCATED" * cut]))


def _arm(tmp_path: Path) -> Path:
    arm = tmp_path / "mcp-ours"
    for label, tasks in (
        (
            "filter",
            [("filter-incident-list", 1, 1.0, 0), ("filter-incident-list", 2, 0.0, 2)],
        ),
        ("sort", [("sort-user-list", 3, 1.0, 1)]),
        ("all-menu", [("all-menu", 4, 1.0, 0)]),
    ):
        folder = arm / f"20261216_190000_mcp_claude-sonnet-5-5_servicenow_{label}"
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(
            json.dumps({"agent_type": "mcp", "model_id": "anthropic/claude-sonnet-5-5"})
        )
        for name, seed, score, cut in tasks:
            _task(folder, name, seed, score, cut)
    return arm


def _plan(tmp_path: Path) -> Any:
    folders = logger.run_folders(_arm(tmp_path), ["*_filter", "*_sort"])
    tasks = logger.read_tasks(folders)
    return logger.build_plan(
        "2026-12-16-wa-l1-run1-mcp-ours", folders, tasks,
        {"server": "0.9.3", "harness": None, "note": None}, "abc123", "homelab-service",
    )  # fmt: skip


def test_plan_counts_the_selected_folders_only(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    m = plan.metrics
    assert m["tasks"] == 3 and m["tasks_passed"] == 2
    assert m["pass_rate"] == pytest.approx(2 / 3)
    assert m["filter_incident_list.pass_rate"] == 0.5
    assert m["sort_user_list.pass_rate"] == 1.0
    assert "all_menu.pass_rate" not in m
    assert m["truncated_tasks"] == 2
    assert m["input_tokens"] == 3000 and m["tool_calls"] == 9
    assert m["duration_s"] == 31.5 and m["ok"] == 1.0
    assert plan.params["model"] == "anthropic/claude-sonnet-5-5"
    assert plan.params["server"] == "0.9.3" and "harness" not in plan.params
    assert plan.tags["homelab.job.name"] == "starshell"
    assert plan.tags["starshell.results"] == "2026-12-16-wa-l1-run1-mcp-ours"
    assert plan.run_name == "starshell 2026-12-16-wa-l1-run1-mcp-ours"


def test_plan_never_carries_goals_or_answers(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    dumped = json.dumps([plan.tasks, plan.params, plan.dataset, plan.tags])
    assert "SECRET" not in dumped


def test_a_task_without_a_score_is_not_ok(tmp_path: Path) -> None:
    arm = _arm(tmp_path)
    folder = next(arm.glob("*_sort"))
    _task(folder, "sort-user-list", 9, None)
    tasks = logger.read_tasks(logger.run_folders(arm, ["*_sort"]))
    plan = logger.build_plan("x", [folder], tasks, {}, "c", "u")
    assert plan.metrics["ok"] == 0.0


def test_write_run_logs_once_per_name(tmp_path: Path) -> None:
    client = FakeClient()
    plan = _plan(tmp_path)
    assert logger.write_run(client, plan, ENTITIES) == "run1"
    assert logger.write_run(client, plan, ENTITIES) is None
    (run,) = client.runs
    assert run["status"] == "FINISHED" and run["metrics"] == plan.metrics
    assert run["inputs"][0].dataset.name == "starshell-tasks"
    assert len(run["artifacts"]["starshell/tasks.json"]["tasks"]) == 3
    note = client.experiments["mcp-servicenow-evals"].tags["mlflow.note.content"]
    assert "scripts/log_starshell_to_mlflow.py" in note


def test_an_older_experiment_description_gains_the_starshell_runs(
    tmp_path: Path,
) -> None:
    client = FakeClient(note="Skill evaluations, by scripts/log_evals_to_mlflow.py.")
    logger.write_run(client, _plan(tmp_path), ENTITIES)
    note = client.experiments["mcp-servicenow-evals"].tags["mlflow.note.content"]
    assert "scripts/log_starshell_to_mlflow.py" in note


def test_a_failed_write_marks_the_run_failed(tmp_path: Path) -> None:
    client = FakeClient(fail_on="log_batch")
    with pytest.raises(RuntimeError):
        logger.write_run(client, _plan(tmp_path), ENTITIES)
    assert client.runs[0]["status"] == "FAILED"


def test_main_dry_run_and_bad_input(tmp_path: Path, capsys: Any) -> None:
    arm = _arm(tmp_path)
    assert (
        logger.main([str(arm), "--name", "n1", "--include", "*_sort", "--dry-run"]) == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["metrics"]["tasks"] == 1
    assert logger.main([str(arm), "--name", "bad'name", "--dry-run"]) == 2
    assert logger.main([str(tmp_path / "none"), "--name", "n2", "--dry-run"]) == 2
