"""Read the files of a commit from the tree objects of a pack."""

from collections.abc import Iterator, Mapping

from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._pack import TREE, GitObject
from ish.application.ports.file_source import FileSourceError

_FOLDER_MODE = b"40000"
_FILE_MODES = (b"100644", b"100755", b"100664")


def read_tree(url: str, objects: Mapping[str, GitObject], top: str) -> dict[str, str]:
    """Return each file under the tree *top* by its path, with its blob id.

    Leave out a symbolic link and a submodule. A link is indexed through
    its target when that is in the tree, and a submodule is another
    repository. Raise ``FileSourceError``, with *url* as the server, for
    a tree that is not whole, and for one past a limit.
    """
    files: dict[str, str] = {}
    count = characters = 0
    # The folder that the loop reads, and each folder above it, each with
    # its path and the entries that are left.
    open_folders = [("", _entries(url, objects, top))]
    while open_folders:
        prefix, entries = open_folders[-1]
        for mode, name, oid in entries:
            path = prefix + name
            count += 1
            characters += len(path)
            if count > limits.TREE_ENTRIES:
                raise limits.TooLarge(
                    f"{url} sent a tree of more than {limits.TREE_ENTRIES} entries, "
                    f"the most that ish lists"
                )
            if characters > limits.PATH_CHARACTERS:
                raise limits.TooLarge(
                    f"{url} sent a tree whose paths hold more than "
                    f"{limits.PATH_CHARACTERS} characters, the most that ish lists"
                )
            if mode == _FOLDER_MODE:
                if len(open_folders) > limits.TREE_DEPTH:
                    raise limits.TooLarge(
                        f"{url} sent a tree of more than {limits.TREE_DEPTH} folders "
                        f"one inside another, the most that ish lists"
                    )
                open_folders.append((f"{path}/", _entries(url, objects, oid)))
                break
            if mode in _FILE_MODES:
                files[path] = oid
        else:
            open_folders.pop()
    return files


def _entries(
    url: str, objects: Mapping[str, GitObject], tree: str
) -> Iterator[tuple[bytes, str, str]]:
    """Yield the mode, the name, and the object id of each entry of *tree*."""
    found = objects.get(tree)
    if found is None or found.kind != TREE:
        raise FileSourceError(f"{url} sent no tree {tree}")
    data, offset = found.data, 0
    while offset < len(data):
        space = data.find(b" ", offset)
        nul = data.find(b"\0", space + 1)
        if space < 0 or nul < 0 or nul + 21 > len(data):
            raise FileSourceError(f"{url} sent a damaged tree {tree}")
        name = data[space + 1 : nul].decode("utf-8", "surrogateescape")
        yield data[offset:space], name, data[nul + 1 : nul + 21].hex()
        offset = nul + 21
