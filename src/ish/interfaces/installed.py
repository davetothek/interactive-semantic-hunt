"""Say which version of ish runs, and which tool installed it.

ish arrives through uv, pipx, mise, or pip, and each tool adds and
upgrades a package its own way. A wrong guess breaks an install: pip
writing into the environment of a uv tool leaves a package that uv does
not know. So ish reads what each tool leaves in the environment, and
names no tool where it finds none.

- uv keeps ``uv-receipt.toml`` in each tool environment. The receipt
  says whether ish came from PyPI, or from a folder or a repository.
- pipx keeps ``pipx_metadata.json`` in each environment.
- mise keeps each tool under ``installs/`` in its data directory, in a
  folder named after the backend and the tool, such as
  ``pipx-interactive-semantic-hunt``. Its pipx backend can run uv, so a
  receipt can sit inside it, and mise is asked first.

The module imports the standard library alone, because each search
reads the version for ``--version``.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "interactive-semantic-hunt"

UV = "uv"
PIPX = "pipx"
MISE = "mise"
# A tool that ish cannot name: pip, a virtual environment, asdf, or a
# checkout of the source.
OTHER = "other"


@dataclass(frozen=True, slots=True)
class Installed:
    """The tool that installed ish, and what that tool needs to know of it.

    *from_pypi* is True when the tool fetches ish from PyPI, so an
    upgrade can find a newer version. *requirement* is the entry of a uv
    receipt for ish, and *tool* the name mise knows ish by, or empty
    where mise uses a backend this module does not read.
    """

    kind: str
    from_pypi: bool = False
    requirement: Mapping[str, object] | None = None
    tool: str = ""


UNKNOWN = "unknown"


def version() -> str:
    """Return the installed version of ish, or ``UNKNOWN`` for a source tree.

    Return ``UNKNOWN`` too while a tool writes the install. Python then raises an
    error that depends on its version, or gives None.
    """
    import importlib.metadata

    try:
        return importlib.metadata.version(PACKAGE) or UNKNOWN
    except Exception:  # noqa: BLE001 - see above
        return UNKNOWN


def replaced(loaded: str) -> bool:
    """Return True when the disk holds another version of ish than *loaded*.

    Return False while no version is known, and for code that did not come from the
    install: an editable install, or a checkout of the source.
    """
    now = version()
    if now == loaded or UNKNOWN in (now, loaded):
        return False
    import importlib.metadata

    installed_at = importlib.metadata.distribution(PACKAGE).locate_file("ish")
    # uv can link each file into its cache, so follow the links of the folder alone.
    return Path(str(installed_at)).resolve() == Path(__file__).parents[1].resolve()


def installed(prefix: Path, environ: Mapping[str, str] | None = None) -> Installed:
    """Return the tool that made the environment at *prefix*."""
    env = os.environ if environ is None else environ
    tool = _mise_tool(prefix, env)
    if tool is not None:
        return Installed(MISE, from_pypi=bool(tool), tool=tool)
    receipt = prefix / "uv-receipt.toml"
    if receipt.is_file():
        found = _requirement(receipt)
        plain = found is not None and not set(found) - {"name", "extras", "specifier"}
        return Installed(UV, from_pypi=plain, requirement=found)
    if (prefix / "pipx_metadata.json").is_file():
        return Installed(PIPX, from_pypi=True)
    return Installed(OTHER)


def _mise_tool(prefix: Path, environ: Mapping[str, str]) -> str | None:
    """Return the name mise knows ish by, empty for an unknown backend, or None.

    Return None when mise did not install the environment at *prefix*.
    """
    installs = _mise_data(environ) / "installs"
    try:
        folder = prefix.resolve().relative_to(installs.resolve()).parts[0]
    except (ValueError, IndexError, OSError):
        return None
    backend, _, name = folder.partition("-")
    return f"{backend}:{name}" if backend == "pipx" and name else ""


def _mise_data(environ: Mapping[str, str]) -> Path:
    if environ.get("MISE_DATA_DIR"):
        return Path(environ["MISE_DATA_DIR"]).expanduser()
    data = environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data).expanduser() / "mise"


def _requirement(receipt: Path) -> Mapping[str, object] | None:
    """Return the entry of the uv *receipt* for ish, or None where it has none."""
    import tomllib

    try:
        tool = tomllib.loads(receipt.read_text(encoding="utf-8"))["tool"]
        (first, *_rest) = [r for r in tool["requirements"] if r["name"] == PACKAGE]
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
        return None
    return first


def typed(words: tuple[str, ...] | list[str]) -> str:
    """Return a command as a person types it, each word a shell reads apart quoted."""
    return " ".join(f"'{w}'" if any(c in w for c in "[]<>=; ") else w for w in words)
