"""FileStamp, one version of a file, known without reading it."""

from dataclasses import dataclass, replace

# What starts a mark. No version that a server gives holds it.
_MARK = "+"


@dataclass(frozen=True, slots=True)
class FileStamp:
    """Identify a file version without reading it.

    Compare the stamp a scan observes with the stamp the store holds to
    decide whether a file needs parsing again. A file of a server may
    also carry *version*, the name its server reads this version by,
    such as the id of a git blob. A link on the disk carries one that
    stands for the file it leads to. A mark on the version names what the
    text depends on besides the file, such as the places that its
    includes may read.
    """

    mtime_ns: int
    size: int
    version: str = ""

    def marked(self, mark: str) -> "FileStamp":
        """Return this stamp with *mark* on its version."""
        return replace(self, version=f"{self.version}{_MARK}{mark}")

    def unmarked(self) -> "FileStamp":
        """Return this stamp as the scan or the server gave it."""
        return replace(self, version=self.version.partition(_MARK)[0])
