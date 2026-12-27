"""A file source held in memory, for the tests of what reads through one."""

from collections.abc import Mapping, Sequence

from ish.application.ports.file_source import FileSourceError
from ish.domain.stamp import FileStamp


class FakeSource:
    """Hold files by their POSIX path, and record what each call asked for.

    A file's stamp is its version and its size, and every version of a
    file stays readable by its stamp until ``forget()``. ``down`` makes
    every call fail as a server that cannot be reached does. A read of a
    name in ``lost`` fails, and the listing still holds the name.
    """

    def __init__(self, files: Mapping[str, bytes] | None = None) -> None:
        self.url = "svn+https://svn.example.invalid/repo/trunk"
        self.files: dict[str, bytes] = dict(files or {})
        self.versions: dict[str, int] = dict.fromkeys(self.files, 1)
        self.history: dict[tuple[str, int], bytes] = {
            (name, 1): data for name, data in self.files.items()
        }
        self.down = False
        self.lost: set[str] = set()
        self.listed = 0
        self.reads: list[str] = []
        self.prepared: list[list[str]] = []
        self.stamps: list[dict[str, FileStamp]] = []
        self.prefetched: list[list[str]] = []
        self.prefetch_stamps: list[dict[str, FileStamp]] = []

    def put(self, name: str, data: bytes) -> None:
        """Write *name*, and give it a new version."""
        self.files[name] = data
        self.versions[name] = self.versions.get(name, 0) + 1
        self.history[(name, self.versions[name])] = data

    def forget(self) -> None:
        """Keep only the newest version of each file, as after a deleted branch."""
        self.history = {
            (name, self.versions[name]): data for name, data in self.files.items()
        }

    def listing(self) -> Mapping[str, FileStamp]:
        self._check()
        self.listed += 1
        return {
            name: FileStamp(mtime_ns=self.versions[name], size=len(data))
            for name, data in self.files.items()
        }

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        self._check()
        self.reads.append(path)
        if path in self.lost:
            raise FileSourceError(f"Cannot read {path} of {self.url}")
        if stamp is not None:
            if (path, stamp.mtime_ns) not in self.history:
                raise FileNotFoundError(f"{path} at version {stamp.mtime_ns}")
            return self.history[(path, stamp.mtime_ns)]
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        self.prepared.append(list(paths))
        self.stamps.append(dict(stamps or {}))

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        self.prefetched.append(list(paths))
        self.prefetch_stamps.append(dict(stamps or {}))

    def _check(self) -> None:
        if self.down:
            raise FileSourceError(f"Cannot reach {self.url}")
