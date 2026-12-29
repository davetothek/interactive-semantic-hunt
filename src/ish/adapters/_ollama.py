"""Reach the Ollama daemon that the embedder and the language model share.

Both adapters read the host the same way: the ``ollama_host`` option, then
``OLLAMA_HOST``, then the default port on this machine. A bare
``host:port`` is accepted, because that is how Ollama documents the
variable. Both also send a request and show a refusal of the daemon the
same way.
"""

import os
import re

from ish.adapters import _http
from ish.domain.stop import Stop

DEFAULT_HOST = "http://localhost:11434"

# The user, the host, and the port of an address. ``normalize_host()`` puts
# "http://" before a scheme that it does not know, so an address can start
# with two schemes.
_AUTHORITY = re.compile(r"(?:[^/?#]*://)+([^/?#]*)")
# What the path of a request cannot hold.
_NOT_IN_A_PATH = re.compile(r"[^!-~]")


class BadAddress(_http.Unreachable):
    """The address of the daemon is not valid, so another attempt cannot help."""

    def __init__(self) -> None:
        super().__init__(
            "the address is not valid. Give a host and a port, with no user "
            "and no query"
        )


def resolve_host(host: str | None) -> str:
    """Return the daemon URL: *host*, else ``OLLAMA_HOST``, else this machine."""
    return normalize_host(host or os.environ.get("OLLAMA_HOST") or DEFAULT_HOST)


def normalize_host(host: str) -> str:
    """Accept a bare ``host:port`` as well as a full URL."""
    host = host.rstrip("/")
    if not host.startswith(("http://", "https://")):
        return f"http://{host}"
    return host


def is_loopback(host: str) -> bool:
    """Return True when the host names this machine."""
    # Only the error paths call this, so pay the imports here.
    import ipaddress
    import urllib.parse

    try:
        name = urllib.parse.urlsplit(host).hostname or ""
        return name == "localhost" or ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def post(
    host: str,
    path: str,
    payload: object,
    *,
    timeout: float,
    stop: Stop | None = None,
) -> dict:
    """Post *payload* to *path* of the daemon at *host*, as ``post_json()`` does.

    Raise ``BadAddress`` for an address that is not valid. The address of a
    proxy, or of a redirect, can be wrong too. The standard library quotes
    such an address, and that text can hold a password.
    """
    import http.client

    check_host(host)
    try:
        return _http.post_json(f"{host}{path}", payload, timeout=timeout, stop=stop)
    except _http.Unreachable as exc:
        if not isinstance(exc.reason, http.client.InvalidURL):
            raise
    except (http.client.InvalidURL, ValueError):
        pass
    # Outside the handlers, so no traceback shows the error of the library.
    raise _http.Unreachable(
        "a proxy variable of the environment, or a redirect of the server, "
        "holds an address that is not valid"
    )


def check_host(host: str) -> None:
    """Raise ``BadAddress`` for an address that must not leave in a request.

    A proxy gets the whole address, with a user and a password in clear
    text. A server can quote a query in its reply, and the path of the
    request would become a part of that query.
    """
    import http.client
    import urllib.parse

    found = _AUTHORITY.match(host)
    # urllib decodes the host too.
    authority = urllib.parse.unquote(found[1]) if found else ""
    path = host[found.end() :] if found else ""
    # A colon with no port can start a password that begins with a "/".
    secret = "@" in authority or authority.endswith(":") or "?" in host or "#" in host
    if not secret and not _NOT_IN_A_PATH.search(path):
        try:
            # This opens no connection. It raises InvalidURL for a port that is
            # no number, such as the start of a password that holds a "/".
            http.client.HTTPConnection(authority).host.encode("idna")
        except (http.client.InvalidURL, ValueError):
            pass
        else:
            return
    # Outside the handler, so no traceback shows the error of the library.
    raise BadAddress


def error_text(detail: str) -> str:
    """Return the message of an error body of the daemon, else *detail*.

    The daemon puts the reason for a refusal in the ``error`` field of a
    JSON body. A reader needs that sentence, not the JSON around it.
    """
    # Only the error paths call this, so pay the import here.
    import json

    try:
        body = json.loads(detail)
    except ValueError:
        return detail
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        return body["error"]
    return detail
