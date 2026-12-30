"""Read the address that names a tree of pages of a wiki.

``https://wiki.example.com/spaces/DEMO/pages/12345/Handbook`` names page
12345 and each page below it. The title at the end says nothing.
``https://wiki.example.com/spaces/DEMO`` names each page of a space. The
site is the text before ``/spaces/``, with the context path of the wiki.

Only the form counts. So the address also serves a wiki whose pages show
another one in a browser.
"""

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from ish.application.ports.file_source import FileSourceError
from ish.domain.address import shown_url

# A host that is safe between the quotes of a shell command, with its port.
_HOST = re.compile(r"[\w.-]+(?::[0-9]{1,5})?")
_TREE = re.compile(
    r"(?P<context>.*?)/spaces/(?P<space>[^/]+)"
    r"(?:/pages/(?P<root>[1-9][0-9]{0,18})(?:/.*)?|(?:/overview)?/?)"
)
# The key of a space, or of the space of a person. It holds no quote, so it
# ends no text of a query.
_KEY = re.compile(r"\w+|~[\w.@+-]+")
# Where the context path ends in an address of any form.
_CONTEXT = re.compile(r"/(?:spaces|display|pages|x)(?:/.*)?\Z")


@dataclass(frozen=True, slots=True)
class Tree:
    """A tree of pages.

    Attributes:
        site: The address of the wiki, with its context path and no slash
            at the end.
        space: The key of the space.
        root: The number of the page at the top, or "" for the whole space.
    """

    site: str
    space: str
    root: str = ""

    @property
    def address(self) -> str:
        """The address of the tree, the same one for each way to write it."""
        below = f"/pages/{self.root}" if self.root else ""
        return f"{self.site}/spaces/{self.space}{below}"

    def page(self, number: str) -> str:
        """Return the web address of page *number*."""
        return f"{self.site}/pages/viewpage.action?pageId={number}"


def tree_of(url: str, revision: str = "") -> Tree:
    """Return the tree that *url* names.

    Raise ``FileSourceError`` with the form to write for each other address,
    and for a *revision*. A query of a URL also reads as a revision. Plain
    http is an error, because it would send the token in the clear.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        raise _wrong("", "", "ish cannot read the address that it has now.") from None
    host = parts.netloc.rpartition("@")[2].lower()
    if not _HOST.fullmatch(host):
        host = ""
    found = _TREE.fullmatch(parts.path)
    space = unquote(found["space"]) if found else ""
    if not host or not found or parts.scheme != "https" or not _KEY.fullmatch(space):
        context = _CONTEXT.sub("", parts.path)
        context = "" if context == parts.path else context
        raise _wrong(host, context, f"ish cannot read {shown_url(url)} as a wiki.")
    if revision:
        raise _wrong(
            host,
            found["context"],
            "It takes no revision and no query, because ish reads the newest "
            "version of each page.",
        )
    return Tree(f"https://{host}{found['context']}", space, found["root"] or "")


def _wrong(host: str, context: str, reason: str) -> FileSourceError:
    """Return the error of an address, which gives the form before *reason*."""
    form = f"confluence+https://{host or 'HOST'}{context}/spaces/KEY"
    return FileSourceError(
        f"Write the url of a wiki as {form}/pages/NUMBER for a page and each page "
        f"below it, or {form} for a whole space. The address of the page information "
        f"has the number of a page. {reason}"
    )
