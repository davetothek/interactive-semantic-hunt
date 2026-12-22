"""Read the files that a git tree keeps in Git LFS.

A repository that keeps a file in Git LFS stores a pointer in the blob of
the file, not the file. The pointer gives the SHA-256 and the size of the
object. The batch API of the server gives an address for each object, and
a GET of that address gives the content.
"""

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

from ish.adapters.file_source._words import shown_url, words_of
from ish.adapters.file_source.git import _limits as limits
from ish.application.ports.file_source import FileSourceError

# The specification of Git LFS keeps a pointer under 1024 bytes.
POINTER_BYTES = 1024
MEDIA_TYPE = "application/vnd.git-lfs+json"
_SPEC = b"version https://git-lfs.github.com/spec/v1\n"
_OID = re.compile(rb"sha256:([0-9a-f]{64})")
_SIZE = re.compile(rb"[0-9]+")

# Send a request to an address with headers, and read at most a number
# of bytes of the answer.
Send = Callable[[str, bytes | None, Mapping[str, str], int], bytes]


class Pointer(NamedTuple):
    """The SHA-256 and the size of an object that Git LFS keeps."""

    oid: str
    size: int


def pointer_of(data: bytes) -> Pointer | None:
    """Return the pointer that the blob *data* holds, or None for another blob."""
    if len(data) >= POINTER_BYTES or not data.startswith(_SPEC):
        return None
    fields = dict(line.partition(b" ")[::2] for line in data[len(_SPEC) :].splitlines())
    oid = _OID.fullmatch(fields.get(b"oid", b""))
    size = fields.get(b"size", b"")
    if oid is None or not _SIZE.fullmatch(size):
        return None
    return Pointer(oid.group(1).decode(), int(size))


def download(
    url: str, pointers: Sequence[Pointer], send: Send
) -> tuple[dict[str, bytes], dict[str, str]]:
    """Return the content of each object, and the reason for each that failed.

    Ask the batch API of the repository at *url* for every pointer in one
    request, then get each object from the address it gives. Accept an
    object only when its SHA-256 and its size agree with the pointer.
    Both maps are keyed by the SHA-256.

    The batch API sits under the URL of the repository with ``.git`` at
    its end, as git-lfs finds it. GitHub and GitLab refuse the address
    with no ``.git``.
    """
    shown = shown_url(url)
    body = {
        "operation": "download",
        "transfers": ["basic"],
        "objects": [{"oid": oid, "size": size} for oid, size in pointers],
    }
    headers = {"Accept": MEDIA_TYPE, "Content-Type": MEDIA_TYPE}
    batch = f"{url if url.endswith('.git') else url + '.git'}/info/lfs/objects/batch"
    try:
        # Read one byte past the limit, to find an answer that is too long
        # without reading all of it.
        text = send(batch, json.dumps(body).encode(), headers, limits.BATCH_BYTES + 1)
        if len(text) > limits.BATCH_BYTES:
            raise limits.TooLarge(
                f"{shown} sent a batch answer of more than "
                f"{limits.megabytes(limits.BATCH_BYTES)}, the most that ish reads of it"
            )
        answer = json.loads(text)
    except FileSourceError as exc:
        return {}, {oid: str(exc) for oid, _size in pointers}
    except (ValueError, RecursionError):
        # A JSON text nested deep enough stops the decoder with a RecursionError.
        return {}, {
            oid: f"{shown} sent a batch answer that is not JSON" for oid, _ in pointers
        }
    given = answer.get("objects") if isinstance(answer, dict) else None
    entries = {
        entry["oid"]: entry
        for entry in (given if isinstance(given, list) else [])
        if isinstance(entry, dict) and isinstance(entry.get("oid"), str)
    }
    found: dict[str, bytes] = {}
    failed: dict[str, str] = {}
    for pointer in pointers:
        try:
            found[pointer.oid] = _object(shown, pointer, entries.get(pointer.oid), send)
        except FileSourceError as exc:
            failed[pointer.oid] = str(exc)
    return found, failed


def _object(url: str, pointer: Pointer, entry: object, send: Send) -> bytes:
    """Return the object that the batch answer *entry* gives an address for.

    Name the server as *url* in an error.
    """
    if not isinstance(entry, dict):
        raise FileSourceError(f"{url} sent no batch answer for the object")
    error = entry.get("error")
    if isinstance(error, dict):
        # The specification gives a number and a sentence. Show no other value.
        code, message = error.get("code"), error.get("message")
        said = f"{code} " if isinstance(code, int) else ""
        said += message if isinstance(message, str) else "no reason given"
        raise FileSourceError(f"{url} cannot send the object: {words_of(said)}")
    actions = entry.get("actions")
    action = actions.get("download") if isinstance(actions, dict) else None
    href = action.get("href") if isinstance(action, dict) else None
    if not isinstance(href, str):
        raise FileSourceError(f"{url} sent no address for the object")
    header = action.get("header") if isinstance(action, dict) else None
    named = {
        name: value
        for name, value in (header.items() if isinstance(header, dict) else ())
        if isinstance(name, str) and isinstance(value, str)
    }
    # Read one byte past the size, to find an answer that is too long
    # without reading all of it.
    data = send(href, None, named, pointer.size + 1)
    if len(data) > pointer.size:
        raise FileSourceError(f"{url} sent an object longer than its pointer")
    if len(data) != pointer.size or hashlib.sha256(data).hexdigest() != pointer.oid:
        raise FileSourceError(
            f"{url} sent an object that does not agree with its pointer"
        )
    return data
