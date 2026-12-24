"""scripts/docs_change_report.py against a tiny local docs repository."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "docs_change_report.py"
FOLDER = "markdown/cmdb"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def page(title: str, body: str, extra: str = "") -> str:
    return f"---\ntitle: {title}\n{extra}---\n\n# {title}\n\n{body}\n"


@pytest.fixture
def docs(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "docs"
    folder = repo / FOLDER
    folder.mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "brazil", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (folder / "bands.md").write_text(page("Bands", "Healthy from 80%."))
    (folder / "meta.md").write_text(page("Meta", "See [x](https://old/x.md)  now."))
    (folder / "stable.md").write_text(page("Stable", "Same."))
    (folder / "na-governance.md").write_text(
        page(
            "Property settings for Otto for CMDB",
            "Set gen_ai.score_thresholds, gen_ai.evaluation_period and gen_ai.classes_limit.",
        )
    )
    (folder / "moved.md").write_text(page("Moved", "Here."))
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "1")
    first = git(repo, "rev-parse", "HEAD")
    (folder / "bands.md").write_text(page("Bands", "Healthy from 60%."))
    (folder / "meta.md").write_text(
        page("Meta", "See [x](https://new/x.md) now.", "solution_area: Data\n")
    )
    (folder / "na-governance.md").unlink()
    (folder / "otto-governance.md").write_text(
        page(
            "Agentic workflow properties",
            "Defaults of gen_ai.score_thresholds, gen_ai.evaluation_period, gen_ai.classes_limit.",
        )
    )
    # Closest by title, as every page of a real folder shares the product's words.
    for name in ("install", "activation", "search"):
        (folder / f"otto-{name}.md").write_text(
            page(f"{name} settings for Otto for CMDB", "Set up Otto for CMDB.")
        )
    (folder / "moved.md").unlink()
    (repo / "markdown" / "other").mkdir()
    (repo / "markdown" / "other" / "moved.md").write_text(page("Moved", "Here."))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "2")
    return repo, first


def run(tmp_path: Path, docs, *names: str, output: Path | None = None):
    repo, first = docs
    skill = tmp_path / "s.md"
    skill.write_text(
        "".join(
            f"[source](https://github.com/ServiceNow/ServiceNowDocs/blob/{first[:12]}/{FOLDER}/{n}.md)\n"
            for n in names
        )
    )
    extra = ["-o", str(output)] if output else []
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--docs-clone", str(repo), *extra, str(skill)],
        capture_output=True,
        text=True,
    )


def section(report: str, heading: str) -> str:
    return report.split(f"## {heading}", 1)[1].split("\n## ", 1)[0]


def test_text_change_is_told_apart_from_metadata(tmp_path: Path, docs) -> None:
    out = run(tmp_path, docs, "bands", "meta", "stable")
    assert out.returncode == 0, out.stderr
    assert (
        "0 gone, 1 with changed text, 1 with the same text, 1 unchanged" in out.stdout
    )
    changed = section(out.stdout, "Text changed")
    assert "-Healthy from 80%." in changed and "+Healthy from 60%." in changed
    assert "meta.md" not in changed
    assert "meta.md" in section(out.stdout, "Same text")


def test_gone_page_names_its_likely_replacement_first(tmp_path: Path, docs) -> None:
    out = run(tmp_path, docs, "na-governance")
    assert out.returncode == 1
    gone = section(out.stdout, "Gone")
    assert gone.split("Likely replacements:\n")[1].startswith(
        f"- {FOLDER}/otto-governance.md"
    )


def test_moved_page_is_found_by_file_name(tmp_path: Path, docs) -> None:
    out = run(tmp_path, docs, "moved")
    assert out.returncode == 1
    assert "- markdown/other/moved.md" in section(out.stdout, "Gone")


def test_a_page_cited_twice_is_one_entry(tmp_path: Path, docs) -> None:
    out = run(tmp_path, docs, "bands", "bands")
    assert out.stdout.count(f"### {FOLDER}/bands.md") == 1
    assert "s.md:1" in out.stdout and "s.md:2" in out.stdout


def test_output_inside_the_repository_is_refused(tmp_path: Path, docs) -> None:
    target = REPO / "docs" / "change-report.md"
    out = run(tmp_path, docs, "bands", output=target)
    assert out.returncode == 2
    assert not target.exists()
