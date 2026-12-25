"""What the window remembers between runs, apart from the config of the person.

The config file holds what a person chooses. The window keeps what it
last showed in the state directory instead: the view, the rail, the
side it read, the filters, and the queries searched last. It writes
that at each click, and a config file the person edits by hand never
changes for it.
"""

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ish.paths import state_dir

FILENAME = "gui.json"


@dataclass
class State:
    """What the window last showed: the view, the rail, the side, and more.

    Each side keeps its own filters, because a server holds other labels
    than this machine. *trees* holds the trees opened last, newest first.
    """

    view: str = "search"
    sidebar: bool = True
    remote: bool = False
    # The URL of the server read last, for a config that names several.
    server: str = ""
    types: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    remote_types: list[str] = field(default_factory=list)
    remote_labels: list[str] = field(default_factory=list)
    trees: list[str] = field(default_factory=list)
    # The queries searched last on each side, newest first.
    queries: list[str] = field(default_factory=list)
    remote_queries: list[str] = field(default_factory=list)
    # Whether the window asked once to put a launcher in the menu.
    launcher_offered: bool = False


def default_path() -> Path:
    """Return the file of the state of the window."""
    return state_dir() / FILENAME


def load(path: Path) -> State:
    """Return the state in *path*, or a new state when it cannot be read.

    State is not worth an error: a file that is gone or damaged starts
    the window as it starts the first time.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return State()
    if not isinstance(raw, dict):
        return State()
    state = State()
    if isinstance(raw.get("view"), str):
        state.view = raw["view"]
    if isinstance(raw.get("server"), str):
        state.server = raw["server"]
    for name in ("sidebar", "remote", "launcher_offered"):
        if isinstance(raw.get(name), bool):
            setattr(state, name, raw[name])
    for name in (
        "types",
        "labels",
        "remote_types",
        "remote_labels",
        "trees",
        "queries",
        "remote_queries",
    ):
        values = raw.get(name)
        if isinstance(values, list) and all(isinstance(v, str) for v in values):
            setattr(state, name, values)
    return state


def save(path: Path, state: State) -> None:
    """Write *state* to *path* whole, or leave the file as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.tmp")
    partial.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")
    os.replace(partial, path)
