"""Limit what ish reads from a git server.

The server decides how long an answer is, how far a pack expands, and
how many files a tree names. Each limit bounds the memory and the time
that one answer can take. A repository of a million files stays under
each of them. An answer past a limit raises ``TooLarge``, and no
limit shortens a listing, because the index drops a file that a listing
leaves out.
"""

from ish.application.ports.file_source import FileSourceError

# The largest object of a pack, and the largest object of Git LFS. It
# keeps one file from filling the memory.
OBJECT_BYTES = 512 * 1024 * 1024
# The most bytes of one fetch, as the server sends them, and again as
# its objects expand. It stops a small pack that expands without end, and
# a chain of deltas that each make a larger object. It holds the largest
# object, and the trees of a commit of millions of files.
PACK_BYTES = 2 * OBJECT_BYTES
# The most objects of one pack. Python spends about 500 bytes on each
# object, even on an empty one, so the size of the pack does not bound them.
PACK_OBJECTS = 1_000_000
# The most instructions of the deltas of one pack. An instruction can make
# one byte, and Python spends about the same time on it as on one that
# makes many, so the size of the objects does not bound the time.
DELTA_INSTRUCTIONS = 10_000_000
# The most bytes of the abilities of a server, and of its list of refs.
# It holds about 200,000 refs, and ish asks only for those of one name.
REFS_BYTES = 16 * 1024 * 1024
# The most bytes of a batch answer of Git LFS. It names at most 64
# objects, each with an address and a few headers.
BATCH_BYTES = 4 * 1024 * 1024
# The most entries of one listing. Folders can share one tree, so the size
# of a pack does not bound them. A listing takes about 300 bytes for each
# entry beside its path.
TREE_ENTRIES = 2_000_000
# The most bytes that the paths of one listing take in memory. A deep tree
# repeats the names of its folders in each path below them. One character
# outside the basic plane makes each character of its path take 4 bytes.
PATH_BYTES = 256 * 1024 * 1024
# The most folders one inside another. git stops at the same depth.
TREE_DEPTH = 2048


class TooLarge(FileSourceError):
    """A server sent more than a limit of this module allows."""


def megabytes(size: int) -> str:
    """Return *size* in MB, for a message that names a limit."""
    return f"{size / 2**20:g} MB"
