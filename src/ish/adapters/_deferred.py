"""Name a backend in a registry, and import its module at its first use.

A registry is on the path of each search, and a search uses few of the
backends. Interpreter start is most of the cost of a search, so a registry
names each backend as ``module:name``, with the module in its own package.
``tests/unit/adapters/test_layout.py`` imports each of them.
"""

from collections.abc import Iterator, Mapping, MutableMapping
from importlib import import_module
from typing import Any


class Deferred:
    """A class or a function of *package*, by ``module:name``. A call imports it.

    It carries the module and the name of what it stands for, as the class or
    the function does.
    """

    def __init__(self, package: str, place: str) -> None:
        module, _, self.__qualname__ = place.partition(":")
        self.__module__ = f"{package}.{module}"

    def load(self) -> Any:
        """Import the module, and return what the name stands for."""
        return getattr(import_module(self.__module__), self.__qualname__)

    def __call__(self, *args: Any, **options: Any) -> Any:
        return self.load()(*args, **options)


class Backends[T](MutableMapping[str, T]):
    """A registry of *package*, with ``module:name`` for each name.

    A read of an entry imports it, and gives the class or the function itself.
    The names alone import nothing, so a message can list them.
    """

    def __init__(self, package: str, places: Mapping[str, str]) -> None:
        self._held: dict[str, Any] = {
            name: Deferred(package, place) for name, place in places.items()
        }

    def __getitem__(self, name: str) -> T:
        held = self._held[name]
        return held.load() if isinstance(held, Deferred) else held

    def __setitem__(self, name: str, backend: T) -> None:
        self._held[name] = backend

    def __delitem__(self, name: str) -> None:
        del self._held[name]

    def __contains__(self, name: object) -> bool:
        return name in self._held

    def __iter__(self) -> Iterator[str]:
        return iter(self._held)

    def __len__(self) -> int:
        return len(self._held)
