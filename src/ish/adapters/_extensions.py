"""Find what the packages that the user names give to ish.

An extension is an installed package with entry points in a group of ish.
The user names each one in the ``extensions`` option, because an extension
is code, and ish runs only code that the user chose. ish asks for the named
packages alone and never lists every installed package.

Import ``importlib.metadata`` inside the function that needs it. A run that
names no extension never loads it.
"""

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from importlib.metadata import EntryPoint

log = logging.getLogger(__name__)

OPTION = "extensions"


class NotLoaded(ValueError):
    """Say in a sentence why code that the user chose gives nothing."""


class _Package(NamedTuple):
    """What an installed package says of itself, or why nobody can read it."""

    entries: "tuple[EntryPoint, ...]" = ()
    version: str = ""
    problem: str = ""


def entry_points(names: Sequence[str], group: str) -> "list[EntryPoint]":
    """Return the entry points of *group* that the packages *names* give.

    Keep the order of *names*. A package that cannot be read gives none.
    """
    return [
        entry
        for name in dict.fromkeys(names)
        for entry in _read(name).entries
        if entry.group == group
    ]


def problem_of(name: str) -> str:
    """Return why the package *name* cannot be read, or "" when it can."""
    return _read(name).problem


def version_of(name: str) -> str:
    """Return the version of the package *name*, or "" when it cannot be read."""
    return _read(name).version


def already_given(name: str, what: str, first: str) -> str:
    """Say that the package *name* gives *what*, which *first* gave before it."""
    return f"{name} gives the {what}, which {first} already gives. ish uses the first."


def shown(entry: "EntryPoint") -> str:
    """Return the package and the object of *entry*, for a message."""
    package = entry.dist.name if entry.dist is not None else entry.group
    return f"{package} ({entry.value})"


def outdated() -> bool:
    """Return True when a package that this process read is another one on the disk.

    It can have another version now, or it came or went.
    """
    return any(_on_disk(name) != package for name, package in _PACKAGES.items())


# What each package that this process read said of itself. A package that
# cannot be read then gives one warning. A process imports a module once, so
# it needs a restart to see a new package anyway.
_PACKAGES: dict[str, _Package] = {}


def _read(name: str) -> _Package:
    """Return what the package *name* said when this process first read it."""
    if name not in _PACKAGES:
        _PACKAGES[name] = _on_disk(name)
        if _PACKAGES[name].problem:
            log.warning("%s", _PACKAGES[name].problem)
    return _PACKAGES[name]


def _on_disk(name: str) -> _Package:
    """Return the entry points and the version of the package *name*, or a problem."""
    from importlib import metadata

    try:
        package = metadata.distribution(name)
        return _Package(tuple(package.entry_points), str(package.version))
    except metadata.PackageNotFoundError:
        problem = f"The {OPTION!r} option names {name!r}, which is not installed."
    except Exception as exc:
        problem = f"The {OPTION!r} option names {name!r}, which cannot be read: {exc}"
    return _Package(problem=problem)
