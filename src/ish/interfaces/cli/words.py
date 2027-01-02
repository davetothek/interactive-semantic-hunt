"""``ish words``: the words that mean the same, which a search looks for together.

ish words                          show each wordbook of the tree
ish words find WORD...             show the lines that hold a word
ish words add WORD OTHER...        say that these words mean the same
ish words remove WORD...           take a word out
ish words suggest [WORD...]        show abbreviations that the documents spell out
"""

import argparse
import sys
from collections.abc import Iterator
from pathlib import Path

from ish.application.wordbook import WordbookError
from ish.interfaces import words as book
from ish.interfaces.log import resolve_color, setup_logging
from ish.interfaces.plain import plain
from ish.settings import ConfigError


def main(argv: list[str] | None = None) -> int:
    """Run ``ish words``. Return an exit code."""
    parser = argparse.ArgumentParser(
        prog="ish words",
        description="Say which words mean the same. A search for one also looks for "
        "the others. The words of a tree are in .ish/words.txt, and yours are in "
        "words.txt beside your config file. You can also edit these files.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=book.ACTIONS,
        default=book.FIND,
        metavar="ACTION",
        help=f"One of: {', '.join(book.ACTIONS)}. Without it, show each line.",
    )
    parser.add_argument(
        "words", nargs="*", metavar="WORD", help="A word, or several words in quotes."
    )
    parser.add_argument(
        "--path", type=Path, default=Path(), help="The tree. The default is this one."
    )
    parser.add_argument(
        "--user",
        action="store_true",
        help="Use your own wordbook alone, which is for every tree and every server.",
    )
    args = parser.parse_args(argv)
    setup_logging(color=resolve_color("auto"))
    path = args.path.expanduser().resolve()
    try:
        if not path.exists():
            raise WordbookError(f"No path {path}.")
        said = book.run(
            args.action,
            args.words,
            tree=None if args.user else path,
            texts=lambda: _documents(path),
        )
    except (WordbookError, ConfigError, ValueError, RuntimeError) as exc:
        sys.stderr.write(f"ish words: {plain(str(exc))}\n")
        return 1
    print(plain(said))
    return 0


def _documents(path: Path) -> Iterator[str]:
    """Give the text of each document that the index of *path* holds."""
    from ish.interfaces.python.api import Ish
    from ish.settings import load_settings

    with Ish(path, settings=load_settings(start=path)) as ish:
        yield from ish.documents()
