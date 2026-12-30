"""Write what a server says, and its address, into a message that is safe to show.

A message of a source reaches a terminal, a log, and the reply of a tool.
A server chooses its own words, so they can hold control characters. They
can also quote the address of a request, and an address can hold a
password or a token.

A person can write a password with any character in it, so no rule finds
its end in each address. Where two readings are possible, these functions
cut too much. The mark ``...`` shows such a cut.

A credit is another case. A person writes it for each reader to see, and a
license asks for its words, so ``credit_text()`` keeps all but a password.

An address that a browser opens is a third case. A cut would name another
page, so ``web_address()`` keeps all of it or nothing.
"""

import re

# The most characters of the words of a server in one message. It holds
# each error of a real server that names what to do.
WORDS = 500

# The start of a word that holds a URL. The words after it can be a part
# of its password, up to the next such word.
_URL = re.compile(r"(?<= )(?=[^ ]*://)")
# The scheme of an address and the slashes after it.
_START = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*:)?[/\\]*")
# The query or the fragment of a URL, up to the end of its word. A query
# can hold a token.
_QUERY = re.compile(r"[?#][^ ]*")
_WORD = re.compile(r"[^ ]*")
# The end of a user part. A library decodes the second form.
_AT = re.compile(r"@|%40")
# The user part at the start of a URL after its scheme. A colon with no port
# after it starts a password, which can hold any character but a space. So it
# ends at the last "@" of the word. A user with no password ends before the
# path, so an "@" of a path, a query, or a later word is none.
_USER = re.compile(
    r"\A(?:[^ /?#:\[]*(?::|%3[Aa])(?!\d{1,5}(?:[/?#, ]|\Z))[^ ]*@|[^ /?#]*@)",
)

# An http or https address with a host. A user part can hold a password, and
# can make another host look like the one a person knows. A browser reads a
# backslash as a slash, so it can hide the host too.
_WEB = re.compile(r"https?://[^\s/?#@\\]+(?:[/?#]\S*)?", re.IGNORECASE)


def words_of(text: str) -> str:
    """Return *text* on one line, with no control character and no secret of a URL.

    Take the user, the query, and the fragment out of each URL. Cut a text
    of more than ``WORDS`` characters.
    """
    found = []
    for part in _URL.split(" ".join(text.split())):
        scheme, mark, rest = part.partition("://")
        found.append(scheme + mark + _open_part(rest))
    return _plain("".join(found))


def quoted_entry(entry: str) -> str:
    """Return ``: 'ENTRY'`` for an error, or "" for an entry with no URL.

    *entry* is one of an option that holds URLs, and the option cannot read it.
    A shell splits an entry with a space in its password when no quotes
    hold it together, and the rest of the password then reads as an entry.
    So show nothing before an "@", and no text that holds no URL.
    """
    if "://" not in entry:
        return ""
    before, _at, after = words_of(entry).rpartition("@")
    return f": {('...' if before else '') + after!r}"


def credit_text(text: str) -> str:
    """Return *text*, a credit, on one line with no control character.

    Take the user and the password out of each URL, and keep the rest of the
    URL and each word after it. Cut a text of more than ``WORDS`` characters.
    """
    first, *rest = " ".join(text.split()).split("://")
    return _plain("://".join([first, *(_USER.sub("", part) for part in rest)]))


def web_address(url: str) -> str:
    """Return *url* when it is the address of a web page, or "".

    A person, a package, or a server wrote it. Any other scheme can start a
    program of this machine, so only http and https pass. The address shows in
    a message too, so it holds no space, no control character, and no user part.
    """
    return url if _WEB.fullmatch(url) and url.isprintable() else ""


def shown_url(url: str) -> str:
    """Return *url* with no user, no query, and no fragment.

    Write ``%20`` for each space, so all of *url* reads as one address.
    """
    address = "%20".join(url.split())
    rest = _START.sub("", address, count=1)
    return _plain(address.removesuffix(rest) + _open_part(rest))


def _open_part(rest: str) -> str:
    """Return *rest*, the text after the scheme of a URL, with no secret.

    The user part ends at the last "@", because a password can hold one.
    That "@" can also be a part of the path, of the query, or of the words
    after the URL.
    """
    place = _AT.split(rest)[-1]
    user = rest.removesuffix(place)
    if _QUERY.search(user):
        # The "@" can be in a query, and then a token goes on after it.
        return "..." + _WORD.sub("", place, count=1)
    mark = "...@" if "/" in user or " " in user else ""
    return mark + _QUERY.sub("", place)


def _plain(line: str) -> str:
    """Return *line*, cut to ``WORDS``, with a mark for each control character."""
    if len(line) > WORDS:
        line = f"{line[:WORDS]}..."
    return "".join(
        char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in line
    )
