"""Find the file that ends the process that parses it, and leave that file out.

A parser of C code can end its whole process, and so can a file that takes all
the memory. No ``except`` sees that. So a program that keeps an index current
starts the work again, and asks for the name of each file before its parse.
"""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # For the type checker alone. Each search builds an index that it only reads.
    from ish.application.ports.indexer import Attempt


def tell_nobody(_attempt: "Attempt | None") -> None:
    """Tell nobody."""


@dataclass(frozen=True, slots=True)
class Attempts:
    """What an index run does about files that end its process.

    The run makes no attempt of *leave*. It gives *tell* each attempt before the
    parse, and None after it.
    """

    leave: "Collection[Attempt]" = ()
    tell: "Callable[[Attempt | None], None]" = tell_nobody
