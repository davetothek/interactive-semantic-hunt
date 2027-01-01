"""Every server a tree can be read from, and how to add one.

A file source lists the files of a tree with a stamp for each, and reads
one file, the ``FileSource`` port. Write a class whose constructor takes
the URL and the revision of the ``sources`` entry:

    class MySource:
        def __init__(self, url: str, revision: str = "") -> None: ...
        url: str
        def listing(self) -> Mapping[str, FileStamp]: ...
        def read(self, path: str, stamp: FileStamp | None = None) -> bytes: ...
        def prepare(self, paths, stamps=None) -> None: ...
        def prefetch(self, paths, stamps=None) -> None: ...

A source whose texts ask for a credit has a ``credit`` too, the
``Credited`` port. A source whose files hold the text of web pages has a
``web_original``, the ``WebOriginal`` port. A source that knows what each
file is about has a ``labels()``, the ``Labeled`` port. The guard passes all
three of a package on. A source of this table whose listing costs many
requests has a ``keep_in()``, the ``Keeping`` port. One that keeps the files it
fetched has a ``drop()``, the ``Caching`` port. ish gives no directory to a
package, and asks it to drop nothing.

To add a server to ish:

1. Write the class in a new module in this package, beside the others.
2. Add one line to ``FILE_SOURCES`` below, keyed by the kind that
   ``NamedSource.kind`` gives for its URLs.

A source of a package of its own has an entry point in the group
``ish.file_sources``, and the user names the package in the ``extensions``
option. The name of the entry is the kind, so ``wiki`` reads each URL that
starts with ``wiki://`` or ``wiki+``. Such a package never replaces a
source of this table. See ``_guarded.py``.
"""

from collections.abc import Callable, Sequence

from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.svn import SvnSource
from ish.application.ports.file_source import FileSource

FILE_SOURCES: dict[str, Callable[[str, str], FileSource]] = {
    "svn": SvnSource,
    "git": GitSource,
    "confluence": ConfluenceSource,
}
"""Every source that ish has built in, by its kind."""


def available_sources(
    extensions: Sequence[str] = (),
) -> dict[str, Callable[[str, str], FileSource]]:
    """Return what builds a source of each kind: of the packages *extensions* too."""
    if not extensions:
        return dict(FILE_SOURCES)
    # Import here, so a run that names no package never reads the loader.
    from ish.adapters.file_source._guarded import extension_sources

    return {**extension_sources(tuple(extensions)), **FILE_SOURCES}
