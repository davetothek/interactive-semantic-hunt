"""Ask git for the credential that it keeps for an address.

ish asks git, so a credential helper, a store, or a keychain that git
already uses serves ish too, and ish keeps no credential of its own. git
runs with no prompt, so a missing credential fails at once.
"""

import os
import subprocess
from urllib.parse import unquote, urlsplit

from ish import programs


def git_credentials(url: str) -> tuple[str, str] | None:
    """Return the user name and the password git keeps for *url*, or None.

    A user name in *url* chooses the login, as it does for git.

    git reads the config of the repository it runs in, and that config
    can name a helper or a program that asks for a password. So git runs
    outside every tree, and only the config of the user and of the system
    apply.
    """
    parts = urlsplit(url)
    signed, _at, host = parts.netloc.rpartition("@")
    user = unquote(signed.partition(":")[0])
    if "\n" in user or "\0" in user:
        # Each line of the question is one field, and git refuses such a
        # name in a URL.
        return None
    asked = f"protocol={parts.scheme}\nhost={host}\npath={parts.path.lstrip('/')}\n" + (
        f"username={user}\n\n" if user else "\n"
    )
    environment = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        # An empty name stops the program that asks in a window. git then reads
        # neither core.askPass nor SSH_ASKPASS, which a desktop sets.
        "GIT_ASKPASS": "",
    }
    try:
        done = programs.run(
            ["git", "credential", "fill"],
            input=asked.encode(),
            capture_output=True,
            timeout=60,
            env=environment,
            cwd=programs.outside_every_tree(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    fields = dict(
        line.partition("=")[::2]
        for line in done.stdout.decode("utf-8", "replace").splitlines()
    )
    return fields.get("username", ""), fields.get("password", "")
