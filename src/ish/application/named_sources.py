"""Read the ``sources`` option: the places a search reads by name.

Each entry names a source and gives either the URL of a repository or
a directory on this machine. ish indexes the tree of a URL with no
checkout, and an entry with a URL may name a revision and the page that
shows a file of it. ish indexes a directory where it is. An entry may
give labels, which a search filters on and which never change what is
indexed. The scheme of the URL says
which server holds it: ``svn://``, ``svn+ssh://``, and ``svn+`` before
another scheme name Subversion, and ``confluence+`` before ``https://``
names a Confluence wiki. An extension adds a kind, such as ``wiki``, which
``wiki://`` and ``wiki+`` before another scheme name. Any other URL names
git. A tree with no revision follows the newest commit, and a tree with one
stays at it. A wiki takes no revision.
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ish.domain.address import quoted_entry
from ish.domain.labels import is_label

OPTION = "sources"
SEPARATOR = "="

# A name is a relative path on this machine. A "/" puts a source in a
# folder, such as "hwe/fw-specs", and no part starts with a dot.
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_NAME = re.compile(rf"{_PART}(/{_PART})*")
# Labels follow the name after a colon, such as "hwe/fw:hwe,specs".
LABELS = ":"
# The kinds that ish reads with no extension.
_BUILT_IN = ("svn", "git", "confluence")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")
# A password in the user part of a URL. The colon before it can be
# percent-encoded. In the second form, a "/", "?", or "#" of the password
# ends the host too early, and the text after the colon is no port and no
# drive letter of a file. A password that starts with digits and one of
# these reads as a port.
_PASSWORD = re.compile(
    r"""://+(?:
        [^/?#]*(?::|%3A)[^/?#]*@
        | [^/?#:\[]*(?::|%3A)(?!\d+[/?#=]|(?<=file:///[A-Z]:)/).*@
    )""",
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)
# What a browser skips before the user part of a link: the scheme, and any
# run of slashes and backslashes, or none.
_LINK_START = re.compile(r"(?:https?:)?[/\\\s]*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NamedSource:
    """One source: its name, and its URL with the revision and the page, or its path.

    *link* is a template of the web page of a file, or "" to let ish work
    it out. It holds ``{path}`` or ``{number}``, and may hold ``{start}``
    and ``{end}``. *path* is a directory on this machine, for a source
    with no URL. *labels* name what the source holds, for the ``label:``
    filter. *kinds* names the kinds of the extensions, which the scheme of
    the URL can name.
    """

    name: str
    url: str = ""
    revision: str = ""
    link: str = ""
    path: str = ""
    labels: tuple[str, ...] = ()
    kinds: Collection[str] = field(default=(), compare=False, repr=False)

    @property
    def kind(self) -> str:
        """Return what reads the source: a kind that ish has, or one of *kinds*."""
        return server_of(self.url, self.kinds)[0]

    @property
    def address(self) -> str:
        """Return the URL its client reads, without the prefix of its kind."""
        return server_of(self.url, self.kinds)[1]


def server_of(url: str, kinds: Collection[str] = ()) -> tuple[str, str]:
    """Return the kind that the scheme of *url* names, and the address to read.

    The scheme is a kind, or a kind with ``+`` before another scheme. The
    address leaves that prefix out. *kinds* names the kinds of the
    extensions. A URL that names no kind is an address of git.
    Subversion reads ``svn+ssh://`` itself, so that one stays, and
    ``git+ssh://`` stays too.
    """
    scheme = _scheme(url)
    prefix, plus, inner = scheme.partition("+")
    if prefix not in _BUILT_IN and prefix not in kinds:
        return "git", url
    if not plus or (inner == "ssh" and prefix in _BUILT_IN):
        return prefix, url
    return prefix, inner + url[len(scheme) :]


def may_be_of_a_package(url: str) -> bool:
    """Return True when the scheme of *url* can name the kind of an extension.

    Only the packages say which kinds they give. A program that starts for each
    key asks here first, because to read a package costs more than the rest of
    its work.
    """
    prefix = _scheme(url).partition("+")[0]
    return prefix not in {"", "http", "https", *_BUILT_IN}


def _scheme(url: str) -> str:
    """Return the scheme of *url* in lower case, or "" for none."""
    found = _SCHEME.match(url)
    return found.group(1).lower() if found else ""


def parse_texts(entries: Sequence[str]) -> dict[str, str]:
    """Return the text of each source that ``NAME=TEXT`` entries give.

    ``source_about`` and ``source_credit`` hold such entries.

    A later entry for one name wins, as a later file does.
    """
    found: dict[str, str] = {}
    for entry in entries:
        name, separator, text = entry.partition(SEPARATOR)
        if separator and name.strip() and text.strip():
            found[name.strip()] = text.strip()
    return found


def parse_sources(
    entries: Sequence[str], kinds: Collection[str] | None = None
) -> tuple[NamedSource, ...]:
    """Return one source for each ``NAME=URL[=REVISION[=LINK]]`` or ``NAME=PATH``.

    ``NAME:LABEL,LABEL`` in place of the name gives the labels. The link
    comes last, so it may hold the separator, as a query of a
    URL does. A value with a scheme is a URL, and one that starts with
    ``/`` or ``~`` is a directory. A name may put the source in a
    folder, as ``hwe/fw-specs`` does. Raise ``ValueError`` that names
    the option for an entry with no name, a name that cannot name a
    directory, a name used twice, a source inside another source, a
    value that is neither a URL nor a whole path, a path that ish cannot
    use, a path with a revision or a link, a label that is not one
    word, or a password in the URL or the link. The error shows no
    password of a URL, wherever the entry holds that URL.

    *kinds* names the kinds of the extensions. With it, also raise for a
    URL whose scheme has a prefix that names no kind. A caller that reads
    only names and labels gives None, which checks no prefix.
    """
    parsed: list[NamedSource] = []
    for number, entry in enumerate(entries, start=1):
        fields = [part.strip() for part in entry.split(SEPARATOR, 3)]
        named, where, revision, link = [*fields, "", "", ""][:4]
        name, _colon, listed = named.partition(LABELS)
        # A URL with no name before it reads as a name and its labels.
        if "://" in named or not _NAME.fullmatch(name):
            raise ValueError(
                f"The {OPTION!r} option has an entry with no usable name, "
                f"number {number}{quoted_entry(entry)}. "
                f"A name holds letters, digits, '_', '.', and '-', and '/' puts "
                f"the source in a folder. Write it as 'NAME{SEPARATOR}URL', "
                f"'NAME{SEPARATOR}URL{SEPARATOR}REVISION', or 'NAME{SEPARATOR}PATH'."
            )
        labels = _labels(name, listed)
        url = where if _scheme(where) else ""
        path = "" if url else _directory(name, where)
        prefix, plus, _inner = _scheme(url).partition("+")
        if kinds is not None and plus and prefix not in {*_BUILT_IN, *kinds}:
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} has a URL that starts with "
                f"'{prefix}+', and ish has no source of the kind {prefix!r}. "
                f"Install the package that gives it, and name it in the 'extensions' "
                f"option."
            )
        if url:
            _refuse_password(name, entry.partition(SEPARATOR)[2].strip(), link)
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
        parsed.append(NamedSource(name, url, revision, link, path, labels, kinds or ()))
    return tuple(parsed)


def _in_link(link: str) -> bool:
    """Return whether a browser finds a password in *link*.

    A browser reads ``https:user@host`` and ``//user@host`` as an address
    too, and it reads a backslash as a slash.
    """
    rest = _LINK_START.sub("", link, count=1)
    if rest != link or "://" not in link:
        link = f"://{rest}"
    return _PASSWORD.search(link) is not None


def _refuse_password(name: str, value: str, link: str) -> None:
    """Raise ``ValueError`` when the URL or the *link* of a source holds a password.

    A program gets the URL on its command line, which each user of the
    machine can read. A browser, a reply, and a model get the link. *value*
    is the whole entry after the name, because a password can hold the
    separator. A user name alone passes, because it chooses the login.
    """
    if _in_link(link):
        raise ValueError(
            f"The {OPTION!r} option entry {name!r} has a password in its link. "
            f"Remove it, because each reader of a result sees the link."
        )
    if not _PASSWORD.search(value):
        return
    kind, plus, inner = _scheme(value).partition("+")
    if (kind, inner) == ("svn", "ssh"):
        advice = (
            "Remove it, and sign in with an SSH key, because svn keeps no password "
            "of ssh."
        )
    elif kind == "svn":
        bare = ", with no 'svn+' before the URL" if plus else ""
        advice = (
            f"Remove it, and run 'svn info URL' once in a terminal{bare}. svn asks "
            f"for the password and keeps it."
        )
    elif kind in ("git", "http", "https"):
        advice = (
            "Remove it, and save the login in a credential helper of git, such as "
            "with 'git credential approve'."
        )
    elif kind == "confluence":
        advice = (
            "Remove it, and save a personal access token of the wiki in git. The "
            "error of a refresh with no token shows the command."
        )
    else:
        advice = (
            "Remove it, and save the login where the package of the source reads it."
        )
    raise ValueError(
        f"The {OPTION!r} option entry {name!r} has a password in its URL. {advice}"
    )


def _labels(name: str, listed: str) -> tuple[str, ...]:
    """Return each label of *listed*, a list joined by commas, once.

    Raise ``ValueError`` for a label that is not one word. The error does
    not show it, because it can be a part of a URL with a password.
    """
    labels = [label.strip() for label in listed.split(",") if label.strip()]
    if not all(is_label(label) for label in labels):
        raise ValueError(
            f"The {OPTION!r} option entry {name!r} has a label that is not one "
            f"word. A label holds letters, digits, '_', '.', and '-'."
        )
    return tuple(dict.fromkeys(labels))


def _directory(name: str, where: str) -> str:
    """Return *where* as the whole path of a directory, with ``~`` expanded.

    Raise ``ValueError`` for a value that is neither a URL nor a whole
    path, that holds a null character, or whose home directory ish cannot
    find. A relative path would name a place that moves with the
    directory each command starts in. The error does not show the value,
    because a URL with no scheme can hold a password too.
    """
    if where.startswith(("/", "~")):
        if "\0" in where:
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} has a path with a null "
                f"character. No path holds one."
            )
        try:
            return str(Path(where).expanduser())
        except RuntimeError as exc:
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} starts with '~', and "
                f"this machine has no such home directory. Write '~/' for your "
                f"own home directory, or give the whole path."
            ) from exc
    raise ValueError(
        f"The {OPTION!r} option entry {name!r} has no URL with a scheme, "
        f"such as https:// or svn://, and no whole path that starts with "
        f"'/' or '~'."
    )
