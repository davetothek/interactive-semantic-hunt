"""Decide whether a name that a server gives can name a file in its folder."""


def is_name(name: str) -> bool:
    """Return True when *name* can name one file or folder in its folder.

    A name of another form gives a path that leaves its folder, or that
    another file has too.
    """
    return name not in ("", ".", "..") and "/" not in name
