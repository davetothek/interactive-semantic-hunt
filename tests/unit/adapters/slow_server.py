"""A server on this machine that sends one part of its answer a byte at a time."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

# How long the client waits for the slow part, and for each other part.
LIMIT = 0.3
LONG = 30.0
# How long the server goes on, when the client does not leave. It is far past
# LIMIT, so a stall of the machine cannot end the answer before the client does.
SECONDS = 30.0
STEP = 0.01

_LONG_LINE = b"a" * 10_000
_CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"

# For each slow part, what comes at once and what comes a byte at a time.
HEADS = {
    "status line": (b"", b"HTTP/1.1 200 " + _LONG_LINE),
    "header": (b"HTTP/1.1 200 OK\r\n", b"X-Long: " + _LONG_LINE),
    "interim answers": (b"", b"HTTP/1.1 100 Continue\r\n\r\n" * 100),
}
BODIES = {
    "size line": (_CHUNKED, b"5;" + _LONG_LINE),
    "trailer": (_CHUNKED + b"5\r\nhello\r\n0\r\n", b"X-Long: " + _LONG_LINE),
}


def send_slowly(connection: socket.socket, at_once: bytes, slowly: bytes) -> None:
    """Send *at_once*, then *slowly* a byte at a time, until the client leaves."""
    end = time.monotonic() + SECONDS
    try:
        connection.sendall(at_once)
        for each in slowly:
            if time.monotonic() > end:
                break
            connection.sendall(bytes([each]))
            time.sleep(STEP)
    except OSError:
        # The client left.
        return


@contextmanager
def slow_server(at_once: bytes, slowly: bytes) -> Iterator[str]:
    """Answer one request, and give the URL to ask."""
    listener = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        connection, _peer = listener.accept()
        with connection:
            connection.recv(65536)
            send_slowly(connection, at_once, slowly)

    thread = threading.Thread(target=answer, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/info/refs"
    finally:
        thread.join(SECONDS + LONG)
        listener.close()
