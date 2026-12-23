"""Read the ``sources`` option: the places a search reads by name.

Each entry names a source and gives either the URL of a repository or
a directory on this machine. ish indexes the tree of a URL with no
checkout, and an entry with a URL may name a revision and the page that
shows a file of it. ish indexes a directory where it is. An entry may
give labels, which a search filters on and which never change what is
indexed. The scheme of the URL says
which server holds it: ``svn://``, ``svn+ssh://``, and ``svn+`` before
another scheme name Subversion, and any other URL names git. A tree with
no revision follows the newest commit, and a tree with one stays at it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ish.domain.address import words_of

OPTION = "sources"
SEPARATOR = "="

# A name is a relative path on this machine. A "/" puts a source in a
# folder, such as "hwe/fw-specs", and no part starts with a dot.
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_NAME = re.compile(rf"{_PART}(/{_PART})*")
# Labels follow the name after a colon, such as "hwe/fw:hwe,specs".
LABELS = ":"
_LABEL = re.compile(_PART)
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")


@dataclass(frozen=True, slots=True)
class NamedSource:
    """One source: its name, and its URL with the revision and the page, or its path.

    *link* is a template of the web page of a file, with ``{path}``,
    ``{start}``, and ``{end}``, or "" to let ish work it out. *path* is
    a directory on this machine, for a source with no URL. *labels*
    name what the source holds, for the ``label:`` filter.
    """

    name: str
    url: str = ""
    revision: str = ""
    link: str = ""
    path: str = ""
    labels: tuple[str, ...] = ()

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


def parse_abouts(entries: Sequence[str]) -> dict[str, str]:
    """Return the sentence of each source that ``NAME=TEXT`` entries give.

    A later entry for one name wins, as a later file does.
    """
    found: dict[str, str] = {}
    for entry in entries:
        name, separator, text = entry.partition(SEPARATOR)
        if separator and name.strip() and text.strip():
            found[name.strip()] = text.strip()
    return found


def parse_sources(entries: Sequence[str]) -> tuple[NamedSource, ...]:
    """Return one source for each ``NAME=URL[=REVISION[=LINK]]`` or ``NAME=PATH``.

    ``NAME:LABEL,LABEL`` in place of the name gives the labels. The link
    comes last, so it may hold the separator, as a query of a
    URL does. A value with a scheme is a URL, and one that starts with
    ``/`` or ``~`` is a directory. A name may put the source in a
    folder, as ``hwe/fw-specs`` does. Raise ``ValueError`` that names
    the option for an entry with no name, a name that cannot name a
    directory, a name used twice, a source inside another source, a
    value that is neither a URL nor a whole path, a path with a
    revision or a link, or a label that is not one word. The error shows
    no password of a URL, wherever the entry holds that URL.
    """
    parsed: list[NamedSource] = []
    for entry in entries:
        fields = [part.strip() for part in entry.split(SEPARATOR, 3)]
        named, where, revision, link = [*fields, "", "", ""][:4]
        name, _colon, listed = named.partition(LABELS)
        # A URL with no name before it reads as a name and its labels.
        if "://" in named or not _NAME.fullmatch(name):
            raise ValueError(
                f"The {OPTION!r} option has an entry with no usable name: "
                f"{words_of(entry)!r}. "
                f"A name holds letters, digits, '_', '.', and '-', and '/' puts "
                f"the source in a folder. Write it as 'NAME{SEPARATOR}URL', "
                f"'NAME{SEPARATOR}URL{SEPARATOR}REVISION', or 'NAME{SEPARATOR}PATH'."
            )
        labels = _labels(name, listed)
        url = where if _scheme(where) else ""
        path = "" if url else _directory(name, where)
        if path and (revision or link):
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} gives a revision or a "
                f"link to a path. Only a source with a URL takes them."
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
        parsed.append(NamedSource(name, url, revision, link, path, labels))
    return tuple(parsed)


def _labels(name: str, listed: str) -> tuple[str, ...]:
    """Return each label of *listed*, a list joined by commas, once.

    Raise ``ValueError`` for a label that is not one word. The error does
    not show it, because it can be a part of a URL with a password.
    """
    labels = [label.strip() for label in listed.split(",") if label.strip()]
    if not all(_LABEL.fullmatch(label) for label in labels):
        raise ValueError(
            f"The {OPTION!r} option entry {name!r} has a label that is not one "
            f"word. A label holds letters, digits, '_', '.', and '-'."
        )
    return tuple(dict.fromkeys(labels))


def _directory(name: str, where: str) -> str:
    """Return *where* as the whole path of a directory, with ``~`` expanded.

    Raise ``ValueError`` for a value that is neither a URL nor a whole
    path. A relative path would name a place that moves with the
    directory each command starts in. The error does not show the value,
    because a URL with no scheme can hold a password too.
    """
    if where.startswith(("/", "~")):
        return str(Path(where).expanduser())
    raise ValueError(
        f"The {OPTION!r} option entry {name!r} has no URL with a scheme, "
        f"such as https:// or svn://, and no whole path that starts with "
        f"'/' or '~'."
    )
