#!/usr/bin/env python3
"""Report what changed in the ServiceNow docs pages that the skills cite (maintainer tooling).

``actions/validate-skills/check_citations.py`` says that a cited page changed or is gone. This
report says whether that matters, one entry per page:

- Gone: the page left its release branch. Lists the likely replacements.
- Text changed: the words differ from the cited commit. Shows the diff, largest first.
- Same text: only front matter, link targets or spacing differ. Re-cite without reading.

    docs_change_report.py --docs-clone DIR [--fetch] [--live HARVEST_PY] [--recite] [-o FILE] [PATH ...]

--live also checks the live docs site through the sn-docs-harvester skill's ``harvest.py``: whether
the clone is as fresh as the site, whether either lacks a page, and whether they state different
values. It sends one request per cited page, so it is for a maintainer's run, never for CI.
--recite rewrites the citations of the "same text" pages to the current commit, and nothing else.

PATH defaults to the shipped skills and the examples. The clone may be blobless: the pages needed
are fetched on demand. The report quotes ServiceNow's text, which is proprietary since 2026-12-10:
write it outside this repository and do not publish it. Exit code 1 when a cited page is gone.
"""

from __future__ import annotations

import argparse
import difflib
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "actions" / "validate-skills"), str(REPO / "scripts")]

import docs_live_check  # noqa: E402
from check_citations import citations, git, head_ref  # noqa: E402

DEFAULT_PATHS = [REPO / "src" / "servicenow_mcp" / "skills", REPO / "examples"]
MAX_DIFF_LINES = 60
MAX_CANDIDATES = 5


@dataclass
class Page:
    path: str
    commit: str
    branch: str
    cited_at: list[str] = field(default_factory=list)
    files: set[Path] = field(default_factory=set)
    diff: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)

    @property
    def changed_lines(self) -> int:
        return sum(1 for line in self.diff if line[0] in "+-")


def text_lines(page: str) -> list[str]:
    """The page's words: no front matter, link targets, blank lines or extra spacing."""
    page = re.sub(r"\A---\n.*?\n---\n", "", page, flags=re.S)
    page = re.sub(r"\]\([^)\s]*\)", "]", page)
    return [" ".join(line.split()) for line in page.splitlines() if line.strip()]


def text_diff(old: str, new: str) -> list[str]:
    lines = difflib.unified_diff(text_lines(old), text_lines(new), lineterm="", n=0)
    return [line for line in lines if not line.startswith(("---", "+++"))]


def words(page: str) -> set[str]:
    page = re.sub(r"\]\([^)\s]*\)", "]", page).replace("\\", "")
    return set(re.findall(r"[a-z][a-z0-9_.]*[a-z0-9]", page.lower()))


def candidates(repo: Path, head: str, path: str, cited: str) -> list[str]:
    """Likely replacements for a removed page: the same file name anywhere, else the pages of the
    same folder whose text is closest, with words that are rare in the folder counting most."""
    gone = PurePosixPath(path)
    _, listing = git(repo, "ls-tree", "-r", "--name-only", head)
    moved = [p for p in listing.splitlines() if PurePosixPath(p).name == gone.name]
    if moved:
        return moved[:MAX_CANDIDATES]

    # One grep for every line lets a blobless clone fetch the folder's pages together.
    _, lines = git(repo, "grep", "-z", "", head, "--", f":(glob){gone.parent}/*.md")
    texts: dict[str, list[str]] = defaultdict(list)
    for line in lines.splitlines():
        name, _, text = line.partition("\0")
        texts[name.removeprefix(f"{head}:")].append(text)
    pages = {name: words("\n".join(text)) for name, text in texts.items()}
    used = Counter(word for page in pages.values() for word in page)

    def weight(some: set[str]) -> float:
        return sum(
            math.log(len(pages) / used[word]) ** 2 for word in some if used[word]
        )

    wanted = words(cited)
    scored = []
    for name, page in pages.items():
        shared = weight(wanted & page)
        if shared:
            scored.append((shared / math.sqrt(weight(wanted) * weight(page)), name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, name in scored[:MAX_CANDIDATES]]


def compare(
    repo: Path, paths: list[Path], branch: str
) -> tuple[dict[str, list[Page]], dict]:
    pages: dict[tuple[str, str, str], Page] = {}
    for f, line, commit, path, release in citations([str(p) for p in paths], branch):
        page = pages.setdefault((path, commit, release), Page(path, commit, release))
        page.files.add(f)
        where = f.relative_to(REPO) if f.is_relative_to(REPO) else f
        page.cited_at.append(f"{where}:{line}")

    heads = {}
    for release in sorted({p.branch for p in pages.values()}):
        ref = head_ref(repo, release)
        if ref is None:
            raise SystemExit(f"release branch {release} is not in {repo}")
        heads[release] = ref

    by_range: dict[tuple[str, str], list[str]] = defaultdict(list)
    for page in pages.values():
        by_range[(page.commit, heads[page.branch])].append(page.path)
    for (commit, head), wanted in by_range.items():
        # One diff per range lets a blobless clone fetch its pages together.
        git(repo, "diff", "--no-renames", "--shortstat", commit, head, "--", *wanted)

    groups: dict[str, list[Page]] = {
        "gone": [],
        "changed": [],
        "same": [],
        "current": [],
    }
    for page in pages.values():
        head = heads[page.branch]
        code, cited = git(repo, "show", f"{page.commit}:{page.path}")
        if code != 0:
            raise SystemExit(
                f"{page.path} does not exist at {page.commit} ({page.cited_at[0]})"
            )
        code, current = git(repo, "show", f"{head}:{page.path}")
        if code != 0:
            page.candidates = candidates(repo, head, page.path, cited)
            groups["gone"].append(page)
        elif current == cited:
            groups["current"].append(page)
        else:
            page.diff = text_diff(cited, current)
            groups["changed" if page.diff else "same"].append(page)
    groups["changed"].sort(key=lambda p: -p.changed_lines)
    return groups, heads


def render(repo: Path, groups: dict[str, list[Page]], heads: dict[str, str]) -> str:
    out = [f"# ServiceNow docs changes in cited pages ({date.today().isoformat()})", ""]
    for release, ref in heads.items():
        out.append(
            f"- {release}: {git(repo, 'log', '-1', '--format=%h, %cs, %s', ref)[1]}"
        )
    out += [
        f"- {len(groups['gone'])} gone, {len(groups['changed'])} with changed text, "
        f"{len(groups['same'])} with the same text, {len(groups['current'])} unchanged",
        "",
        "Quotes ServiceNow's documentation: do not publish.",
    ]

    def entry(page: Page) -> None:
        out.extend(["", f"### {page.path}", ""])
        out.append(f"Cited at {page.commit} in {', '.join(page.cited_at)}")

    out += ["", "## Gone: re-cite", ""]
    if not groups["gone"]:
        out.append("None.")
    for page in groups["gone"]:
        entry(page)
        out += [
            "",
            "Likely replacements:"
            if page.candidates
            else "No likely replacement found.",
        ]
        out += [f"- {c}" for c in page.candidates]

    out += ["", "## Text changed: read, then correct or re-cite", ""]
    if not groups["changed"]:
        out.append("None.")
    for page in groups["changed"]:
        entry(page)
        out += ["", f"{page.changed_lines} changed lines", "", "````diff"]
        out += page.diff[:MAX_DIFF_LINES]
        out.append("````")
        if len(page.diff) > MAX_DIFF_LINES:
            out.append(f"{len(page.diff) - MAX_DIFF_LINES} more diff lines not shown.")

    out += ["", "## Same text: re-cite without reading", ""]
    out += [f"- {p.path} ({', '.join(p.cited_at)})" for p in groups["same"]] or [
        "None."
    ]
    return "\n".join(out) + "\n"


def recite(repo: Path, pages: list[Page], heads: dict[str, str]) -> int:
    """Point each page's citations at the head commit; returns how many files changed."""
    changed = set()
    for page in pages:
        head = git(repo, "rev-parse", "--short=12", heads[page.branch])[1]
        for f in page.files:
            old = f.read_text(encoding="utf-8")
            new = old.replace(
                f"ServiceNowDocs/blob/{page.commit}/{page.path}",
                f"ServiceNowDocs/blob/{head}/{page.path}",
            )
            if new != old:
                f.write_text(new, encoding="utf-8")
                changed.add(f)
    return len(changed)


def live_section(
    repo: Path, groups: dict[str, list[Page]], heads: dict, harvest: Path
) -> str:
    harvester = docs_live_check.load_harvester(harvest)
    out = []
    for release, head in heads.items():
        cited = {}
        for page in (
            p for pages in groups.values() for p in pages if p.branch == release
        ):
            code, text = git(repo, "show", f"{head}:{page.path}")
            cited[page.path] = text if code == 0 else None
        listing = git(repo, "ls-tree", "-r", "--name-only", head, "markdown")[
            1
        ].splitlines()
        out.append(
            docs_live_check.render(harvester, harvest, release, cited, set(listing))
        )
    return "".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", type=Path, default=DEFAULT_PATHS)
    parser.add_argument(
        "--docs-clone", required=True, type=Path, help="a ServiceNowDocs clone"
    )
    parser.add_argument("--branch", default="brazil", help="release branch by default")
    parser.add_argument(
        "--fetch", action="store_true", help="git fetch the clone first"
    )
    parser.add_argument(
        "-o", "--output", type=Path, help="write here instead of stdout"
    )
    parser.add_argument(
        "--live", type=Path, metavar="HARVEST_PY", help="also check the live site"
    )
    parser.add_argument(
        "--recite", action="store_true", help="update citations of same-text pages"
    )
    args = parser.parse_args(argv)

    if args.output and args.output.resolve().is_relative_to(REPO):
        parser.error(
            "the report quotes proprietary text: write it outside this repository"
        )
    if args.fetch:
        subprocess.run(
            ["git", "-C", str(args.docs_clone), "fetch", "--quiet", "origin"],
            check=True,
        )
    groups, heads = compare(args.docs_clone, args.paths, args.branch)
    report = render(args.docs_clone, groups, heads)
    if args.live:
        report += live_section(args.docs_clone, groups, heads, args.live.expanduser())
    if args.recite:
        files = recite(args.docs_clone, groups["same"], heads)
        print(f"re-cited {len(groups['same'])} pages in {files} files", file=sys.stderr)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
        print(", ".join(f"{len(pages)} {name}" for name, pages in groups.items()))
    else:
        print(report, end="")
    return 1 if groups["gone"] else 0


if __name__ == "__main__":
    sys.exit(main())
