"""Ollama adapter for the Embedder protocol.

Call the local Ollama daemon over HTTP with the standard library. The
daemon holds the model resident, so no process pays a model load, and
the adapter needs no third-party package.
"""

import logging
import time
from collections.abc import Sequence
from pathlib import Path

from ish import programs
from ish.adapters import _http
from ish.adapters._ollama import (
    BadAddress,
    error_text,
    is_loopback,
    post,
    resolve_host,
)
from ish.adapters.embedder._prefixes import PrefixingEmbedder
from ish.adapters.embedder._turn import Turn
from ish.application.ports.embedder import EmbedderFailed, ModelUnavailable
from ish.domain.address import shown_url

log = logging.getLogger(__name__)

DEFAULT_MODEL = "nomic-embed-text"

# Send this many texts per request. The daemon serves one embedding
# request at a time, so this is also how long a search waits when it
# arrives during an index run: a query queues behind the request in
# flight and nothing else, because the run reads the marker the query
# leaves and holds its next request back. One text a request bounds
# that wait to one text. Each text is embedded on its own inside a
# request, so the vectors are the same bit for bit at any size. The
# run pays for it in throughput on small chunks: 64 chunks of about
# 250 tokens embed in 9.1 s one at a time against 7.5 s in requests of
# 8, and 16 chunks of about 1000 tokens in 9.3 s either way, median of
# 5 on a CPU daemon.
DEFAULT_BATCH_SIZE = 1
# A batch of large definitions can take minutes on a busy daemon.
TIMEOUT_SECONDS = 600
# What somebody watching a picker will wait. A query still queues behind
# the request an index run has in flight, so it must wait; a wait of
# minutes is a failure to report rather than an answer worth serving.
QUERY_TIMEOUT_SECONDS = 60

# How many times to send a batch the daemon did not answer. A dead socket
# held one index run for 10 hours while the daemon itself stayed healthy,
# and embedding is incremental per file, so another attempt costs one
# batch rather than the run.
RETRY_ATTEMPTS = 3
# Wait this long before the second attempt, then double it. A daemon that
# is loading a model, or restarting, needs time rather than another
# request.
RETRY_BACKOFF_SECONDS = 1.0
# A pull of a model of a few hundred MB over a slow line takes minutes.
# The daemon sends nothing until the pull is complete, so this bounds
# the whole pull.
PULL_TIMEOUT_SECONDS = 3600


class _Transient(EmbedderFailed):
    """A failure worth another attempt.

    A timeout and an unreachable daemon can both pass. A refused request
    cannot, so it is an ordinary error and stops the run.
    """


class OllamaEmbedder(PrefixingEmbedder):
    """Generate embeddings through a running Ollama daemon.

    Read ``OLLAMA_HOST`` when no host is given, as the ``ollama`` command
    does.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        *,
        host: str | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        context_tokens: int | None = None,
        turn: Turn | None = None,
        pull: bool = False,
    ) -> None:
        super().__init__(model_name)
        # Get the model from the daemon when it is missing, once for
        # each embedder. A second refusal after a pull is an error.
        self._pull = pull
        self.host = resolve_host(host)
        # The address for a message, without a password that it can hold.
        self._shown = shown_url(self.host)
        self._batch_size = max(1, batch_size)
        # The marker a query leaves, which holds a document request back.
        # Every process of the user shares one, because they share the
        # one slot of the daemon. None leaves no marker and waits for none.
        self.turn = turn
        # The window the daemon reads of each text, or None for its own
        # default. The daemon launches an embedding model with 2048 and
        # drops what lies past the window with no signal.
        self.context_tokens = context_tokens

    @classmethod
    def from_option(
        cls,
        model: str,
        context_tokens: int | None = None,
        *,
        pull: bool = False,
        runtime: Path | None = None,
        local_only: bool = False,  # *pull* alone lets the daemon download.
        host: str | None = None,
    ) -> "OllamaEmbedder":
        """Build the backend the ``model`` option names. Empty means the default.

        Share the marker of a query under *runtime* with every process of
        the user. With no *runtime*, leave no marker.
        """
        turn = Turn.shared(runtime) if runtime is not None else None
        return cls(
            model or DEFAULT_MODEL,
            host=host,
            context_tokens=context_tokens,
            pull=pull,
            turn=turn,
        )

    def _embed(
        self,
        texts: Sequence[str],
        timeout: float = TIMEOUT_SECONDS,
        attempts: int = RETRY_ATTEMPTS,
        *,
        take_turns: bool = True,
    ) -> Sequence[Sequence[float]]:
        """Encode texts into vectors, one batch of requests at a time.

        Before each request, wait while somebody embeds a query, so a
        person typing in a picker gets the slot of the daemon first.
        """
        items = list(texts)
        vectors: list[Sequence[float]] = []
        for start in range(0, len(items), self._batch_size):
            if take_turns and self.turn is not None:
                waited = self.turn.wait()
                if waited:
                    log.debug("Waited %.1f s for a search to go first.", waited)
            batch = items[start : start + self._batch_size]
            vectors.extend(self._sent(batch, timeout, attempts))
        return vectors

    def _embed_interactive(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Encode a query, waiting only as long as a person will.

        Leave the marker first, so an index run holds its next request
        back. Then send once. Somebody is watching, and a second wait of
        a minute is worse than a message that says what went wrong.
        """
        if self.turn is not None:
            self.turn.mark()
        return self._embed(
            texts, timeout=QUERY_TIMEOUT_SECONDS, attempts=1, take_turns=False
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _sent(
        self, batch: list[str], timeout: float, attempts: int
    ) -> list[Sequence[float]]:
        """Send one batch, and send it again when the daemon does not answer.

        Make the last attempt outside the loop, so its failure reaches
        the caller as it is.
        """
        wait = RETRY_BACKOFF_SECONDS
        for attempt in range(1, attempts):
            try:
                return self._embed_batch(batch, timeout)
            except _Transient as exc:
                log.warning(
                    "%s Sending it again in %.0f s. Attempt %d of %d.",
                    exc,
                    wait,
                    attempt + 1,
                    attempts,
                )
                time.sleep(wait)
                wait *= 2
        return self._embed_batch(batch, timeout)

    def _unreachable_hint(self) -> str:
        """Say how to reach the daemon, for a local host or a remote one."""
        if not is_loopback(self.host):
            return (
                "The option ollama_host or the variable OLLAMA_HOST names that "
                "machine. Make sure the daemon runs there and accepts a remote "
                "connection. To embed on this machine, remove that value."
            )
        if programs.find("ollama"):
            return (
                "Ollama is installed, but its daemon does not run. Start it "
                "with 'ollama serve', or start the service of Ollama."
            )
        return (
            "Ollama is not installed. Install it from https://ollama.com, or "
            "install a backend that needs no daemon: "
            "'pip install interactive-semantic-hunt[llama]'. Then select it "
            "in your config file with 'embedder = \"llama.cpp\"'."
        )

    def _pull_model(self) -> None:
        """Get the model from the registry of the daemon. Wait for the whole pull."""
        log.warning(
            "Ollama at %s does not have %r. Pulling it. This can take minutes.",
            self._shown,
            self.model_name,
        )
        payload = {"model": self.model_name, "stream": False}
        try:
            post(self.host, "/api/pull", payload, timeout=PULL_TIMEOUT_SECONDS)
        except _http.Refused as exc:
            raise ModelUnavailable(
                f"Ollama could not pull {self.model_name!r} ({exc.code}): "
                f"{error_text(exc.detail)}."
            ) from exc
        except _http.HttpFailure as exc:
            raise EmbedderFailed(
                f"Ollama at {self._shown} did not complete the pull of "
                f"{self.model_name!r}: {exc}."
            ) from exc
        log.warning("Ollama pulled %r.", self.model_name)

    def _embed_batch(self, batch: list[str], timeout: float) -> list[Sequence[float]]:
        """Send one batch and return its vectors."""
        payload: dict[str, object] = {"model": self.model_name, "input": batch}
        if self.context_tokens is not None:
            payload["options"] = {"num_ctx": self.context_tokens}
        try:
            body = post(self.host, "/api/embed", payload, timeout=timeout)
        except _http.Timeout as exc:
            raise _Transient(
                f"Ollama at {self._shown} did not answer within {timeout:g} s. "
                f"It serves one embedding request at a time, so a query waits "
                f"for the batch an index run has in flight."
            ) from exc
        except _http.Refused as exc:
            if exc.code == 404 and self._pull:
                self._pull = False
                self._pull_model()
                return self._embed_batch(batch, timeout)
            if exc.code == 404:
                hint = (
                    f"Pull it with 'ollama pull {self.model_name}', or set "
                    f"ollama_pull to let ish pull it. ish does not pull a model "
                    f"when only a config file in the tree names it or its backend."
                )
            else:
                hint = (
                    f"Confirm that {self.model_name!r} is an embedding model, "
                    f"not a generation model."
                )
            refused = ModelUnavailable if exc.code == 404 else EmbedderFailed
            raise refused(
                f"Ollama refused the request ({exc.code}): "
                f"{error_text(exc.detail)}. {hint}"
            ) from exc
        except BadAddress as exc:
            raise EmbedderFailed(
                f"Cannot reach Ollama at {self._shown}: {exc}."
            ) from exc
        except _http.Unreachable as exc:
            raise _Transient(
                f"Cannot reach Ollama at {self._shown}: {exc.reason}. "
                f"{self._unreachable_hint()}"
            ) from exc
        except _http.NotJson as exc:
            raise EmbedderFailed(
                f"Ollama at {self._shown} returned a reply that is not JSON."
            ) from exc

        embeddings = body.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(batch):
            got = len(embeddings) if isinstance(embeddings, list) else 0
            raise EmbedderFailed(
                f"Ollama returned {got} vectors for {len(batch)} texts. "
                f"Confirm that {self.model_name!r} is an embedding model."
            )
        return embeddings
