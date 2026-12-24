"""Compare cited ServiceNow docs pages with the live docs site (maintainer tooling).

Used by ``docs_change_report.py --live``. Reads the site through ``harvest.py`` of the
sn-docs-harvester skill (https://github.com/jschuller/sn-docs-harvester), loaded from the path the
maintainer gives, so this repository has no client of its own for that API. It answers what a
ServiceNowDocs clone cannot: is the clone as fresh as the site, and does either one lack a page or
state a different value?
"""

from __future__ import annotations

import importlib.util
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

# Page furniture that is not documentation; the summary is AI-generated and can be wrong.
SUMMARY_RE = re.compile(r"<details\b[^>]*ai-summary.*?</details>", re.S)
UPDATED_RE = re.compile(r"Updated\s*<span[^>]*>\s*([A-Z][a-z]+ \d{1,2}, \d{4})")
WORKERS = 4  # few enough to stay polite; each still waits the harvester's delay
HEADER_RE = re.compile(r"Release version:.*?to read", re.S)


@dataclass
class LivePage:
    map_id: str
    content_id: str


@dataclass
class Area:
    """One docs set: the first folder under markdown/, published as one map."""

    name: str
    title: str
    published: str
    pages: dict[str, LivePage]


@dataclass
class Difference:
    path: str
    clone_date: str
    live_date: str
    clone_only: list[str] = field(default_factory=list)
    live_only: list[str] = field(default_factory=list)


def load_harvester(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("sn_docs_harvest", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise SystemExit(f"no harvester at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def facts(text: str) -> set[str]:
    """The checkable values in a page: numbers of two or more digits and technical names.

    Prose and page furniture differ between the two sources; a default, a limit, a property or a
    table name should not."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    text = re.sub(r"\]\([^)]*\)", "]", text)
    # Tags only: a "<" in a code sample must not swallow the text up to the next ">".
    text = re.sub(r"</?[a-z][a-z0-9]*(\s[^<>]*)?/?>", " ", text, flags=re.I)
    text = re.sub(r"\\?\[Omitted image[^\]]*\]", " ", text).replace("\\", "")
    words = {w.strip("._-") for w in re.findall(r"[a-z0-9][a-z0-9_.-]*", text.lower())}
    return {w for w in words if "_" in w or re.fullmatch(r"\d[\d.]+", w)}


def page_names(paths: set[str], area: str) -> set[str]:
    """File names without a copy suffix: the two sources file some pages under other folders."""
    prefix = f"markdown/{area}/"
    return {
        re.sub(r"[-_]\d$", "", PurePosixPath(p).stem)
        for p in paths
        if p.startswith(prefix)
    }


def live_areas(harvester: ModuleType, names: set[str], release: str) -> dict[str, Area]:
    def values(entry: dict[str, Any], key: str) -> list[str]:
        for item in entry.get("metadata", []):
            if item.get("key") == key:
                return item.get("values", [])
        return []

    def area(name: str, entry: dict[str, Any]) -> Area:
        pages: dict[str, LivePage] = {}

        def walk(nodes: list[dict[str, Any]]) -> None:
            for node in nodes:
                url = node.get("prettyUrl", "")
                if url.startswith("/r/") and node.get("contentId"):
                    path = (
                        "markdown/"
                        + url.removeprefix("/r/").removesuffix(".html")
                        + ".md"
                    )
                    pages[path] = LivePage(entry["id"], node["contentId"])
                walk(node.get("children", []))

        walk(harvester.fetch_toc(entry["id"]))
        published = (values(entry, "ft:lastEdition") or ["unknown"])[0]
        return Area(name, entry.get("title", ""), published, pages)

    wanted: dict[str, dict[str, Any]] = {}
    for entry in harvester._retry(lambda: harvester._get(f"{harvester.API_BASE}/maps")):
        if values(entry, "ft:locale") != ["en-US"] or release not in values(
            entry, "family"
        ):
            continue
        wanted.update(dict.fromkeys(names & set(values(entry, "ft:prettyUrl")), entry))
    with ThreadPoolExecutor(WORKERS) as pool:
        return {found.name: found for found in pool.map(area, wanted, wanted.values())}


def compare_page(
    harvester: ModuleType, page: LivePage, path: str, clone: str
) -> Difference:
    url = f"{harvester.API_BASE}/maps/{page.map_id}/topics/{page.content_id}/content"
    time.sleep(harvester.DELAY)
    html = harvester._retry(lambda: harvester._html(url))
    updated = UPDATED_RE.search(html)
    live_date = (
        datetime.strptime(updated.group(1), "%B %d, %Y").date().isoformat()
        if updated
        else ""
    )
    cited = re.search(r'^last_updated: "?([\d-]+)', clone, flags=re.M)
    text = HEADER_RE.sub("", harvester.html_to_md(SUMMARY_RE.sub("", html)))
    ours, theirs = facts(clone), facts(text)
    return Difference(
        path,
        cited.group(1) if cited else "",
        live_date,
        sorted(ours - theirs),
        sorted(theirs - ours),
    )


def render(
    harvester: ModuleType,
    harvester_path: Path,
    release: str,
    cited: dict[str, str | None],
    clone_paths: set[str],
) -> str:
    """The report's live section. cited maps each cited path to its text in the clone, None when
    the clone no longer has it."""
    by_area: dict[str, list[str]] = defaultdict(list)
    for path in cited:
        by_area[path.split("/")[1]].append(path)
    areas = live_areas(harvester, set(by_area), release)

    out = ["", f"## Live site: {release}", ""]
    out += [
        "| Docs set | Published | Only in the clone | Only live |",
        "|---|---|---|---|",
    ]
    for name in sorted(by_area):
        if name not in areas:
            out.append(f"| {name} | not found on the site | | |")
            continue
        area = areas[name]
        ours, theirs = page_names(clone_paths, name), page_names(set(area.pages), name)
        out.append(
            f"| {name} | {area.published} | {len(ours - theirs)} | {len(theirs - ours)} |"
        )

    missing: list[str] = []
    recover: list[str] = []
    both: list[tuple[LivePage, str, str]] = []
    for name, paths in sorted(by_area.items()):
        if name not in areas:
            continue
        for path in sorted(paths):
            clone, page = cited[path], areas[name].pages.get(path)
            if page is None:
                if clone is not None:
                    missing.append(path)
                continue
            if clone is None:
                recover.append(
                    f"- {path}\n\n      python3 {harvester_path} --map-id '{page.map_id}' "
                    f"--subtree '{page.content_id}' -o PAGE.md"
                )
                continue
            both.append((page, path, clone))
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda job: compare_page(harvester, *job), both))
    different = [
        r for r in results if r.clone_only or r.live_only or r.clone_date != r.live_date
    ]
    same = len(results) - len(different)

    out += ["", f"{same} cited pages state the same values and date on the site."]
    if missing:
        out += ["", "### In the clone, not on the site: possibly withdrawn", ""]
        out += [f"- {path}" for path in missing]
    if recover:
        out += ["", "### Gone from the clone, still on the site: harvest", "", *recover]
    if different:
        out += ["", "### Values or date differ: read both", ""]
        out += ["| Page | Clone date | Live date | Only in the clone | Only live |"]
        out += ["|---|---|---|---|---|"]
        for d in different:
            ours_only, live_only = (
                " ".join(x[:12]) or "-" for x in (d.clone_only, d.live_only)
            )
            out.append(
                f"| {d.path} | {d.clone_date} | {d.live_date} | {ours_only} | {live_only} |"
            )
    return "\n".join(out) + "\n"
