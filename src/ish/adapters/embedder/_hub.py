"""Keep the Hugging Face hub quiet while a backend fetches its model.

A first run downloads a model, and the hub reports telemetry, symlink
and login warnings as it goes. None of that is an answer to a search,
and in a picker it lands on top of the results.
"""

import json
import logging
import os

from ish.application.ports.embedder import ModelUnavailable


def quiet_hub() -> None:
    """Turn off the hub's telemetry and its warnings, before it is imported."""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    logging.getLogger("huggingface_hub").setLevel(logging.ERROR)


def in_a_file(backend: str, model: str) -> str:
    """Return the two lines of a config file that select *model* of *backend*.

    Name the backend too, because the tree can have chosen either one. Quote
    the name of the model, because it can come from the tree and a person
    pastes the lines into a file. JSON writes a text as TOML does.
    """
    name = json.dumps(model, ensure_ascii=False)
    return f'embedder = "{backend}" and model = {name}'


def not_on_this_machine(backend: str, model: str) -> ModelUnavailable:
    """Return the error for a *model* of a tree that *backend* cannot load.

    Only the config file of the user lets ish download it. A flag and a
    variable change no stored index.
    """
    return ModelUnavailable(
        f"The {backend} backend cannot load {model!r} from the files on this "
        "machine. ish does not download a model when only a config file in "
        "the tree names it or its backend. To download it, put "
        f"{in_a_file(backend, model)} in your own config file and run ish "
        "once. You can then remove them again."
    )
