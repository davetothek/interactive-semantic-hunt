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

from ish.adapters.embedder._hub import in_a_file, not_on_this_machine, quiet_hub
from ish.adapters.embedder._prefixes import PrefixingEmbedder
from ish.application.ports.embedder import EmbedderFailed, ModelUnavailable

log = logging.getLogger(__name__)

DEFAULT_MODEL = "all-MiniLM-L6-v2"
# The library puts this before a name that holds no organization.
ORGANIZATION = "sentence-transformers"


def _name_to_load(model: str, *, of_a_tree: bool) -> str:
    """Return the name that the library gets for *model*, or refuse a folder.

    The library loads a folder of that name before a model of the hub, and
    looks for it from the working directory. That is often a tree that a
    person did not write, and a model folder can hold a file that runs code
    as torch loads it. So ish loads a folder only when a person names it,
    and writes the name as a path.
    """
    name = os.path.expanduser(model)  # The library does not expand it.
    first, *_ = name.replace(os.sep, "/").split("/")
    if os.path.isabs(name) or first in (".", ".."):
        if of_a_tree:
            raise _folder_of_a_tree(model)
        return name
    for folder in [name] if "/" in name else [name, f"{ORGANIZATION}/{name}"]:
        if not os.path.exists(folder):
            continue
        if of_a_tree:
            raise _folder_of_a_tree(f"./{folder}")
        raise EmbedderFailed(
            f"The working directory holds {folder!r}, and the st backend loads "
            "a folder before a model of Hugging Face. To load the folder, give "
            f"the model as {f'./{folder}'!r}. To load the model of Hugging "
            "Face, run ish in another directory."
        )
    return name


def _folder_of_a_tree(path: str) -> ModelUnavailable:
    """Return the error for the folder *path* that a person did not name.

    The model of the tree wins over the one of the user. So both files must
    write the folder in the same way before the name counts as one of the
    user.
    """
    return ModelUnavailable(
        f"The st backend does not load the folder {path!r}, because only a "
        "config file in the tree names it or the backend. If you trust the "
        f"folder, put {in_a_file('st', path)} in your own config file, and "
        "write the same model in the config file of the tree."
    )


class SentenceTransformerEmbedder(PrefixingEmbedder):
    """Generate embeddings with the sentence-transformers library.

    Fetch the model from the Hugging Face hub on the first run. With
    *local_only*, load only a model of the hub that this machine holds.
    """

    def __init__(
        self, model_name: str = DEFAULT_MODEL, *, local_only: bool = False
    ) -> None:
        super().__init__(model_name)
        name = _name_to_load(model_name, of_a_tree=local_only)
        quiet_hub()
        # A forked tokenizer warns about parallelism on every run.
        os.environ["TOKENIZERS_PARALLELISM"] = "false"

        # The import itself writes to stderr, which a picker is drawing on.
        with open(os.devnull, "w") as null_file, contextlib.redirect_stderr(null_file):
            from sentence_transformers import SentenceTransformer

            if local_only:
                try:
                    self._model = SentenceTransformer(name, local_files_only=True)
                except OSError as exc:
                    raise not_on_this_machine("st", model_name) from exc
            else:
                self._model = SentenceTransformer(name)

    @classmethod
    def from_option(
        cls,
        model: str,
        context_tokens: int | None = None,
        *,
        pull: bool = False,  # The library downloads the model itself.
        runtime: Path | None = None,  # The model runs in this process.
        local_only: bool = False,
        host: str | None = None,  # No daemon runs the model.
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
