"""A wiki in memory that answers as the REST API of Confluence does.

It stands behind the opener of a source, so a test sends no request to a
network. It knows the queries and the fields that the source asks for, and
raises an error for any other. It gives a field only to a request that
expands it, as the real server does.
"""

import io
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

from ish.adapters import _http

SITE = "https://wiki.example.com"
SPACE = f"{SITE}/spaces/DEMO"
TREE = f"{SPACE}/pages/12345/Handbook"
TOKEN = "made-up-token"

# What a test puts in the place of an answer.
Answer = bytes | Exception | None

_BELOW = re.compile(r"\(ancestor = (\d+) or id = \1\) and type = page")
_IN_SPACE = re.compile(r'space = "([^"]+)" and type = page')
_BY_NUMBER = re.compile(r"id in \((\d+(?:, \d+)*)\)")
_NEWEST = " order by lastmodified desc"


def keeps(url: str) -> tuple[str, str]:
    """Give the token as git does."""
    return "confluence", TOKEN


def refusal(code: int, reason: str = "No", **headers: str) -> urllib.error.HTTPError:
    """Return the error of a request that the server answers with *code*."""
    message = Message()
    for name, value in headers.items():
        message[name] = value
    return urllib.error.HTTPError(SITE, code, reason, message, io.BytesIO())


@dataclass
class WikiPage:
    """One page, with the title and the storage format of each version."""

    number: str
    versions: list[tuple[str, str]]
    parent: str = ""
    space: str = "DEMO"
    status: str = "current"
    saved: int = 0
    """The number of the save that made its newest version, over all pages."""

    @property
    def title(self) -> str:
        return self.versions[-1][0]


@dataclass
class FakeWiki:
    """Hold pages, answer each request, and note it.

    Attributes:
        asked: Each request in a few words, such as ``search 0`` for the
            part of a listing from its start, ``newest`` for the pages that
            somebody saved last, ``batch 12346 12347`` for the texts of
            these pages, or ``page 12347``.
        instead: Return what to answer in place of the real answer, from the
            words of a request. None gives the real one.
        change: Change the real answer to the request of some words.
        most: The most pages of one part of a listing.
        lost: The pages that the search index lacks, while the wiki has them.
    """

    site: str = SITE
    pages: dict[str, WikiPage] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    requests: list[urllib.request.Request] = field(default_factory=list)
    instead: Callable[[str], Answer] = lambda words: None
    change: Callable[[str, dict[str, Any]], object] = lambda words, answer: None
    most: int = 200
    lost: set[int] = field(default_factory=set)
    saves: int = 0

    def add(
        self, number: int, title: str, body: str = "<p>Text.</p>", parent: int = 0
    ) -> None:
        """Add a page below *parent*, or at the top of the space."""
        above = str(parent) if parent else ""
        page = WikiPage(str(number), [(title, body)], above)
        self.pages[str(number)] = self._saved(page)

    def edit(self, number: int, body: str = "", title: str = "") -> None:
        """Save a new version of a page."""
        page = self.pages[str(number)]
        old_title, old_body = page.versions[-1]
        page.versions.append((title or old_title, body or old_body))
        self._saved(page)

    def _saved(self, page: WikiPage) -> WikiPage:
        self.saves += 1
        page.saved = self.saves
        return page

    def move(self, number: int, parent: int) -> None:
        """Put a page below *parent*. The search does not give it as a new one."""
        self.pages[str(number)].parent = str(parent)

    def remove(self, number: int) -> None:
        """Delete a page. The pages below it move up to its parent."""
        gone = self.pages.pop(str(number))
        for page in self.pages.values():
            if page.parent == gone.number:
                page.parent = gone.parent

    def count(self, start: str) -> int:
        """Return how many requests start with the words *start*."""
        return sum(words.startswith(start) for words in self.asked)

    def __call__(
        self,
        request: urllib.request.Request,
        timeout: float,
        limit: int,
        *,
        body_seconds: float | None = None,
    ) -> bytes:
        assert timeout and body_seconds
        assert request.get_method() == "GET"
        address = urlsplit(request.full_url)
        query = dict(parse_qsl(address.query, strict_parsing=True))
        place = request.full_url.partition("?")[0].removeprefix(f"{self.site}/rest/api")
        words, answer = self._route(place, query)
        self.asked.append(words)
        self.requests.append(request)
        given = self.instead(words)
        if isinstance(given, Exception):
            raise given
        if given is None:
            if request.get_header("Authorization") != f"Bearer {TOKEN}":
                raise refusal(401)
            real = answer()
            self.change(words, real)
            given = json.dumps(real).encode()
        if len(given) > limit:
            raise _http.TooLarge(limit)
        return given

    def _route(
        self, place: str, query: dict[str, str]
    ) -> tuple[str, Callable[[], dict[str, Any]]]:
        """Return the words of a request, and what makes its answer."""
        if place == "/content/search":
            if batch := _BY_NUMBER.fullmatch(query["cql"]):
                numbers = batch[1].split(", ")
                assert len(numbers) <= int(query["limit"])
                return " ".join(["batch", *numbers]), lambda: self._search(query)
            newest = query["cql"].endswith(_NEWEST)
            words = "newest" if newest else f"search {query.get('start', 0)}"
            return words, lambda: self._search(query)
        if found := re.fullmatch(r"/content/(\d+)", place):
            words = f"page {found[1]}"
            if "version" in query:
                assert query["status"] == "historical"
                words += f" version {query['version']}"
            if "body.storage" not in query.get("expand", ""):
                words += " bare"
            return words, lambda: self._page(found[1], query)
        if found := re.fullmatch(r"/space/([^/]+)/content/page", place):
            return f"space {found[1]}", lambda: self._space(found[1])
        raise AssertionError(f"the source asked for {place}")

    def _search(self, query: dict[str, str]) -> dict[str, Any]:
        cql = query["cql"].removesuffix(_NEWEST)
        if below := _BELOW.fullmatch(cql):
            held = [p for p in self.pages.values() if below[1] in self._chain(p)]
        elif space := _IN_SPACE.fullmatch(cql):
            held = [p for p in self.pages.values() if p.space == space[1]]
        elif batch := _BY_NUMBER.fullmatch(cql):
            numbers = batch[1].split(", ")
            held = [p for p in self.pages.values() if p.number in numbers]
        else:
            raise AssertionError(f"the source asked for {cql}")
        held = [page for page in held if page.status == "current"]
        held = [page for page in held if int(page.number) not in self.lost]
        if query["cql"].endswith(_NEWEST):
            held.sort(key=lambda page: page.saved, reverse=True)
        start = int(query.get("start", 0))
        size = min(int(query["limit"]), self.most)
        part = held[start : start + size]
        links = {"base": self.site, "context": "", "self": "https://other.example.com"}
        if start + size < len(held):
            links["next"] = "https://other.example.com/rest/api/content/search?start=1"
        return {
            "results": [self._entry(page, query.get("expand", "")) for page in part],
            "start": start,
            "limit": size,
            "size": len(part),
            "totalSize": len(held),
            "_links": links,
        }

    def _page(self, number: str, query: dict[str, str]) -> dict[str, Any]:
        page = self.pages.get(number)
        if page is None:
            raise refusal(404)
        version = int(query.get("version", len(page.versions)))
        if version > len(page.versions):
            raise refusal(404)
        entry = self._entry(page, query.get("expand", ""), version)
        return {**entry, "status": "historical"} if "version" in query else entry

    def _space(self, key: str) -> dict[str, Any]:
        held = [page for page in self.pages.values() if page.space == key]
        if key != "DEMO":
            raise refusal(404)
        return {
            "results": [self._entry(page, "") for page in held[:1]],
            "_links": {"self": quote(key)},
        }

    def _entry(self, page: WikiPage, expand: str, version: int = 0) -> dict[str, Any]:
        """Return *page* as an answer holds it, with the fields that *expand* names."""
        number = version or len(page.versions)
        title, body = page.versions[number - 1]
        entry: dict[str, Any] = {
            "id": page.number,
            "type": "page",
            "status": page.status,
            "title": title,
        }
        for name in filter(None, expand.split(",")):
            if name == "version":
                entry["version"] = {"number": number, "when": "2026-12-30T10:00:00Z"}
            elif name == "ancestors":
                above = [self.pages[each] for each in self._chain(page)[:-1]]
                entry["ancestors"] = [
                    {"id": each.number, "type": "page", "title": each.title}
                    for each in above
                ]
            elif name == "space":
                entry["space"] = {"id": 7, "key": page.space, "name": "Demo"}
            elif name == "body.storage":
                entry["body"] = {"storage": {"value": body}}
            else:
                raise AssertionError(f"the source expanded {name}")
        return entry

    def _chain(self, page: WikiPage) -> list[str]:
        """Return the number of each page above *page*, from the top, then its own."""
        chain = [page.number]
        while above := self.pages[chain[0]].parent:
            chain.insert(0, above)
        return chain


def handbook() -> FakeWiki:
    """Return a wiki with the home page of a space, and a tree of four pages."""
    wiki = FakeWiki()
    wiki.add(12000, "DEMO Home")
    wiki.add(12001, "Other notes", parent=12000)
    wiki.add(12345, "Handbook", "<p>Start here.</p>", parent=12000)
    wiki.add(12346, "Install guide", "<p>Unpack the board.</p>", parent=12345)
    wiki.add(12347, "Flash the board", "<p>Hold the button.</p>", parent=12346)
    wiki.add(12348, "Watchdog", "<p>It resets the chip.</p>", parent=12345)
    return wiki


HANDBOOK = {
    "Handbook (12345).md",
    "Install guide (12346).md",
    "Install guide/Flash the board (12347).md",
    "Watchdog (12348).md",
}
"""The files of the tree of ``handbook()``."""
