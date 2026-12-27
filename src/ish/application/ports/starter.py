"""Starter protocol definition.

Satisfied by adapters that start the program that keeps the indexes current.
"""

from typing import Protocol, runtime_checkable


class CannotStart(Exception):
    """Raise when the program does not start. The message says why."""


@runtime_checkable
class Starter(Protocol):
    """Contract for the start of the program."""

    def start(self) -> None:
        """Start the program now. Raise ``CannotStart`` when it does not start."""
        ...
