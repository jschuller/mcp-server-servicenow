"""Log one arm of a StarShell (ServiceNow WorkArena) run to MLflow as one evaluation run.

StarShell (github.com/ServiceNow/StarShell) writes one folder per invocation,
``<timestamp>_<agent>_<model>_<domain>_<label>/``, holding ``summary.json`` and one
``<task_id>/`` folder per task with ``outcome.json`` and ``trace.json``. This script reads
the folders of one arm (``--include`` picks them by name, for example ``*_filter`` and
``*_sort``) and writes one run into the experiment ``mcp-servicenow-evals``, following the
homelab MLflow standard (rules E, J, V and W), next to scripts/log_evals_to_mlflow.py:

- the run is named ``starshell <name>`` and tagged with the project, the job name
  (``starshell``), the source (commit, script, ``LOCAL``), the user and ``starshell.results``
  (the ``--name``, which makes a second logging of the same arm a no-op);
- the task set is a dataset input: task ids and a digest of them (no goal text);
- metrics: tasks, tasks_passed, pass_rate, per task type ``<type>.pass_rate``, input and
  output tokens, tool calls, ``truncated_tasks`` (tasks where the harness cut a tool result),
  ``duration_s`` (the agents' own time, summed) and ``ok`` (1 when every task has a score);
- per-task results (id, score, tool calls, tokens, cut results) are the artifact
  ``starshell/tasks.json``. Goals, answers and transcripts are never logged.

MLflow is reached only through the environment:

    MLFLOW_TRACKING_URI=http://127.0.0.1:5001 MLFLOW_TRACKING_USERNAME=homelab-service \\
      with-secrets MLFLOW_TRACKING_PASSWORD=svc/observability/mlflow-service-password -- \\
      uv run --frozen --isolated --group mlflow python scripts/log_starshell_to_mlflow.py \\
        <arm folder> --name 2026-12-16-wa-l1-run1-mcp-ours --server 0.9.3 \\
        --include '*_filter' --include '*_sort'

``--dry-run`` prints what would be logged and contacts nothing. Exit codes: 0 logged or
already logged, 1 MLflow failed, 2 bad input.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPTS = Path(__file__).resolve().parent


def _load_base() -> Any:
    """scripts/log_evals_to_mlflow.py: the experiment, its tags and the MLflow client."""
    spec = importlib.util.spec_from_file_location(
        "log_evals_to_mlflow", SCRIPTS / "log_evals_to_mlflow.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


base = _load_base()

JOB = "starshell"
SOURCE_NAME = "scripts/log_starshell_to_mlflow.py"
RESULTS_TAG = "starshell.results"
DATASET_NAME = "starshell-tasks"
TASKS_ARTIFACT = "starshell/tasks.json"
# Cut marker StarShell appends when a tool result passes its character limit.
TRUNCATION_MARKER = "OUTPUT TRUNCATED"
# The --name goes into a search filter: nothing that could close the quoted value.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
METRIC_RE = re.compile(r"[^a-z0-9_]+")


class InputError(Exception):
    """An arm folder that can't be read or holds no StarShell task results."""


@dataclass
class Plan:
    name: str
    run_name: str
    tags: Dict[str, str]
    params: Dict[str, str]
    metrics: Dict[str, float]
    dataset: Dict[str, Any]
    tasks: List[Dict[str, Any]] = field(default_factory=list)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _metric_name(text: str) -> str:
    return METRIC_RE.sub("_", text.lower()).strip("_") or "task"


def run_folders(arm_dir: Path, include: List[str]) -> List[Path]:
    """The arm's StarShell run folders whose names match any --include pattern (all by default)."""
    if not arm_dir.is_dir():
        raise InputError(f"{arm_dir}: no such folder")
    patterns = include or ["*"]
    found = sorted(
        p
        for p in arm_dir.iterdir()
        if p.is_dir()
        and (p / "summary.json").is_file()
        and any(fnmatch.fnmatch(p.name, pat) for pat in patterns)
    )
    if not found:
        raise InputError(
            f"{arm_dir}: no run folder with a summary.json matches {patterns}"
        )
    return found


def read_tasks(folders: List[Path]) -> List[Dict[str, Any]]:
    """One record per task: id, type, score, calls, tokens and cut results; no goal or answer."""
    tasks: Dict[str, Dict[str, Any]] = {}
    for folder in folders:
        for outcome in sorted(folder.glob("*/outcome.json")):
            try:
                data = json.loads(outcome.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InputError(f"{outcome}: {exc}") from exc
            task_id = str(data.get("task_id") or outcome.parent.name)
            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            trace = outcome.parent / "trace.json"
            text = (
                trace.read_text(encoding="utf-8", errors="replace")
                if trace.is_file()
                else ""
            )
            tasks[task_id] = {
                "task_id": task_id,
                "task_name": str(data.get("task_name") or task_id.rsplit(".", 1)[0]),
                "folder": folder.name,
                "score": _number(data.get("score")),
                "tool_calls": _number(data.get("num_tool_calls")),
                "input_tokens": _number(usage.get("input_tokens")),
                "output_tokens": _number(usage.get("output_tokens")),
                "agent_time_s": _number(data.get("agent_time_s")),
                "truncated_results": text.count(TRUNCATION_MARKER),
            }
    if not tasks:
        raise InputError("no task outcome.json under the selected run folders")
    return [tasks[k] for k in sorted(tasks)]


def _sum(tasks: List[Dict[str, Any]], key: str) -> float:
    return float(sum(t[key] for t in tasks if t[key] is not None))


def task_set(tasks: List[Dict[str, Any]]) -> Dict[str, Any]:
    ids = [t["task_id"] for t in tasks]
    digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:16]
    return {
        "name": DATASET_NAME,
        "digest": digest,
        "source_type": "local",
        "source": json.dumps({"uri": "starshell/results"}),
        "schema": json.dumps(
            {
                "mlflow_colspec": [
                    {"type": "string", "name": "task_id", "required": True},
                    {"type": "string", "name": "task_name", "required": True},
                ]
            }
        ),
        "profile": json.dumps({"num_rows": len(ids), "tasks": ids}),
        "context": "eval",
    }


def build_plan(
    name: str,
    folders: List[Path],
    tasks: List[Dict[str, Any]],
    params_in: Dict[str, Optional[str]],
    commit: str,
    user: str,
) -> Plan:
    scored = [t for t in tasks if t["score"] is not None]
    passed = [t for t in scored if t["score"] >= 1]
    metrics: Dict[str, float] = {
        "tasks": float(len(tasks)),
        "tasks_passed": float(len(passed)),
        "pass_rate": len(passed) / len(tasks),
        "input_tokens": _sum(tasks, "input_tokens"),
        "output_tokens": _sum(tasks, "output_tokens"),
        "tool_calls": _sum(tasks, "tool_calls"),
        "truncated_tasks": float(sum(1 for t in tasks if t["truncated_results"])),
        "duration_s": round(_sum(tasks, "agent_time_s"), 3),
        "ok": 1.0 if len(scored) == len(tasks) else 0.0,
    }
    for task_name in sorted({t["task_name"] for t in tasks}):
        group = [t for t in tasks if t["task_name"] == task_name]
        short = task_name.rsplit(".", 1)[-1]
        metrics[f"{_metric_name(short)}.pass_rate"] = sum(
            1 for t in group if (t["score"] or 0) >= 1
        ) / len(group)

    summaries = []
    for folder in folders:
        try:
            summaries.append(
                json.loads((folder / "summary.json").read_text(encoding="utf-8"))
            )
        except (OSError, ValueError):
            continue
    models = sorted({str(s.get("model_id")) for s in summaries if s.get("model_id")})
    agents = sorted(
        {str(s.get("agent_type")) for s in summaries if s.get("agent_type")}
    )
    candidates: Dict[str, Optional[str]] = {
        "model": ", ".join(models) or None,
        "agent_type": ", ".join(agents) or None,
        "run_folders": ", ".join(f.name for f in folders),
        **params_in,
    }
    params = {k: str(v)[:500] for k, v in candidates.items() if v}
    tags = {
        "homelab.project": base.PROJECT,
        "homelab.job.name": JOB,
        "mlflow.source.git.commit": commit,
        "mlflow.source.name": SOURCE_NAME,
        "mlflow.source.type": "LOCAL",
        "mlflow.user": user,
        RESULTS_TAG: name,
    }
    return Plan(
        name=name,
        run_name=f"{JOB} {name}",
        tags=tags,
        params=params,
        metrics=metrics,
        dataset=task_set(tasks),
        tasks=tasks,
    )


def find_logged(client: Any, experiment_id: str, name: str) -> Optional[str]:
    runs = client.search_runs(
        [experiment_id],
        filter_string=f"tags.`{RESULTS_TAG}` = '{name}' and attributes.status = 'FINISHED'",
        max_results=1,
    )
    return runs[0].info.run_id if runs else None


def write_run(client: Any, plan: Plan, entities: Any = None) -> Optional[str]:
    """Write the plan as one run; return its id, or None when this --name was logged before."""
    if not NAME_RE.match(plan.name):
        raise ValueError(f"{plan.name}: not a valid run name")
    ent = entities if entities is not None else base._entities()
    experiment_id = base.ensure_experiment(client)
    note = base.EXPERIMENT_TAGS["mlflow.note.content"]
    current = (
        getattr(client.get_experiment_by_name(base.EXPERIMENT), "tags", None) or {}
    )
    if SOURCE_NAME not in current.get("mlflow.note.content", ""):
        # An experiment made before this writer: its description gains the StarShell runs.
        client.set_experiment_tag(experiment_id, "mlflow.note.content", note)
    if find_logged(client, experiment_id, plan.name):
        return None
    now = int(time.time() * 1000)
    run_id = client.create_run(
        experiment_id, start_time=now, tags=plan.tags, run_name=plan.run_name
    ).info.run_id
    try:
        client.log_batch(
            run_id,
            metrics=[ent.Metric(k, v, now, 0) for k, v in plan.metrics.items()],
            params=[ent.Param(k, v) for k, v in plan.params.items()],
        )
        d = plan.dataset
        client.log_inputs(
            run_id,
            datasets=[
                ent.DatasetInput(
                    dataset=ent.Dataset(
                        name=d["name"],
                        digest=d["digest"],
                        source_type=d["source_type"],
                        source=d["source"],
                        schema=d["schema"],
                        profile=d["profile"],
                    ),
                    tags=[ent.InputTag("mlflow.data.context", d["context"])],
                )
            ],
        )
        client.log_dict(
            run_id, {"name": plan.name, "tasks": plan.tasks}, TASKS_ARTIFACT
        )
    except Exception:
        try:
            client.set_terminated(run_id, "FAILED")
        except Exception:
            pass
        raise
    client.set_terminated(run_id, "FINISHED")
    return str(run_id)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"Log one arm of a StarShell run to the MLflow experiment {base.EXPERIMENT}."
    )
    parser.add_argument("arm_dir", type=Path, help="the arm's StarShell results folder")
    parser.add_argument(
        "--name",
        required=True,
        help="the run's key, e.g. 2026-12-16-wa-l1-run1-mcp-ours",
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        help="run folder name pattern (repeatable)",
    )
    parser.add_argument(
        "--server", help="the server build under test, e.g. 0.9.3 or a commit"
    )
    parser.add_argument("--harness", help="the StarShell commit")
    parser.add_argument(
        "--note", help="one line on what differs in this run (identity, arm)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be logged; contact nothing",
    )
    args = parser.parse_args(argv)

    if not NAME_RE.match(args.name):
        print(
            f"error: --name {args.name!r}: letters, digits, '.', '_' and '-' only",
            file=sys.stderr,
        )
        return 2
    try:
        folders = run_folders(args.arm_dir, args.include)
        tasks = read_tasks(folders)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    user = os.environ.get("MLFLOW_TRACKING_USERNAME") or base.DEFAULT_USER
    params = {"server": args.server, "harness": args.harness, "note": args.note}
    plan = build_plan(args.name, folders, tasks, params, base.git_commit(), user)

    if args.dry_run:
        print(
            json.dumps(
                {
                    "experiment": base.EXPERIMENT,
                    "run_name": plan.run_name,
                    "tags": plan.tags,
                    "params": plan.params,
                    "metrics": plan.metrics,
                    "dataset": {k: plan.dataset[k] for k in ("name", "digest")},
                },
                indent=2,
            )
        )
        return 0

    if not os.environ.get("MLFLOW_TRACKING_URI"):
        print("error: MLFLOW_TRACKING_URI is not set", file=sys.stderr)
        return 2
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "10")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "2")
    try:
        run_id = write_run(base.make_client(), plan)
    except (
        Exception
    ) as exc:  # the logger's only job is logging: report and exit non-zero
        print(
            f"error: mlflow logging failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    if run_id is None:
        print(f"skip: {plan.name} is already logged in {base.EXPERIMENT}")
    else:
        print(f"logged {plan.name} to {base.EXPERIMENT} as run {run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
