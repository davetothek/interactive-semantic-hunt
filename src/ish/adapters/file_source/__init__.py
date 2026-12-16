"""Every server a tree can be read from, and how to add one.

A file source lists the files of a tree with a stamp for each, and reads
one file, the ``FileSource`` port. Write a class whose constructor takes
the URL and the revision of the ``sources`` entry:

    class MySource:
        def __init__(self, url: str, revision: str = "") -> None: ...
        url: str
        def listing(self) -> Mapping[str, FileStamp]: ...
        def read(self, path: str) -> bytes: ...
        def prepare(self, paths: Sequence[str]) -> None: ...
        def prefetch(self, paths: Sequence[str]) -> None: ...

To add a server to ish:

1. Write the class in a new module in this package, beside the others.
2. Add one line to ``FILE_SOURCES`` below, keyed by the kind that
   ``NamedSource.kind`` gives for its URLs.
"""

from collections.abc import Callable

from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.svn import SvnSource
from ish.application.ports.file_source import FileSource

FILE_SOURCES: dict[str, Callable[[str, str], FileSource]] = {
    "svn": SvnSource,
    "git": GitSource,
}
