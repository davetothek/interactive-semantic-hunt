"""Keep the Hugging Face hub quiet while a backend fetches its model.

A first run downloads a model, and the hub reports telemetry, symlink
and login warnings as it goes. None of that is an answer to a search,
and in a picker it lands on top of the results.
"""

import logging
import os
import shlex


def quiet_hub() -> None:
    """Turn off the hub's telemetry and its warnings, before it is imported."""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)


def not_on_this_machine(backend: str, model: str) -> RuntimeError:
    """Return the error for a *model* of a tree that *backend* cannot load.

    Quote the name in the command, because a person pastes the command
    into a shell, and the name comes from the tree.
    """
    return RuntimeError(
        f"The {backend} backend cannot load {model!r} from the files on this "
        "machine. ish does not download a model that only a config file in "
        "the tree names. To download it, run ish once with "
        f"{f'--model {shlex.quote(model)}'!r}."
    )
