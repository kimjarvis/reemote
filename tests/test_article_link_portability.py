# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Static portability checks for every link in a published article.

The pages under ``docs/articles`` are written for the documentation site and for
external platforms, and the two disagree about what a link must be. Mkdocs turns
``../modules/apt.md`` into a page on the rendered site; a platform that receives
the raw markdown has no ``docs/`` tree to resolve it against, so the same
sentence publishes as dead text and the reader loses the module reference the
paragraph was built on.

So each article is checked link by link, outside its fenced code blocks, and
every target must already be reachable on its own:

* an absolute ``http(s)`` URL, for third-party background reading;
* an in-page anchor that matches a heading in the same file;
* a link into this repository, which has to carry the explicit ``main`` branch
  segment and name a path that exists on ``main`` -- ``/blob/main/`` for a file,
  ``/tree/main/`` for a directory, and the bare repo root for the source footer.

The counts are pinned as well as the shapes. A gate that stops matching links
would report clean for exactly the reason it exists to prevent, so the number of
checked links has a floor and the set of articles has one too.
"""

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTICLES = REPO_ROOT / "docs" / "articles"

LINK_RE = re.compile(r"\[[^\]]*\]\((?P<target>[^)\s]+)\)")
HEADING_RE = re.compile(r"^#{1,6} (?P<title>.+)$", re.MULTILINE)
FENCE_RE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
# A repository URL with a path must state both the view and the branch.
REPO_RE = re.compile(
    r"https://github\.com/kimjarvis/reemote(?:/(?P<kind>blob|tree)/(?P<branch>[^/]+)(?:/(?P<path>.*))?/?)?$"
)

# Measured across the current tree: 27 articles, 659 links, 522 of them into the
# repository. The floors sit well below those numbers.
MINIMUM_ARTICLES = 25
MINIMUM_CHECKED_LINKS = 600
MINIMUM_REPO_LINKS = 450


def prose(text: str) -> str:
    """The article's own prose, with every fenced code block removed."""
    return FENCE_RE.sub("", text)


def targets(path: Path) -> list[str]:
    return [match["target"] for match in LINK_RE.finditer(prose(path.read_text()))]


def slug(title: str) -> str:
    return re.sub(r"[^\w\s-]", "", title.lower()).replace(" ", "-")


def tracked_paths() -> set[str]:
    """Files on ``origin/main``, or on the checked-out tree when it is unfetched."""
    for revision in ("origin/main", "HEAD"):
        listing = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", revision],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if listing.returncode == 0:
            return set(listing.stdout.splitlines())
    raise AssertionError("no git revision to resolve article links against")


def article_links() -> list[tuple[Path, str]]:
    return [(path, target) for path in sorted(ARTICLES.glob("*.md")) for target in targets(path)]


def test_articles_are_all_in_scope():
    articles = sorted(ARTICLES.glob("*.md"))
    assert len(articles) >= MINIMUM_ARTICLES
    links = article_links()
    assert len(links) >= MINIMUM_CHECKED_LINKS
    repo_links = [target for _, target in links if "github.com/kimjarvis/reemote" in target]
    assert len(repo_links) >= MINIMUM_REPO_LINKS


def test_no_link_depends_on_the_docs_site_tree():
    for path, target in article_links():
        portable = target.startswith(("http://", "https://", "mailto:", "#"))
        assert portable, f"{path.name} still links relatively to {target!r}"


def test_in_page_anchors_match_a_heading_in_the_same_article():
    for path in sorted(ARTICLES.glob("*.md")):
        text = prose(path.read_text())
        headings = {slug(match["title"]) for match in HEADING_RE.finditer(text)}
        for target in targets(path):
            if target.startswith("#"):
                assert target[1:] in headings, f"{path.name} anchors to {target!r}"


def test_repository_links_name_a_file_or_directory_on_main():
    files = tracked_paths()
    for path, target in article_links():
        if "github.com/kimjarvis/reemote" not in target:
            continue
        match = REPO_RE.match(target)
        assert match, f"{path.name} has a malformed repository link {target!r}"
        kind, branch, name = match["kind"], match["branch"], match["path"]
        if kind is None:
            continue  # the bare repository root, as the clone instruction allows
        assert branch == "main", f"{path.name} links to branch {branch!r}: {target!r}"
        name = (match["path"] or "").rstrip("/")
        if kind == "blob":
            assert name in files, f"{path.name} links to a missing file: {target!r}"
        else:
            assert not name or any(item.startswith(f"{name}/") for item in files), target
