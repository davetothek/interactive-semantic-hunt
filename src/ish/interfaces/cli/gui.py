"""``ish gui``: open the window of a tree, or put a launcher of it in the menu.

The window shows in a desktop window through pywebview when this machine
can draw one, and in a tab of the web browser when it cannot. Either way
it listens on the loopback address alone. NiceGUI loads here and nowhere
on the way of a search, because a search must not pay for it.
"""

import argparse
import importlib.util
import logging
import os
import shutil
import sys
from pathlib import Path

from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.python.api import Ish
from ish.settings import user_config_path

log = logging.getLogger("ish.cli")

# The Qt log categories the window leaves out: the console of the page.
QUIET_QT = "js.debug=false;js.info=false;js.warning=false"

EXTRA = "The GUI needs the gui extra: pip install 'interactive-semantic-hunt[gui]'"


def toolkit(platform: str = sys.platform, found=importlib.util.find_spec) -> str:
    """Return the toolkit pywebview draws a window with, or nothing when none can.

    On Linux pywebview draws through GTK or Qt, which an extra installs:
    ``gui-gtk`` or ``gui-qt``. It tries GTK first and prints a traceback
    when GTK is absent, so name the one that is there. Prefer GTK, which
    the desktop of the person already draws with. macOS and Windows draw
    with a webview of the system, which ``native`` names.
    """
    if found("webview") is None:
        return ""
    if not platform.startswith("linux"):
        return "native"
    if found("gi") is not None:
        return "gtk"
    if found("qtpy") is not None:
        return "qt"
    return ""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ish gui",
        description="Open the window of a tree: search, chat, trees, and settings.",
    )
    parser.add_argument("path", nargs="?", default=".", help="The tree to open.")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Show the window in a tab of the web browser of this machine.",
    )
    parser.add_argument(
        "--install-launcher",
        action="store_true",
        help="Put a launcher of the tree in the application menu, on Linux.",
    )
    return parser


def _install_launcher(tree: Path) -> int:
    """Put a launcher of *tree* in the menu. Return an exit code."""
    if not sys.platform.startswith("linux"):
        log.error("A launcher is made here on Linux only.")
        return 1
    from ish.interfaces.gui import launcher

    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    command = shutil.which("ish") or sys.argv[0]
    # Keep the PATH of this shell, which the menu does not give.
    written = launcher.install(data_home, command, tree, os.environ.get("PATH", ""))
    sys.stdout.write(f"{written}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run ``ish gui`` with *argv*. Return an exit code."""
    args = _parser().parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    tree = Path(args.path).expanduser().resolve()
    if not tree.is_dir():
        log.error("%s is no directory.", tree)
        return 1
    if args.install_launcher:
        return _install_launcher(tree)
    try:
        from ish.interfaces.gui import app
    except ImportError:
        log.error(EXTRA)
        return 1
    drawn_with = "" if args.browser else toolkit()
    if not args.browser and not drawn_with:
        log.warning(
            "This machine cannot draw a window. The GUI opens in a browser. "
            "Install the gui-qt or the gui-gtk extra for a window."
        )
    if drawn_with in ("gtk", "qt"):
        os.environ.setdefault("PYWEBVIEW_GUI", drawn_with)
    if drawn_with == "qt":
        # Qt writes each console message of the page to the terminal.
        os.environ.setdefault("QT_LOGGING_RULES", QUIET_QT)
    native = bool(drawn_with)
    with Ish(tree) as session:
        app.run(session, config_path=user_config_path(), native=native)
    return 0
