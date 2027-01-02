"""The ``ish`` command line.

``run`` is the entry point of ``ish``. It reads the first word and hands
the rest of the line to the program that word names. It imports that
program and no other, so a completion does not pay for a search, and a
search does not pay for a server.
"""

import sys
from collections.abc import Callable

# The exit code a shell gives a command that SIGINT stopped.
STOPPED = 130

# The words that start a line of ish, in the order the help names them.
# The search program takes the first six, and each other one is a program.
PROGRAMS = (
    "search",
    "ask",
    "chat",
    "pick",
    "list",
    "index",
    "gui",
    "remote",
    "install",
    "uninstall",
    "watch",
    "unwatch",
    "words",
    "setup",
    "doctor",
    "update",
    "mcp",
    "daemon",
    "complete",
)


def run(argv: list[str] | None = None) -> int:
    """Run the program the first word names. Return an exit code.

    ``mcp``, ``daemon``, ``complete``, ``gui``, and ``doctor`` are programs of
    their own, which ``ish-mcp``, ``ish-daemon``, ``ish-complete``, and
    ``ish-gui`` also start. ``watch`` and ``unwatch`` choose the paths of
    ``ish daemon``. ``words`` changes a wordbook. ``install`` and
    ``uninstall`` set up what works beside ish.
    ``update`` installs a newer ish. ``remote`` is the program that reads the
    tree of a server.
    ``--version`` alone prints the version, with no search behind it.
    Every other line goes to the search program. The name is not
    ``main``, because that is the module of the search program in this
    package.
    """
    words = list(sys.argv[1:] if argv is None else argv)
    return stoppable(lambda: _program(words))


def stoppable(program: Callable[[], int]) -> int:
    """Run *program*, which Ctrl-C can stop. Return an exit code.

    Ctrl-C stops the program with ``STOPPED`` and one line on stderr, in
    place of a traceback. What the program stopped keeps what it stored:
    an index run keeps each file it wrote, and SQLite rolls back the
    transaction that was open. A program can give the interrupt a text of
    its own.
    """
    try:
        return program()
    except KeyboardInterrupt as stop:
        if sys.stderr.isatty():
            # Clear a busy line, so the message starts a line of its own.
            sys.stderr.write("\r\033[2K")
        sys.stderr.write(f"ish: {str(stop) or 'stopped'}\n")
        return STOPPED


def _program(words: list[str]) -> int:
    """Run the program the first of *words* names, with the rest of them."""
    command = words[0] if words else ""
    if command == "complete":
        from ish.interfaces.cli import complete

        return complete.main(words[1:])
    if command == "daemon":
        from ish.interfaces.cli import daemon

        return daemon.main(words[1:])
    if command == "mcp":
        from ish.interfaces.mcp import server

        return server.main(words[1:], prog="ish mcp")
    if command in ("watch", "unwatch"):
        from ish.interfaces.cli import watch

        return watch.main(words[1:], remove=command == "unwatch")
    if command == "words":
        from ish.interfaces.cli import words as wordbook

        return wordbook.main(words[1:])
    if command in ("install", "uninstall"):
        from ish.interfaces.cli import install

        return install.main(words[1:], remove=command == "uninstall")
    if command == "update":
        from ish.interfaces.cli import update

        return update.main(words[1:])
    if command == "setup":
        from ish.interfaces.cli import setup

        return setup.main(words[1:])
    if command == "doctor":
        from ish.interfaces.cli import doctor

        return doctor.main(words[1:])
    if command == "gui":
        from ish.interfaces.cli import gui

        return gui.main(words[1:])
    if command == "remote":
        from ish.interfaces.cli import remote

        return remote.main(words[1:])
    if words in (["--version"], ["-V"]):
        from ish.interfaces.cli import version

        return version.main()
    from ish.interfaces.cli import main

    return main.main(words)
