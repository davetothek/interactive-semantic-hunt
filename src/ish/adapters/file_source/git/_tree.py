"""Read the files of a commit from the tree objects of a pack."""

import re
import sys
from collections.abc import Iterator, Mapping
from functools import lru_cache

from ish.adapters.file_source._names import is_name
from ish.adapters.file_source._requests import TooLarge, megabytes
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._pack import TREE, GitObject
from ish.application.ports.file_source import FileSourceError
from ish.domain.address import words_of

# The kinds of an entry, as the first digits of its mode give them. git reads
# the kind alone. A repository can hold a mode that git itself does not
# write, such as 100664.
_KIND = 0o170000
_MODE = re.compile(rb"[0-7]{5,6}")
_FOLDER, _FILE, _LINK, _MODULE = 0o040000, 0o100000, 0o120000, 0o160000


def read_tree(url: str, objects: Mapping[str, GitObject], top: str) -> dict[str, str]:
    """Return each file under the tree *top* by its path, with its blob id.

    Leave out a symbolic link and a submodule. A link is indexed through
    its target when that is in the tree, and a submodule is another
    repository. Raise ``FileSourceError``, with *url* as the server, for
    a tree that is not whole or names one path twice, and for one past a
    limit.
    """
    files: dict[str, str] = {}
    count = size = 0
    # The folder that the loop reads, and each folder above it, each with
    # its path and the entries that are left.
    open_folders = [("", _entries(url, objects, top))]
    while open_folders:
        prefix, entries = open_folders[-1]
        for kind, name, oid in entries:
            path = prefix + name
            count += 1
            size += sys.getsizeof(path)
            if count > limits.TREE_ENTRIES:
                raise TooLarge(
                    f"{url} sent a tree of more than {limits.TREE_ENTRIES} entries, "
                    f"the most that ish lists"
                )
            if size > limits.PATH_BYTES:
                raise TooLarge(
                    f"{url} sent a tree whose paths take more than "
                    f"{megabytes(limits.PATH_BYTES)}, the most that ish lists"
                )
            if kind == _FOLDER:
                if len(open_folders) > limits.TREE_DEPTH:
                    raise TooLarge(
                        f"{url} sent a tree of more than {limits.TREE_DEPTH} folders "
                        f"one inside another, the most that ish lists"
                    )
                open_folders.append((f"{path}/", _entries(url, objects, oid)))
                break
            if kind == _FILE:
                if path in files:
                    raise FileSourceError(
                        f"{url} sent a tree that names {words_of(path)} twice"
                    )
                files[path] = oid
        else:
            open_folders.pop()
    return files


def _entries(
    url: str, objects: Mapping[str, GitObject], tree: str
) -> Iterator[tuple[int, str, str]]:
    """Yield the kind, the name, and the object id of each entry of *tree*.

    Write each byte of a name that is not UTF-8 as an escape, such as
    ``\\xe9``. The index holds text alone, so such a byte would stop it.
    """
    found = objects.get(tree)
    if found is None or found.kind != TREE:
        raise FileSourceError(f"{url} sent no tree {tree}")
    data, offset = found.data, 0
    while offset < len(data):
        space = data.find(b" ", offset)
        nul = data.find(b"\0", space + 1)
        if space < 0 or nul < 0 or nul + 21 > len(data):
            raise FileSourceError(f"{url} sent a damaged tree {tree}")
        name = data[space + 1 : nul].decode("utf-8", "backslashreplace")
        kind = _kind_of(data[offset:space])
        if kind is None or not is_name(name):
            raise FileSourceError(f"{url} sent a damaged tree {tree}")
        yield kind, name, data[nul + 1 : nul + 21].hex()
        offset = nul + 21


@lru_cache(maxsize=64)
def _kind_of(mode: bytes) -> int | None:
    """Return the kind of an entry from its octal *mode*, or None for no kind."""
    if not _MODE.fullmatch(mode):
        return None
    kind = int(mode, 8) & _KIND
    return kind if kind in (_FOLDER, _FILE, _LINK, _MODULE) else None
