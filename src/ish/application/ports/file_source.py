"""File source protocol definition.

Satisfied by adapters that give the files of a tree that is not on this
disk, such as a Subversion repository or a git repository on a server.
The index stores where a chunk is, never what it says, so a tree read
from a source leaves nothing of its text on this machine: a scan reads
each file into memory, and a preview reads it again from the source.

A source can also give the credit that its texts ask for, the
``Credited`` port. And a source can say that the original of each file is
a web page, the ``WebOriginal`` port. A source that knows what its files are
about can give each file its labels, the ``Labeled`` port. A source whose
listing costs many requests can keep it for the next source, the ``Keeping``
port. A source that keeps the files it fetched can drop them, the ``Caching``
port. Most sources do none of these, so a source needs no such member.

A source follows a branch or stays at one revision. A listing settles
the revision, and the reads after it use that revision.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from ish.domain.stamp import FileStamp


class FileSourceError(OSError):
    """Report a source that cannot be reached, refuses a request, or answers badly.

    The error is an ``OSError``, so each reader that keeps going past a
    file it cannot read keeps going past a source that fails too.
    """


@runtime_checkable
class FileSource(Protocol):
    """Contract for listing and reading the files of a tree on a server."""

    @property
    def url(self) -> str:
        """Address of the tree, for a message that names it."""
        ...

    def listing(self) -> Mapping[str, FileStamp]:
        """Return each file of the tree with its stamp, by its POSIX path in the tree.

        Settle the revision first, so a source that follows a branch
        lists its newest commit. A stamp changes when the content of its
        file changes. Raise ``FileSourceError`` when the source cannot
        give the whole listing, because a partial one would prune the
        files it leaves out.
        """
        ...

    def read(self, path: str, stamp: FileStamp | None = None) -> bytes:
        """Return the content of the file at *path*, at the revision of the listing.

        Read the version *stamp* names when it is given, as a listing
        gave it, so a reader gets the text an index was built from.
        Read at the configured revision when no listing was made. Raise
        ``FileNotFoundError`` for a file the tree does not hold, and
        ``FileSourceError`` when the source fails.
        """
        ...

    def prepare(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Note the files that the next reads ask for, in their order.

        A source that can fetch several files in one request fetches
        them together. A source that cannot does nothing. *stamps* gives
        the stamp that the next read of a path asks for, when it asks
        for a version.
        """
        ...

    def prefetch(
        self, paths: Sequence[str], stamps: Mapping[str, FileStamp] | None = None
    ) -> None:
        """Get the files at *paths* before the reads that ask for them.

        A question names the files it reads together. A source that can
        fetch several files in one request fetches each file it does not
        hold, in as few requests as it can. A source that cannot does
        nothing. *stamps* gives the version that the next read of a path
        asks for, as in ``prepare()``. Raise no error: a read that finds
        no file fetches it, and fails as it fails with no prefetch.
        """
        ...


@runtime_checkable
class Credited(Protocol):
    """Contract for a source whose texts come under a license that asks for a credit."""

    @property
    def credit(self) -> str:
        """One line that names whom the texts come from, or "" for none.

        ish reads it when it shows a text of the tree or lists the source,
        so give it without a request to the server.
        """
        ...


@runtime_checkable
class WebOriginal(Protocol):
    """Contract for a source whose files hold the text of web pages.

    ish reads each page as a file. A person who opens a result wants the page
    itself, so it opens in the browser. The link of a file names its page.
    """

    @property
    def web_original(self) -> bool:
        """True when the original of each file is the page that its link names.

        ish reads it when it shows or opens a result, so give it without a
        request to the server.
        """
        ...


@runtime_checkable
class Labeled(Protocol):
    """Contract for a source that knows what each of its files is about.

    A person then narrows a search to the chapter of a manual with ``label:``,
    and writes no rule for its files.
    """

    def labels(self) -> Mapping[str, Sequence[str]]:
        """Return the labels of each file that has one, by its POSIX path in the tree.

        Name each file as ``listing()`` names it. A label is one word, as
        ``is_label()`` of the domain says.

        ish calls it for a search with a label filter and for a list of labels,
        maybe for each key that a person types. So answer from this machine, and
        ask no server. Give the labels as they are now: another process can
        refresh the tree while this one stays open.
        """
        ...


@runtime_checkable
class Keeping(Protocol):
    """Contract for a source that keeps its listing from one refresh to the next.

    Each refresh builds a new source, often in a new process. So a source
    remembers nothing by itself, and lists the whole tree each time.
    """

    def keep_in(self, directory: Path) -> None:
        """Keep the listing in a file in *directory*, which can be missing.

        Read and write nothing in this call. Keep no text of a file and no
        secret. The directory is beside the indexes, and several processes can
        use it at one time.
        """
        ...


@runtime_checkable
class Caching(Protocol):
    """Contract for a source that keeps the files that it fetched.

    A reader with a store of its own would hold each of them twice.
    """

    def drop(self) -> None:
        """Forget each file that this source keeps. The next read fetches it again.

        Another thread can read at the same time, and still gets its file.
        """
        ...
