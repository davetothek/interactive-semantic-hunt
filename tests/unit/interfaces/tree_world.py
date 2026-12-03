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
        """Return the entry of the ``trees`` option that names the tree."""
        return self.settings.trees[0]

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
    settings = Settings(git=False, trees=(entry,))
    bootstrap.refresh_indexes(settings, project)
    return World(project, settings, source)
