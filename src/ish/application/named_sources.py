"""Read the ``sources`` option: the places a search reads by name.

Each entry names a source, gives the URL of its repository, and may
name a revision and the page that shows a file of it. ish indexes the
tree of the URL with no checkout. The scheme of the URL says
which server holds it: ``svn://``, ``svn+ssh://``, and ``svn+`` before
another scheme name Subversion, and any other URL names git. A tree with
no revision follows the newest commit, and a tree with one stays at it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

OPTION = "sources"
SEPARATOR = "="

# A name is a relative path on this machine. A "/" puts a source in a
# folder, such as "hwe/fw-specs", and no part starts with a dot.
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_NAME = re.compile(rf"{_PART}(/{_PART})*")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")


@dataclass(frozen=True, slots=True)
class NamedSource:
    """One source on a server: its name, its URL, the revision, and its page.

    *link* is a template of the web page of a file, with ``{path}``,
    ``{start}``, and ``{end}``, or "" to let ish work it out.
    """

    name: str
    url: str
    revision: str = ""
    link: str = ""

    @property
    def kind(self) -> str:
        """Return the server that holds the source: ``svn`` or ``git``."""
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


def parse_sources(entries: Sequence[str]) -> tuple[NamedSource, ...]:
    """Return one source for each ``NAME=URL[=REVISION[=LINK]]`` of *entries*.

    The link comes last, so it may hold the separator, as a query of a
    URL does. A name may put the source in a folder, as ``hwe/fw-specs``
    does. Raise ``ValueError`` that names the option for an entry with
    no name, a name that cannot name a directory, a name used twice, a
    source inside another source, or a URL with no scheme.
    """
    parsed: list[NamedSource] = []
    for entry in entries:
        fields = [part.strip() for part in entry.split(SEPARATOR, 3)]
        name, url, revision, link = [*fields, "", "", ""][:4]
        if not _NAME.fullmatch(name):
            raise ValueError(
                f"The {OPTION!r} option has an entry with no usable name: {entry!r}. "
                f"A name holds letters, digits, '_', '.', and '-', and '/' puts "
                f"the source in a folder. Write it as "
                f"'NAME{SEPARATOR}URL' or 'NAME{SEPARATOR}URL{SEPARATOR}REVISION'."
            )
        if not _scheme(url):
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} has no URL with a scheme, "
                f"such as https:// or svn://: {url!r}."
            )
        if any(tree.name == name for tree in parsed):
            raise ValueError(f"The {OPTION!r} option names {name!r} twice.")
        # A folder holds sources, and a source holds files. One name
        # cannot be both, or a file would belong to two sources.
        for tree in parsed:
            outer, inner = sorted((tree.name, name), key=len)
            if inner.startswith(outer + "/"):
                raise ValueError(
                    f"The {OPTION!r} option puts the source {inner!r} inside "
                    f"the source {outer!r}. Give one of them another name."
                )
        parsed.append(NamedSource(name, url, revision, link))
    return tuple(parsed)
