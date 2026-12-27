"""The watch list as one option of the config file of the user.

``bootstrap`` gives the functions that read and write the option, so this
module knows no name of an option and no form of a file.
"""

import os
from collections.abc import Callable, Sequence
from pathlib import Path


class ConfigFileList:
    """Keep the watch list in the option that *read* reads and *write* sets.

    *check* raises when a write would have no effect. A path that stays in the
    list keeps the form that the person wrote.
    """

    def __init__(
        self,
        read: Callable[[], Sequence[str]],
        write: Callable[[list[str]], object],
        check: Callable[[], object],
    ) -> None:
        self._read = read
        self._write = write
        self._check = check

    def trees(self) -> list[Path]:
        return list(dict.fromkeys(_absolute(name) for name in self._read()))

    def add(self, tree: Path) -> bool:
        self._check()
        found = _absolute(tree).resolve()
        if not found.is_dir():
            raise NotADirectoryError(f"{found} is no folder.")
        names = self._read()
        if any(_absolute(name).resolve() == found for name in names):
            return False
        self._write([*names, str(found)])
        return True

    def remove(self, tree: Path) -> bool:
        self._check()
        asked, names = _absolute(tree).resolve(), self._read()
        # The list can name a folder twice, by its path and by a link to it.
        left = [name for name in names if _absolute(name).resolve() != asked]
        if len(left) == len(names):
            return False
        self._write(left)
        return True


def _absolute(path: str | Path) -> Path:
    """Return *path* as an absolute path. A link stays a link."""
    return Path(os.path.abspath(Path(path).expanduser()))
