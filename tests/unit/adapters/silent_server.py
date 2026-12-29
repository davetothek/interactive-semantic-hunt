"""A server on this machine that reads one request and never answers it."""

import contextlib
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

# How long a test waits for what must come. A machine under load is slow.
PATIENCE = 60.0


class SilentServer:
    """Take one connection, and say when it sent bytes and when it closed."""

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.asked = threading.Event()
        self.closed = threading.Event()
        self._thread = threading.Thread(target=self._listen, daemon=True)
        self._thread.start()

    @property
    def place(self) -> str:
        """Return the host and the port."""
        return f"127.0.0.1:{self._listener.getsockname()[1]}"

    def _listen(self) -> None:
        connection, _peer = self._listener.accept()
        with connection:
            connection.settimeout(PATIENCE)
            try:
                while connection.recv(65536):
                    self.asked.set()
            except ConnectionResetError:
                pass
            # No byte means that the other side closed its connection.
            self.closed.set()

    def close(self) -> None:
        """End the thread, also when no request came."""
        with contextlib.suppress(OSError):
            # The close of a listener does not end an accept that waits on it.
            socket.create_connection(self._listener.getsockname(), PATIENCE).close()
        self._thread.join(PATIENCE)
        self._listener.close()


@contextmanager
def silent_server() -> Iterator[SilentServer]:
    """Give a server that never answers."""
    server = SilentServer()
    try:
        yield server
    finally:
        server.close()
