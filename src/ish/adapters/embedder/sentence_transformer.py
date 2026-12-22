"""sentence-transformers adapter for the Embedder protocol.

Run the model in this process. The package is an extra, so import it
only when the backend is built, and let the composition root turn a
missing module into a line that names the extra to install.
"""

import contextlib
import logging
import os
from collections.abc import Sequence
from pathlib import Path

from ish.adapters.embedder._hub import not_on_this_machine, quiet_hub
from ish.adapters.embedder._prefixes import PrefixingEmbedder

log = logging.getLogger(__name__)

DEFAULT_MODEL = "all-MiniLM-L6-v2"


class SentenceTransformerEmbedder(PrefixingEmbedder):
    """Generate embeddings with the sentence-transformers library.

    Fetch the model from the Hugging Face hub on the first run. With
    *local_only*, read it from this machine alone.
    """

    def __init__(
        self, model_name: str = DEFAULT_MODEL, *, local_only: bool = False
    ) -> None:
        super().__init__(model_name)
        quiet_hub()
        # A forked tokenizer warns about parallelism on every run.
        os.environ["TOKENIZERS_PARALLELISM"] = "false"

        # The import itself writes to stderr, which a picker is drawing on.
        with open(os.devnull, "w") as null_file, contextlib.redirect_stderr(null_file):
            from sentence_transformers import SentenceTransformer

            if local_only:
                try:
                    self._model = SentenceTransformer(model_name, local_files_only=True)
                except OSError as exc:
                    raise not_on_this_machine("st", model_name) from exc
            else:
                self._model = SentenceTransformer(model_name)

    @classmethod
    def from_option(
        cls,
        model: str,
        context_tokens: int | None = None,
        *,
        pull: bool = False,  # The library downloads the model itself.
        runtime: Path | None = None,  # The model runs in this process.
        local_only: bool = False,
    ) -> "SentenceTransformerEmbedder":
        """Build the backend the ``model`` option names. Empty means the default.

        The window belongs to the model card here, so a window named in
        the settings is reported and left. The chunk cap still follows
        it, which is the half of the option this backend can honor.
        """
        if context_tokens is not None:
            log.warning(
                "The st backend reads the window from the model, so "
                "context_tokens=%d sets only the chunk cap.",
                context_tokens,
            )
        return cls(model or DEFAULT_MODEL, local_only=local_only)

    def _embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Encode texts into vectors and return them as plain floats."""
        return self._model.encode(list(texts), convert_to_numpy=True).tolist()
