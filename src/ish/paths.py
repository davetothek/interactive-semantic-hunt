"""Name the directories of the user where ish keeps its config, data, and state.

Linux and macOS follow the XDG rule: ``$XDG_CONFIG_HOME/ish``, else
``~/.config/ish``, and ``$XDG_DATA_HOME/ish``, else ``~/.local/share/ish``.
macOS keeps these paths, as uv, gh, and git do, because a command-line
user finds them there and a path with no space is easier in a shell.

The state of a program between runs, such as the view a window last
showed, goes in ``$XDG_STATE_HOME/ish``, else ``~/.local/state/ish``.

Windows keeps the config in ``%APPDATA%\\ish``, the state in
``%LOCALAPPDATA%\\ish\\state``, and the data in
``%LOCALAPPDATA%\\ish``. An index can be gigabytes, so it stays out of the
profile that roams with the user. A Windows user who has the XDG
directory from an earlier release keeps it while the native one does not
exist, so no config and no index is lost.

An XDG variable that is set wins on every system. A user who sets it
says where the files go.
"""

import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

DIRNAME = "ish"


def config_dir(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """Return the directory of the user config file and the user parsers."""
    return _directory(
        "XDG_CONFIG_HOME", ".config", "APPDATA", "Roaming", environ, platform
    )


def data_dir(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """Return the directory of the indexes and the logins of a server."""
    return _directory(
        "XDG_DATA_HOME", ".local/share", "LOCALAPPDATA", "Local", environ, platform
    )


def state_dir(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """Return the directory of what a program remembers between runs.

    State is not configuration: a person does not edit it, and losing it
    costs a click. On Windows it sits beside the data, unless
    ``XDG_STATE_HOME`` says where.
    """
    env = os.environ if environ is None else environ
    if on_windows(platform) and not env.get("XDG_STATE_HOME"):
        return data_dir(env, platform) / "state"
    return _directory(
        "XDG_STATE_HOME", ".local/state", "LOCALAPPDATA", "Local", env, platform
    )


def on_windows(platform: str | None = None) -> bool:
    """Say whether *platform*, by default this one, is Windows."""
    return (platform or sys.platform) == "win32"


def _directory(
    xdg: str,
    xdg_default: str,
    native: str,
    native_default: str,
    environ: Mapping[str, str] | None,
    platform: str | None,
) -> Path:
    """Return the directory of ish under *xdg*, or under *native* on Windows.

    On Windows, use the directory under *xdg_default* when it exists and
    the native one does not. An earlier release kept its files there.
    """
    env = os.environ if environ is None else environ
    if env.get(xdg):
        return Path(env[xdg]) / DIRNAME
    home = _home(env)
    legacy = home / xdg_default / DIRNAME
    if not on_windows(platform):
        return legacy
    base = env.get(native) or str(home / "AppData" / native_default)
    directory = Path(base) / DIRNAME
    if not directory.exists() and legacy.is_dir():
        return legacy
    return directory


def _home(env: Mapping[str, str]) -> Path:
    """Return the home directory, from ``HOME`` or ``USERPROFILE`` first."""
    for name in ("HOME", "USERPROFILE"):
        if env.get(name):
            return Path(env[name])
    return Path.home()


def folder_gone(path: Path) -> bool:
    """Return whether no folder is at *path*.

    An error such as one of permission means "cannot tell". The folder counts as
    there then, so nothing hides or drops its index.
    """
    try:
        return not stat.S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
