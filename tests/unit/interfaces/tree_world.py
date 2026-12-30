"""A project on the disk beside a tree on a server, indexed, for interface tests.

The tree is named ``specs`` and holds two files in memory. A stand-in
embedder makes the index without a model, and nothing reaches a network.
"""

from dataclasses import dataclass
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.application.fake_source import FakeSource

TREE = "specs"
WATCHDOG = b"def watchdog():\n    return 'reset'\n"
GUIDE = b"# Guide\n\nThe watchdog resets the chip.\n"


class _Embedder:
    model_name = "fake"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0]


@dataclass
class World:
    """The project, the settings that name the tree, and the tree's root here."""

    project: Path
    settings: Settings
    source: FakeSource

    @property
    def entry(self) -> str:
        """Return the entry of the ``sources`` option that names the tree."""
        return self.settings.sources[0]

    @property
    def root(self) -> Path:
        return bootstrap.index_dir(self.settings).resolve() / "trees" / TREE


def make_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str = ""
) -> World:
    """Return a project and a tree on a server, both indexed.

    Name the tree with *link* as the template of its page when given.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    source = FakeSource({"docs/spec.py": WATCHDOG, "docs/guide.md": GUIDE})
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
    project = tmp_path / "proj"
    (project / "a").mkdir(parents=True)
    (project / "a" / "one.py").write_text("def one():\n    pass\n")
    entry = f"{TREE}=svn+https://svn.example.invalid/hw/trunk=7"
    if link:
        entry += f"={link}"
    settings = of_the_user(Settings(git=False, sources=(entry,)))
    bootstrap.refresh_indexes(settings, project, create=True)
    return World(project, settings, source)


# A page of a made-up wiki, as a file source that reads a wiki gives it.
PAGE_FILE = "Install guide/Flash the board (12345).md"
PAGE_TEXT = b"# Flash the board\n\nHold the boot button.\n\n## Watchdog\n\nKick it.\n"
PAGE_LINK = "https://wiki.example.com/pages/viewpage.action?pageId={number}"
PAGE = PAGE_LINK.format(number=12345)


class WikiSource(FakeSource):
    """A source whose files hold the text of web pages."""

    web_original = True


def make_wiki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link: str = PAGE_LINK
) -> World:
    """Return a project and the tree ``specs`` of a wiki, both indexed.

    *link* is the template of the address of a page.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    source = WikiSource({PAGE_FILE: PAGE_TEXT, "docs/guide.md": GUIDE})
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
    project = tmp_path / "proj"
    (project / "a").mkdir(parents=True)
    (project / "a" / "one.py").write_text("def one():\n    pass\n")
    entry = f"{TREE}=svn+https://wiki.example.com/DEMO=7={link}".rstrip("=")
    settings = of_the_user(Settings(git=False, sources=(entry,)))
    bootstrap.refresh_indexes(settings, project, create=True)
    return World(project, settings, source)


@dataclass
class Folders:
    """A project and three trees, in the folders ``hwe`` and ``sys``.

    With a place, a directory on the disk is the source ``hwe/local``.
    """

    project: Path
    settings: Settings
    place: Path | None = None

    @property
    def base(self) -> Path:
        return bootstrap.tree_base(self.settings)


# Each tree holds one file of its own name, so a result names its tree.
FOLDERS = {
    "hwe/fw": {"fw.py": b"def watchdog_fw():\n    return 1\n"},
    "hwe/specs": {"hwe_spec.md": b"# Watchdog\n\nThe hwe watchdog.\n"},
    "sys/specs": {"sys_spec.md": b"# Watchdog\n\nThe sys watchdog.\n"},
}


def make_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: bool = False
) -> Folders:
    """Return a project and the trees of ``FOLDERS``, all indexed.

    With *place*, add the directory ``local`` as the source ``hwe/local``.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: _Embedder())
    sources = {
        f"https://svn.example.invalid/{name}": FakeSource(content)
        for name, content in FOLDERS.items()
    }
    monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: sources[url])
    project = tmp_path / "proj"
    (project / "a").mkdir(parents=True)
    (project / "a" / "one.py").write_text("def one():\n    pass\n")
    entries = tuple(
        f"{name}=svn+https://svn.example.invalid/{name}=7" for name in FOLDERS
    )
    local = None
    if place:
        local = (tmp_path / "local").resolve()
        (local / "src").mkdir(parents=True)
        (local / "src" / "local.py").write_text(LOCAL)
        (local / "top.py").write_text("def top_watchdog():\n    return 3\n")
        entries += (f"hwe/local={local}",)
    settings = of_the_user(Settings(git=False, sources=entries))
    bootstrap.refresh_indexes(settings, project, create=True)
    return Folders(project, settings, local)


LOCAL = "def watchdog_local():\n    return 2\n"
