"""``ish gui``: open the window of a tree, or put a launcher of it in the menu.

The window shows in a desktop window through pywebview when this machine
can draw one, and in a tab of the web browser when it cannot. Either way
it listens on the loopback address alone. A tab gets a line on stderr with
its address, for a person whose browser does not open. NiceGUI loads here
and nowhere on the way of a search, because a search must not pay for it.
"""

import argparse
import importlib.util
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from ish import bootstrap, programs
from ish.interfaces.cli import stoppable
from ish.interfaces.gui.address import refusal
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain_line
from ish.interfaces.python.api import Ish
from ish.interfaces.threads import cap_blas_threads
from ish.settings import ConfigError, user_config_path

log = logging.getLogger("ish.cli")

# The Qt log categories the window leaves out: the console of the page.
QUIET_QT = "js.debug=false;js.info=false;js.warning=false"

EXTRA = "The GUI needs the gui extra: pipx install 'interactive-semantic-hunt[gui]'"

# The module that runs the window, which ish starts again after an install.
MODULE = "ish.interfaces.cli.gui"

# The toolkits a window of Linux draws with, each with the extra that
# brings it and what that costs.
TOOLKITS = (
    ("Qt", "gui-qt", "pip installs every part, about 540 MB"),
    (
        "GTK",
        "gui-gtk",
        "pip builds it against the GTK and WebKit of the system, whose "
        "development packages it needs",
    ),
)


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


def _port(text: str) -> int:
    """Return the port that *text* names, for the parser of the flags."""
    if not text.isdecimal() or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError(
            f"{text!r} is no port. Give a number from 1 to 65535."
        )
    return int(text)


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
        "--port",
        type=_port,
        metavar="N",
        help="The port of the tab. The default is the first free port from "
        "8000. A desktop window takes no --port.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Log more: once for the steps, twice for every detail.",
    )
    parser.add_argument(
        "--install-launcher",
        action="store_true",
        help="Put a launcher of the tree in the application menu, "
        "as ish install launcher does.",
    )
    return parser


def _install_launcher(tree: Path) -> int:
    """Put a launcher of *tree* in the menu of this system. Return an exit code."""
    from ish.interfaces import launcher

    try:
        written = launcher.install_for(tree)
    except launcher.LauncherError as exc:
        log.error("%s", exc)
        return 1
    sys.stdout.write(f"{plain_line(str(written))}\n")
    return 0


def offer(
    *,
    window_library: bool,
    platform: str = sys.platform,
    ask: Callable[[str], str] = input,
    write: Callable[[str], object] = sys.stdout.write,
    run: Callable[..., subprocess.CompletedProcess] = programs.run,
) -> bool:
    """Offer to install what the window needs, and install it. Return True when it did.

    *window_library* says that the gui extra is there. On Linux, ask for
    Qt or GTK, the toolkit that draws the window. Elsewhere the system
    draws it, so ask for the gui extra alone.
    """
    from ish.interfaces import extras

    if platform.startswith("linux"):
        write("The window of ish needs a toolkit to draw with on Linux:\n")
        for number, (name, _extra, cost) in enumerate(TOOLKITS, 1):
            write(f"  {number}  {name}: {cost}\n")
        last = len(TOOLKITS) + 1
        write(
            f"  {last}  none: "
            + ("open it in the browser\n" if window_library else "not now\n")
        )
        answer = ask(f"Choose 1 to {last} [1]: ").strip() or "1"
        if answer not in {str(n) for n in range(1, last)}:
            return False
        extra = TOOLKITS[int(answer) - 1][1]
    else:
        answer = ask("The window needs the gui extra of ish. Install it now? [Y/n] ")
        if answer.strip().lower() not in ("", "y", "yes"):
            return False
        extra = "gui"
    chosen = extras.plan(extra)
    write(f"Running: {chosen.line()}\n")
    if not extras.install(chosen, run):
        write(f"The install failed. Run it by hand: {chosen.line()}\n")
        return False
    if not chosen.lasting:
        write("An upgrade of ish may remove it. ish gui offers it again then.\n")
    return True


def _on_a_terminal() -> bool:
    """Return True when a person can answer a question on the terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def main(
    argv: list[str] | None = None,
    *,
    ask_first: Callable[..., bool] = offer,
    interactive: Callable[[], bool] = _on_a_terminal,
    again: Callable[[str, list[str]], None] = os.execv,
) -> int:
    """Run ``ish gui`` with *argv*. Return an exit code.

    When this machine cannot draw a window and a person is at the
    terminal, offer to install what it needs, and start again after it.
    """
    words = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    args = parser.parse_args(words)
    setup_logging(verbosity=args.verbose, color=resolve_color("auto"))
    tree = Path(args.path).expanduser().resolve()
    if not tree.is_dir():
        log.error("%s is no directory.", tree)
        return 1
    if args.install_launcher:
        return _install_launcher(tree)
    try:
        from ish.interfaces.gui import app
    except ImportError:
        if interactive() and ask_first(window_library=False):
            return _start_again(again, words)
        log.error(EXTRA)
        return 1
    drawn_with = "" if args.browser else toolkit()
    if drawn_with and args.port is not None:
        parser.error("--port needs --browser. A desktop window takes a free port.")
    # A line with --port asks for a tab, so offer no toolkit for a window.
    offers = not args.browser and args.port is None
    if offers and not drawn_with and sys.platform.startswith("linux"):
        if interactive() and ask_first(window_library=True):
            return _start_again(again, words)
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
    if args.port is not None and (reason := refusal(args.port)):
        log.error("Cannot use port %d: %s. Give another --port.", args.port, reason)
        return 1
    cap_blas_threads()
    try:
        # The first call keeps the version of this program, before an update changes
        # it on the disk. Refresh then asks for a daemon of the version that runs here.
        bootstrap.build_daemon().close()
        opened = Ish(tree)
    except ConfigError as exc:
        log.error("%s", exc)
        return 1
    with opened as session:
        app.run(session, config_path=user_config_path(), native=native, port=args.port)
    return 0


def _start_again(again: Callable[[str, list[str]], None], words: list[str]) -> int:
    """Start ``ish gui`` again in an interpreter that imports what was installed.

    ``-P`` keeps the working directory, often the tree itself, out of the
    path of the interpreter, so no module of the tree runs.
    """
    again(sys.executable, [sys.executable, "-P", "-m", MODULE, *words])
    return 0


def program() -> int:
    """Run ``ish-gui``. Return an exit code, for Ctrl-C too."""
    return stoppable(main)


if __name__ == "__main__":  # pragma: no cover
    # The Start menu shortcut of Windows runs this module with pythonw.
    sys.exit(program())
