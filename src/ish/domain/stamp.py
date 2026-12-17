"""FileStamp, one version of a file, known without reading it."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FileStamp:
    """Identify a file version without reading it.

    Compare the stamp a scan observes with the stamp the store holds to
    decide whether a file needs parsing again. A file of a server may
    also carry *version*, the name its server reads this version by,
    such as the id of a git blob. A file on the disk carries none.
    """

    mtime_ns: int
    size: int
    version: str = ""
