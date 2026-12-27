"""An Ollama daemon for the processes that a test starts.

A process that a test starts gets no fake of the test, so it asks this
daemon over HTTP, as it asks the real one.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class StubOllama:
    """Answer *answers* texts, or each one with None, and hold the text after them."""

    def __init__(self, answers: int | None = None) -> None:
        self.asked: list[str] = []
        self.holding = threading.Event()
        self._answers = answers
        self._go_on = threading.Event()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                texts = json.loads(body)["input"]
                stub._take(texts)
                vectors = [[1.0, float(len(text))] for text in texts]
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps({"embeddings": vectors}).encode())
                except OSError:
                    """The process that asked is gone."""

            def log_message(self, *args: object) -> None:
                """Write nothing to the output of the test."""

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def _take(self, texts: list[str]) -> None:
        self.asked += texts
        if self._answers is not None and len(self.asked) > self._answers:
            self.holding.set()
            self._go_on.wait(60)

    def release(self) -> None:
        """Answer the text that waits, and each text after it."""
        self._answers = None
        self._go_on.set()

    def close(self) -> None:
        self.release()
        self._http.shutdown()
        self._http.server_close()
