"""Say where ish starts a program that reads the directory it starts in.

An installer reads a config file of its working directory, git reads the
config of the repository there, and Python looks there for a module. That
directory is often a tree that a person did not write.
"""

import sys
from pathlib import Path


def outside_every_tree() -> str:
    """Return the root of the disk that holds ish, which is no tree to search."""
    return Path(sys.prefix).anchor
