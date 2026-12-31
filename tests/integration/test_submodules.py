"""Prove that a file of a git submodule is one result of a search above it.

Make a real repository with a real submodule, and index each of them with the
code of ish. A fake git cannot pin this: the claim is that git gives a
submodule a repository and a top of its own, inside the tree of another one.
It gives the submodule of each worktree a repository of its own too, and the
place of that one says which submodule it is.
"""

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.config_files import of_the_user

# Each part has a text of another length, so each one gets a score of its own.
PARTS = {f"pump{number}": "Water moves. " * number for number in range(1, 13)}


class LengthBackend:
    """Embed a text by its length."""

    model_name = "stub"

    @classmethod
    def from_option(
        cls, model: str, context_tokens=None, pull=False, runtime=None
    ) -> "LengthBackend":
        return cls()

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


def git(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *arguments], check=True, capture_output=True
    )


def repository(root: Path) -> Path:
    """Make an empty repository at *root*, and return it."""
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "Test")
    return root


@pytest.fixture()
def manual(tmp_path: Path, monkeypatch) -> tuple[Path, Settings]:
    """A manual whose folder ``specs`` is a submodule, and an index of each.

    git names a submodule and none of its files, so the index of the manual
    holds them only with ``git`` off. A parent of an index gets one of its own
    only with ``federate`` off.
    """
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", LengthBackend)
    source = repository(tmp_path / "source")
    for part, text in PARTS.items():
        (source / f"{part}.md").write_text(f"# {part}\n\n{text}\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "first")

    root = repository(tmp_path / "manual")
    (root / "cover.md").write_text("# Cover\n\nThe manual of the workshop.\n")
    allow = ("-c", "protocol.file.allow=always")
    git(root, *allow, "submodule", "add", "-q", str(source), "specs")
    git(root, "add", ".")
    git(root, "commit", "-qm", "first")

    settings = of_the_user(Settings(cache_dir=str(tmp_path / "idx"), git=False))
    for tree in (root / "specs", root):
        with Ish(tree, settings=replace(settings, federate=False)) as ish:
            ish.index()
    return root.resolve(), settings


class TestASearchAboveASubmodule:
    def test_each_tree_has_an_index_in_a_repository_of_its_own(self, manual) -> None:
        root, settings = manual
        entries = bootstrap.catalog(settings).entries()
        assert {entry.tree: entry.checkout for entry in entries} == {
            root: root,
            root / "specs": root / "specs",
        }
        assert len({entry.repository for entry in entries}) == 2
        for entry in entries:
            held = bootstrap.catalog(settings).chunk_paths(entry.tree)
            assert str(root / "specs" / "pump1.md") in held

    @pytest.mark.parametrize("query", ["pump", "water", "pump3"])
    def test_a_search_gives_each_place_once_and_fills_its_limit(
        self, manual, query: str
    ) -> None:
        root, settings = manual
        with Ish(root, settings=settings) as ish:
            found = ish.search(query, limit=10)
            whole = ish.search(query, limit=100)
        assert len({(c.path, *c.identity) for c, _ in found}) == len(found) == 10
        assert sorted(c.path for c, _ in whole) == sorted(
            [root / "cover.md", *(root / "specs" / f"{part}.md" for part in PARTS)]
        )

    def test_a_listing_and_the_count_hold_each_place_once(self, manual) -> None:
        root, settings = manual
        with Ish(root, settings=settings) as ish:
            assert len(ish.chunks()) == ish.held() == len(PARTS) + 1


@pytest.fixture(params=[True, False], ids=["git", "no-git"])
def workshop(tmp_path: Path, monkeypatch, request) -> tuple[Path, Settings]:
    """A folder with a manual and a worktree of it, and an index of each tree.

    Each of the two has the submodule ``specs``, and in ``tool`` a repository
    that has nothing to do with the other one. With the option ``git`` on, no
    index of the manual holds a file of either. With it off, each index does.
    """
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", LengthBackend)
    source = repository(tmp_path / "source")
    (source / "pump.md").write_text("# Pump\n\nWater moves.\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "first")

    root = tmp_path.resolve() / "workshop"
    root.mkdir()
    manual, other = repository(root / "manual"), root / "next"
    (manual / "cover.md").write_text("# Cover\n\nThe manual of the workshop.\n")
    allow = ("-c", "protocol.file.allow=always")
    git(manual, *allow, "submodule", "add", "-q", str(source), "specs")
    git(manual, "add", ".")
    git(manual, "commit", "-qm", "first")
    git(manual, "worktree", "add", "-q", str(other), "-b", "next")
    git(other, *allow, "submodule", "update", "-q", "--init")

    settings = of_the_user(Settings(cache_dir=str(tmp_path / "idx"), git=request.param))
    for tree, use in ((manual, "Brew the coffee."), (other, "Bake the bread.")):
        tool = repository(tree / "tool")
        (tool / "readme.md").write_text(f"# Readme\n\n{use}\n")
        for indexed in (tree / "specs", tool, tree):
            with Ish(indexed, settings=replace(settings, federate=False)) as ish:
                ish.index()
    return root, settings


class TestASearchAboveTwoWorktrees:
    def test_a_submodule_shows_once_and_each_other_repository_shows(
        self, workshop
    ) -> None:
        root, settings = workshop
        entries = bootstrap.catalog(settings).entries()
        assert len(entries) == 6
        assert len({entry.repository for entry in entries}) == 5
        with Ish(root, settings=settings) as ish:
            found = [c.path.relative_to(root).as_posix() for c, _ in ish.search("pump")]
            listed = {c.path.relative_to(root).as_posix() for c in ish.chunks()}
        names = {"cover.md", "specs/pump.md", "tool/readme.md"}
        assert listed == {
            f"{tree}/{name}" for tree in ("manual", "next") for name in names
        }
        # One place of the cover, one of the pump, and both of the readme.
        assert sorted(path.partition("/")[2] for path in found) == [
            "cover.md",
            "specs/pump.md",
            "tool/readme.md",
            "tool/readme.md",
        ]
        assert {"manual/tool/readme.md", "next/tool/readme.md"} <= set(found)
