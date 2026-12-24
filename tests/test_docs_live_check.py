"""docs_change_report.py --live and --recite, with a stand-in for the harvester's harvest.py."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "docs_change_report.py"
FOLDER = "markdown/platform/cmdb"

# The functions docs_live_check.py uses, answering from site.json next to it.
HARVESTER = """
import json, pathlib, re
API_BASE, DELAY = "https://example.invalid", 0
SITE = json.loads((pathlib.Path(__file__).parent / "site.json").read_text())
def _retry(fetch): return fetch()
def _html(url): return SITE[url.split("/")[-2]]
def html_to_md(html): return re.sub(r"</?[a-z][^<>]*>", "", html).replace("&lt;", "<")
def fetch_toc(map_id):
    return [{"children": [
        {"contentId": name, "prettyUrl": f"/r/platform/cmdb/{name}.html"} for name in SITE]}]
def _get(url):
    meta = {"ft:locale": "en-US", "family": "brazil", "ft:prettyUrl": "platform",
            "ft:lastEdition": "2026-12-22"}
    return [{"id": "MAP", "title": "Platform",
             "metadata": [{"key": k, "values": [v]} for k, v in meta.items()]}]
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def clone_page(body: str, extra: str = "") -> str:
    return f'---\ntitle: T\nlast_updated: "2026-11-19"\n{extra}---\n\n{body}\n'


def live_page(body: str, updated: str = "November 19, 2026") -> str:
    return (
        "<div>Release version: Brazil</div><div> Updated <span>"
        + updated
        + "</span></div>"
        '2 minutes to read<details class="ai-summary-container">wrong_name 999</details>'
        + body
    )


@pytest.fixture
def run(tmp_path: Path):
    def _run(before: dict, after: dict, site: dict, *flags: str):
        docs = tmp_path / "docs"
        folder = docs / FOLDER
        folder.mkdir(parents=True)
        git(tmp_path, "init", "-q", "-b", "brazil", str(docs))
        git(docs, "config", "user.email", "t@example.com")
        git(docs, "config", "user.name", "t")
        commits = []
        for pages in (before, after):
            for old in folder.glob("*.md"):
                old.unlink()
            for name, text in pages.items():
                (folder / f"{name}.md").write_text(text)
            git(docs, "add", "-A")
            git(docs, "commit", "-q", "--allow-empty", "-m", "x")
            commits.append(git(docs, "rev-parse", "--short=12", "HEAD"))
        harvest = tmp_path / "harvest.py"
        harvest.write_text(HARVESTER)
        (tmp_path / "site.json").write_text(json.dumps(site))
        skill = tmp_path / "s.md"
        url = "https://github.com/ServiceNow/ServiceNowDocs/blob"
        skill.write_text(
            "".join(f"[s]({url}/{commits[0]}/{FOLDER}/{n}.md)\n" for n in before)
        )
        flags = tuple(str(harvest) if f == "HARVEST" else f for f in flags)
        out = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(skill),
                "--docs-clone",
                str(docs),
                *flags,
            ],
            capture_output=True,
            text=True,
        )
        return out, skill.read_text(), commits

    return _run


def test_same_values_pass_and_the_ai_summary_is_ignored(run) -> None:
    pages = {
        "a": clone_page(
            "Default is 40,60 for gen\\_ai.limit. If x < 10 use task\\_sla."
        )
    }
    site = {
        "a": live_page(
            "<p>Default is 40,60 for gen_ai.limit. If x &lt; 10 use task_sla.</p>"
        )
    }
    out, _, _ = run(pages, pages, site, "--live", "HARVEST")
    assert out.returncode == 0, out.stderr
    assert "1 cited pages state the same values and date" in out.stdout
    assert "wrong_name" not in out.stdout and "Values or date differ" not in out.stdout


def test_a_different_value_or_date_is_flagged(run) -> None:
    pages = {"a": clone_page("Healthy from 80%."), "b": clone_page("Same 15.")}
    site = {
        "a": live_page("Healthy from 60%."),
        "b": live_page("Same 15.", "December 1, 2026"),
    }
    out, _, _ = run(pages, pages, site, "--live", "HARVEST")
    assert "0 cited pages state the same values" in out.stdout
    assert f"| {FOLDER}/a.md | 2026-11-19 | 2026-11-19 | 80 | 60 |" in out.stdout
    assert f"| {FOLDER}/b.md | 2026-11-19 | 2026-12-01 | - | - |" in out.stdout


def test_a_page_missing_from_the_site_is_flagged(run) -> None:
    pages = {"a": clone_page("One."), "secret": clone_page("Two.")}
    out, _, _ = run(pages, pages, {"a": live_page("One.")}, "--live", "HARVEST")
    withdrawn = out.stdout.split("possibly withdrawn")[1]
    assert f"- {FOLDER}/secret.md" in withdrawn and "a.md" not in withdrawn


def test_a_page_only_the_site_has_gets_a_harvest_command(run) -> None:
    before = {"a": clone_page("One."), "b": clone_page("Two.")}
    after = {"a": before["a"]}
    site = {"a": live_page("One."), "b": live_page("Two.")}
    out, _, _ = run(before, after, site, "--live", "HARVEST")
    assert out.returncode == 1
    assert "--map-id 'MAP' --subtree 'b' -o PAGE.md" in out.stdout


def test_recite_touches_only_pages_with_the_same_text(run) -> None:
    before = {"meta": clone_page("Same."), "text": clone_page("Old.")}
    after = {"meta": clone_page("Same.", "area: x\n"), "text": clone_page("New.")}
    out, skill, (old, new) = run(before, after, {}, "--recite")
    assert out.returncode == 0, out.stderr
    assert f"/{new}/{FOLDER}/meta.md" in skill
    assert f"/{old}/{FOLDER}/text.md" in skill
