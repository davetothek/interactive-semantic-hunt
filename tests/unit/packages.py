"""Installed packages that a test makes, for what ish loads from one."""

import importlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from ish.adapters import _extensions
from ish.adapters.file_source import _guarded
from ish.adapters.parser import _plugins

PARSER = """
from ish.domain.chunk import Chunk


class WikitextParser:
    language = "wikitext"
    suffixes = frozenset({".wiki"})
    aliases = frozenset({"wt"})
    category = "doc"

    def parse(self, path, source):
        return [Chunk(path=path, text=source, kind="section",
                      language="wikitext", symbol=path.stem,
                      start_line=1, end_line=len(source.splitlines()) or 1)]
"""

SOURCE = """
from ish.domain.stamp import FileStamp

made = []


class WikiSource:
    def __init__(self, url, revision):
        made.append((url, revision))
        self.url = url

    def listing(self):
        return {"pages/Watchdog.py": FileStamp(1, 26)}

    def read(self, path, stamp=None):
        return b"def watchdog():\\n    pass\\n"

    def prepare(self, paths, stamps=None):
        pass

    def prefetch(self, paths, stamps=None):
        pass
"""


# A source that knows what each page is about. It reads its labels from a file,
# so a test can change them as a refresh of another process does.
MANUAL = """
import json
from pathlib import Path

from ish.domain.stamp import FileStamp

asked = []
PAGES = ("brakes/Pads.md", "engine/Belt.md", "engine/Pump.md")


class ManualSource:
    def __init__(self, url, revision):
        self.url = url

    def labels(self):
        asked.append(self.url)
        held = Path(__file__).with_name("labels.json").read_text()
        return json.loads(held).get(self.url, {})

    def listing(self):
        return {page: FileStamp(1, 40) for page in PAGES}

    def read(self, path, stamp=None):
        return f"# {Path(path).stem}\\n\\nHow to change it.\\n".encode()

    def prepare(self, paths, stamps=None):
        pass

    def prefetch(self, paths, stamps=None):
        pass
"""


def write_package(
    directory: Path,
    name: str,
    entries: Mapping[str, Mapping[str, str]],
    modules: Mapping[str, str] | None = None,
) -> None:
    """Write the package *name* as an installer leaves it in *directory*.

    *entries* gives the entry points of each group, and *modules* the
    source of each module.
    """
    info = directory / f"{name.replace('-', '_')}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0")
    lines = []
    for group, points in entries.items():
        lines += [f"[{group}]", *(f"{key} = {value}" for key, value in points.items())]
    (info / "entry_points.txt").write_text("\n".join(lines))
    for module, body in (modules or {}).items():
        (directory / f"{module}.py").write_text(body)


class Packages:
    """A directory of installed packages that Python finds."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def install(
        self,
        name: str,
        entries: Mapping[str, Mapping[str, str]],
        modules: Mapping[str, str] | None = None,
    ) -> None:
        """Install the package *name*, as ``write_package()`` does."""
        write_package(self.directory, name, entries, modules)
        importlib.invalidate_caches()

    def install_wiki(self) -> None:
        """Install ``ish-wiki``, with a parser and a file source."""
        self.install(
            "ish-wiki",
            {
                "ish.parsers": {"any-name": "ish_wiki_parser:WikitextParser"},
                "ish.file_sources": {"wiki": "ish_wiki_source:WikiSource"},
            },
            {"ish_wiki_parser": PARSER, "ish_wiki_source": SOURCE},
        )

    def install_manual(self, labels: Mapping[str, Mapping[str, Sequence[str]]]) -> None:
        """Install ``ish-manual``, whose source gives *labels* of the tree of a URL."""
        self.install(
            "ish-manual",
            {"ish.file_sources": {"manual": "ish_manual_source:ManualSource"}},
            {"ish_manual_source": MANUAL},
        )
        self.label_manual(labels)

    def label_manual(self, labels: Mapping[str, Mapping[str, Sequence[str]]]) -> None:
        """Change what the source of ``ish-manual`` gives, as a refresh does."""
        (self.directory / "labels.json").write_text(json.dumps(labels))


def forget_packages() -> None:
    """Forget each package that this process read."""
    _extensions._PACKAGES.clear()
    _plugins.extension_parsers.cache_clear()
    _plugins.parser_versions.cache_clear()
    _guarded.extension_sources.cache_clear()
