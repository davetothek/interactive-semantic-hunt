"""A refresh that stops in the middle, in a process of its own.

A test starts it, acts while it holds the index, and then lets it go. The
two processes order each other through pipes, so no test sleeps.
"""

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Where the refresh stops: before it stores the vectors of a batch, or
# after that and before it writes the rows that name them.
EMBEDDING = "embedding"
STORED = "stored"


class StubEmbedder:
    """Give each text a vector of its own, with no model."""

    model_name = "stub"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, float(len(text))] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, float(len(text))]


class PausedRefresh:
    """Another process that refreshes *tree* and stops at *point*."""

    def __init__(self, tree: Path, point: str) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tests.paused_refresh", str(tree), point],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=ROOT,
        )
        assert self.process.stdout is not None
        assert self.process.stdout.readline() == "paused\n"

    def go_on(self) -> None:
        """Let the refresh run to its end."""
        self.process.communicate("\n")
        assert self.process.returncode == 0

    def kill(self) -> None:
        """End the process where it stands."""
        self.process.kill()
        self.process.communicate()


def main(tree: str, point: str) -> None:
    """Refresh the index of *tree*, and wait at *point* for a line on stdin."""
    from ish import bootstrap
    from ish.adapters.vector_store.sqlite import SqliteVectorStore
    from ish.interfaces.python.api import Ish

    bootstrap.build_embedder = lambda settings: StubEmbedder()
    store_vectors = SqliteVectorStore.add_vectors

    def add_vectors(self, vectors) -> None:
        if point == STORED:
            store_vectors(self, vectors)
        print("paused", flush=True)
        sys.stdin.readline()
        if point == EMBEDDING:
            store_vectors(self, vectors)

    SqliteVectorStore.add_vectors = add_vectors
    # Another process can remove the index as soon as the refresh ends.
    Ish.held = lambda self: 0
    with Ish(Path(tree)) as ish:
        ish.index(here=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
