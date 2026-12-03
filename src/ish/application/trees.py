"""Read the ``trees`` option: trees on a server that ish indexes without a checkout.

Each entry names a tree, gives the URL of its repository, and may name a
revision. The scheme of the URL says which server holds it: ``svn://``,
``svn+ssh://``, and ``svn+`` before another scheme name Subversion, and
any other URL names git. A tree with no revision follows the newest
commit, and a tree with one stays at it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

OPTION = "trees"
SEPARATOR = "="

# A name is the last part of a path on this machine, so it holds no
# separator and starts with no dot.
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")


@dataclass(frozen=True, slots=True)
class Tree:
    """One tree on a server: its name, its URL, and the revision to read."""

    name: str
    url: str
    revision: str = ""

    @property
    def kind(self) -> str:
        """Return the server that holds the tree: ``svn`` or ``git``."""
        scheme = _scheme(self.url)
        return "svn" if scheme == "svn" or scheme.startswith("svn+") else "git"

    @property
    def address(self) -> str:
        """Return the URL its client reads, without the ``svn+`` or ``git+`` prefix.

        Subversion reads ``svn+ssh://`` itself, so that one stays.
        """
        scheme = _scheme(self.url)
        for prefix in ("svn+", "git+"):
            inner = scheme.removeprefix(prefix)
            if scheme.startswith(prefix) and inner != "ssh":
                return inner + self.url[len(scheme) :]
        return self.url


def _scheme(url: str) -> str:
    """Return the scheme of *url* in lower case, or "" for none."""
    found = _SCHEME.match(url)
    return found.group(1).lower() if found else ""


def parse_trees(entries: Sequence[str]) -> tuple[Tree, ...]:
    """Return one tree for each ``NAME=URL`` or ``NAME=URL=REVISION`` of *entries*.

    Raise ``ValueError`` that names the option for an entry with no
    name, a name that cannot name a directory, a name used twice, or a
    URL with no scheme.
    """
    parsed: list[Tree] = []
    for entry in entries:
        name, _, rest = entry.partition(SEPARATOR)
        url, _, revision = rest.partition(SEPARATOR)
        name, url, revision = name.strip(), url.strip(), revision.strip()
        if not _NAME.fullmatch(name):
            raise ValueError(
                f"The {OPTION!r} option has an entry with no usable name: {entry!r}. "
                f"A name holds letters, digits, '_', '.', and '-'. Write it as "
                f"'NAME{SEPARATOR}URL' or 'NAME{SEPARATOR}URL{SEPARATOR}REVISION'."
            )
        if not _scheme(url):
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} has no URL with a scheme, "
                f"such as https:// or svn://: {url!r}."
            )
        if any(tree.name == name for tree in parsed):
            raise ValueError(f"The {OPTION!r} option names {name!r} twice.")
        parsed.append(Tree(name, url, revision))
    return tuple(parsed)
