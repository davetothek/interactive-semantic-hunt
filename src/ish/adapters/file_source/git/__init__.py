"""A tree of a git repository, read over HTTP with version 2 of the protocol.

``source.py`` lists and reads the tree. ``_protocol.py`` writes and reads
the lines of the protocol, ``_pack.py`` reads a pack in memory, and
``_transport.py`` sends a request, with the credential git keeps.
``_lfs.py`` reads the files that the repository keeps in Git LFS.
"""

from ish.adapters.file_source.git.source import GitSource

__all__ = ["GitSource"]
