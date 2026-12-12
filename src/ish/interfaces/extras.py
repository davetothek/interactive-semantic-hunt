"""Install an extra of ish into the environment that ish runs in.

The window needs the ``gui`` extra, and on Linux a toolkit to draw with,
which the ``gui-qt`` and ``gui-gtk`` extras bring. A package cannot ask
which one at install time, so ``ish gui`` asks when it runs.

ish arrived through uv, pipx, or pip, and each adds a package its own
way. uv keeps a receipt in each tool environment, and pipx a metadata
file, so the environment says which one made it. The way that each
tool keeps is the one an upgrade does not undo.
"""

import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

PACKAGE = "interactive-semantic-hunt"

# A requirement as the metadata of a package writes it, such as
# "pywebview[qt]>=5.0 ; extra == 'gui-qt'": the name, its extras, the
# rest of the requirement, and the extra that asks for it.
_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9._-]+)(?:\[(?P<extras>[^\]]*)\])?(?P<rest>[^;]*)"
    r"(?:;\s*extra\s*==\s*['\"](?P<extra>[^'\"]+)['\"]\s*)?$"
)

Run = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True, slots=True)
class Plan:
    """The command that installs an extra, and whether an upgrade keeps it."""

    words: list[str]
    lasting: bool

    def line(self) -> str:
        """Return the command as a person types it."""
        return " ".join(_quoted(word) for word in self.words)


def _quoted(word: str) -> str:
    return f"'{word}'" if any(c in word for c in "[]<>=; ") else word


def specs(
    extra: str, requires: Callable[[str], list[str] | None] = metadata.requires
) -> list[str]:
    """Return the requirements that *extra* adds, with the extras it names opened.

    ``gui-qt`` names ``interactive-semantic-hunt[gui]``, so its list
    holds the packages of ``gui`` too, and not ish itself.
    """
    found: list[str] = []
    for line in requires(PACKAGE) or []:
        read = _LINE.match(line.strip())
        if read is None or read["extra"] != extra:
            continue
        named = [e.strip() for e in (read["extras"] or "").split(",") if e.strip()]
        if read["name"] == PACKAGE:
            found += [s for other in named for s in specs(other, requires)]
            continue
        given = f"[{','.join(named)}]" if named else ""
        found.append(f"{read['name']}{given}{read['rest'].strip()}")
    return list(dict.fromkeys(found))


def plan(
    extra: str,
    *,
    prefix: Path | None = None,
    executable: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    requires: Callable[[str], list[str] | None] = metadata.requires,
) -> Plan:
    """Return the command that installs *extra* where ish runs."""
    prefix = prefix or Path(sys.prefix)
    executable = executable or sys.executable
    wanted = specs(extra, requires)
    receipt = prefix / "uv-receipt.toml"
    if receipt.is_file():
        named = _from_pypi(receipt, extra)
        if named is not None:
            return Plan(["uv", "tool", "install", "--force", named], lasting=True)
        # A tool from a folder or a repository: add the packages in place.
        return Plan(["uv", "pip", "install", "--python", executable, *wanted], False)
    if (prefix / "pipx_metadata.json").is_file():
        return Plan(["pipx", "inject", PACKAGE, *wanted], lasting=True)
    if which("uv") is not None:
        return Plan(["uv", "pip", "install", "--python", executable, *wanted], True)
    return Plan([executable, "-m", "pip", "install", *wanted], lasting=True)


def _from_pypi(receipt: Path, extra: str) -> str | None:
    """Return the requirement that installs ish from PyPI with *extra* too.

    Return None for a tool that came from a folder or a repository, whose
    source the receipt holds in a form this does not rebuild.
    """
    try:
        tool = tomllib.loads(receipt.read_text(encoding="utf-8"))["tool"]
        (first, *_rest) = [r for r in tool["requirements"] if r["name"] == PACKAGE]
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
        return None
    if set(first) - {"name", "extras", "specifier"}:
        return None
    extras = sorted({*first.get("extras", []), extra})
    return f"{PACKAGE}[{','.join(extras)}]{first.get('specifier', '')}"


def install(chosen: Plan, run: Run = subprocess.run) -> bool:
    """Run the command of *chosen*, and show its output. Return True when it worked."""
    try:
        return run(chosen.words, check=False).returncode == 0
    except OSError:
        return False
