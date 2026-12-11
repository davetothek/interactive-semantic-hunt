"""Put a launcher of the GUI in the application menu of a Linux desktop.

A launcher opens the window of one tree. The menu entry follows the
desktop entry specification of freedesktop.org, which GNOME, KDE, and
the other Linux desktops read. A macOS or Windows launcher is an
application bundle, which a build makes and this module does not.
"""

import shlex
import shutil
from pathlib import Path

ICON = Path(__file__).parent / "assets" / "ish-dark.svg"


def entry(command: str, tree: Path, icon: Path, path: str = "") -> str:
    """Return the desktop entry that runs ``COMMAND gui TREE``.

    A menu starts a launcher without the ``PATH`` of the shell, where a
    tool manager such as mise puts the commands a language model runs,
    such as ``claude``. Run with *path* as the ``PATH`` when it is given.
    """
    words = [command, "gui", str(tree)]
    run = shlex.join(["env", f"PATH={path}", *words] if path else words)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name=ish — {tree.name or tree}\n"
        "Comment=Search a tree by meaning, and ask it questions\n"
        f"Exec={run}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Development;\n"
    )


def install(data_home: Path, command: str, tree: Path, path: str = "") -> Path:
    """Write the launcher of *tree* under *data_home*. Return the entry file.

    Run it with *path* as the ``PATH``, when it is given.

    Copy the icon beside the icons of other applications, so the menu
    finds it after ish moves or goes.
    """
    icon = data_home / "icons" / "hicolor" / "scalable" / "apps" / "ish.svg"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON, icon)
    name = "".join(c if c.isalnum() else "-" for c in tree.name or "root")
    desktop = data_home / "applications" / f"ish-{name}.desktop"
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(entry(command, tree, icon, path), encoding="utf-8")
    return desktop
