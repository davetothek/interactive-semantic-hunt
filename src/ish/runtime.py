"""Name the directory where the processes of one user share files while they run.

The socket of ``ish daemon`` is there, and the private copy of a source that a
person opens. A search leaves the marker there that holds a document batch back.
The directory follows the XDG rule: ``$XDG_RUNTIME_DIR/ish``, or a directory of
the user under the temporary directory when no runtime directory is set. Windows
has no user ID to name that directory by, so it uses ``run`` in the data directory
of the user.
"""

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from ish.paths import data_dir, on_windows

DIRNAME = "ish"


def runtime_dir(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """Return the directory the shared run-time files live in."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / DIRNAME
    if on_windows(platform):
        return data_dir(env, platform) / "run"
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return Path(tempfile.gettempdir()) / f"{DIRNAME}-{uid}"
