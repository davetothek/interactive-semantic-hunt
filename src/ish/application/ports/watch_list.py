"""Watch list protocol definition.

Satisfied by adapters that store which paths the daemon keeps current.
"""

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class WatchList(Protocol):
    """Contract for the list of the paths that the daemon keeps current.

    Each call reads the list again, because a person can change it at any
    time. The error of a list that nobody can read or write passes through. So
    does the error of a change that would have no effect.
    """

    def trees(self) -> list[Path]:
        """Return each path of the list once, as an absolute path.

        Ask the disk nothing about a path, because a network disk that does
        not answer would hold the daemon.
        """
        ...

    def add(self, tree: Path) -> bool:
        """Add *tree* to the list. Return False when the list has it.

        Raise ``NotADirectoryError`` for a path that is no folder.
        """
        ...

    def remove(self, tree: Path) -> bool:
        """Remove *tree* from the list, also when its folder is gone.

        Return False when the list does not have it.
        """
        ...
