"""Install an extra of ish into the environment that ish runs in.

The window needs the ``gui`` extra, and on Linux a toolkit to draw with,
which the ``gui-qt`` and ``gui-gtk`` extras bring. A package cannot ask
which one at install time, so ``ish gui`` asks when it runs.

ish arrived through uv, pipx, mise, or pip, and each adds a package its
own way. ``installed`` reads which one made the environment. The way
that each tool keeps is the one an upgrade does not undo.
"""

import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from ish.interfaces.installed import MISE, PACKAGE, PIPX, UV, installed, typed
from ish.programs import outside_every_tree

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
        return typed(self.words)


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
    environ: Mapping[str, str] | None = None,
) -> Plan:
    """Return the command that installs *extra* where ish runs.

    mise builds the environment of a tool again on each upgrade, so an
    extra added to it does not last.
    """
    prefix = prefix or Path(sys.prefix)
    executable = executable or sys.executable
    wanted = specs(extra, requires)
    found = installed(prefix, environ)
    in_place = ["uv", "pip", "install", "--python", executable, *wanted]
    if found.kind == UV and found.from_pypi and found.requirement is not None:
        named = _with_extra(found.requirement, extra)
        return Plan(["uv", "tool", "install", "--force", named], lasting=True)
    if found.kind in (UV, MISE):
        # A tool from a folder or a repository, or one mise rebuilds.
        return Plan(in_place, lasting=False)
    if found.kind == PIPX:
        return Plan(["pipx", "inject", PACKAGE, *wanted], lasting=True)
    if which("uv") is not None:
        return Plan(in_place, lasting=True)
    return Plan([executable, "-P", "-m", "pip", "install", *wanted], lasting=True)


def _with_extra(requirement: Mapping[str, object], extra: str) -> str:
    """Return the requirement of a uv receipt for ish, with *extra* too."""
    given = requirement.get("extras")
    extras = sorted({*(given if isinstance(given, list) else []), extra})
    return f"{PACKAGE}[{','.join(extras)}]{requirement.get('specifier', '')}"


def install(chosen: Plan, run: Run = subprocess.run) -> bool:
    """Run the command of *chosen*, and show its output. Return True when it worked.

    Run it outside every tree. ``uv pip`` reads the package index from a
    config file of the working directory.
    """
    try:
        done = run(chosen.words, check=False, cwd=outside_every_tree())
        return done.returncode == 0
    except OSError:
        return False
