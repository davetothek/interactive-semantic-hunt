"""Put a launcher of the GUI in the application menu, on Linux, macOS, or Windows.

A launcher opens the window of one tree. Each system has its own menu,
and none needs the rights of an administrator:

- Linux: a desktop entry of freedesktop.org, which GNOME, KDE, and the
  other desktops read, in ``~/.local/share/applications``.
- macOS: a small application bundle in ``~/Applications``, which
  Launchpad and Spotlight find. Its script runs ``ish gui TREE``.
- Windows: a shortcut in the Programs folder of the Start menu. It runs
  the GUI with ``pythonw.exe``, so no console window opens.

A menu starts a launcher without the ``PATH`` of the shell, where a tool
manager such as mise puts the commands a language model runs, such as
``claude``. The Linux and macOS launchers set the ``PATH`` of the shell
that made them. Windows gives a shortcut the ``PATH`` of the user.

The icons for macOS and Windows are rendered from the SVG by
``scripts/render_icons.py``.
"""

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

# The icons live beside the window that shows them too.
ASSETS = Path(__file__).parent / "gui" / "assets"
ICON = ASSETS / "ish-dark.svg"
ICNS = ASSETS / "ish.icns"
ICO = ASSETS / "ish.ico"

# The module a Windows shortcut runs, as python -m runs it.
MODULE = "ish.interfaces.cli.gui"

Run = Callable[..., subprocess.CompletedProcess]


class LauncherError(Exception):
    """Raise when the system refuses to make a launcher. The message says why."""


def _slug(tree: Path) -> str:
    """Return the name of *tree* with only letters, digits, and dashes."""
    return "".join(c if c.isalnum() else "-" for c in tree.name or "root")


def _title(tree: Path) -> str:
    """Return the name a menu shows for the launcher of *tree*."""
    return f"ish — {tree.name or tree}"


def entry(command: str, tree: Path, icon: Path, path: str = "") -> str:
    """Return the desktop entry that runs ``COMMAND gui TREE``.

    Run with *path* as the ``PATH`` when it is given.
    """
    words = [command, "gui", str(tree)]
    run = shlex.join(["env", f"PATH={path}", *words] if path else words)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={_title(tree)}\n"
        "Comment=Search a tree by meaning, and ask it questions\n"
        f"Exec={run}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Development;\n"
    )


def install(data_home: Path, command: str, tree: Path, path: str = "") -> Path:
    """Write the Linux launcher of *tree* under *data_home*. Return the entry file.

    Copy the icon beside the icons of other applications, so the menu
    finds it after ish moves or goes.
    """
    icon = data_home / "icons" / "hicolor" / "scalable" / "apps" / "ish.svg"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, icon)
    desktop = data_home / "applications" / f"ish-{_slug(tree)}.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(entry(command, tree, icon, path), encoding="utf-8")
    return desktop


def install_macos(home: Path, command: str, tree: Path, path: str = "") -> Path:
    """Write the application bundle of *tree* in ``~/Applications``. Return it.

    The bundle holds its icon, so it stays whole wherever it is moved.
    """
    bundle = home / "Applications" / f"{_title(tree)}.app"
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICNS, contents / "Resources" / "ish.icns")
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleName": _title(tree),
                "CFBundleDisplayName": _title(tree),
                "CFBundleIdentifier": f"io.github.davetothek.ish.{_slug(tree)}",
                "CFBundleExecutable": "ish",
                "CFBundleIconFile": "ish",
                "CFBundlePackageType": "APPL",
            }
        )
    )
    script = contents / "MacOS" / "ish"
    lines = ["#!/bin/sh"]
    if path:
        lines.append(f"export PATH={shlex.quote(path)}")
    lines.append(f"exec {shlex.join([command, 'gui', str(tree)])}")
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o755)
    return bundle


def install_windows(
    programs: Path, data: Path, python: str, tree: Path, run: Run = subprocess.run
) -> Path:
    """Write the Start menu shortcut of *tree* in *programs*. Return it.

    Copy the icon to *data*, so the shortcut keeps it after ish moves.
    PowerShell makes the shortcut, as Windows has no file format for one
    that a program writes with ease.
    """
    data.mkdir(parents=True, exist_ok=True)
    icon = data / "ish.ico"
    shutil.copyfile(ICO, icon)
    programs.mkdir(parents=True, exist_ok=True)
    shortcut = programs / f"{_title(tree)}.lnk"

    def quoted(text: object) -> str:
        return "'" + str(text).replace("'", "''") + "'"

    arguments = f'-m {MODULE} "{tree}"'
    script = "; ".join(
        [
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
            f"{quoted(shortcut)})",
            f"$s.TargetPath = {quoted(python)}",
            f"$s.Arguments = {quoted(arguments)}",
            f"$s.WorkingDirectory = {quoted(tree)}",
            f"$s.IconLocation = {quoted(icon)}",
            "$s.Save()",
        ]
    )
    words = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    try:
        done = run(words, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LauncherError(f"Cannot run PowerShell: {exc}") from exc
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip()
        raise LauncherError(f"PowerShell could not make the shortcut: {said}")
    return shortcut


def _places(platform: str, environ: Mapping[str, str], home: Path) -> tuple[Path, Path]:
    """Return the folder of the menu and the folder of the data of ish."""
    if platform == "win32":
        appdata = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        programs = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        return programs, local / "ish"
    if platform == "darwin":
        return home / "Applications", home / "Applications"
    data_home = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return data_home / "applications", data_home


def placed(
    tree: Path,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Return where the launcher of *tree* is, or goes, on *platform*."""
    environ = os.environ if environ is None else environ
    menu, _data = _places(platform, environ, home or Path.home())
    if platform == "win32":
        return menu / f"{_title(tree)}.lnk"
    if platform == "darwin":
        return menu / f"{_title(tree)}.app"
    return menu / f"ish-{_slug(tree)}.desktop"


def install_for(
    tree: Path,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    run: Run = subprocess.run,
) -> Path:
    """Put the launcher of *tree* in the menu of *platform*. Return where it is.

    Run ``ish`` from the ``PATH``, or the program that runs now. On
    Windows, run the module of the GUI with ``pythonw.exe``. Raise
    ``LauncherError`` when the system refuses.
    """
    from ish.interfaces.service import python

    environ = os.environ if environ is None else environ
    home = home or Path.home()
    menu, data = _places(platform, environ, home)
    path = environ.get("PATH", "")
    if platform == "win32":
        return install_windows(menu, data, python("win32"), tree, run)
    command = shutil.which("ish") or sys.argv[0]
    if platform == "darwin":
        return install_macos(home, command, tree, path)
    return install(data, command, tree, path)
