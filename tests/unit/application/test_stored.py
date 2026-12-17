"""Verify forget and sweep against a catalog held in memory."""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.ports.index_catalog import (
    IndexCatalog,
    IndexEntry,
    RepositoryCheckout,
)
from ish.application.stored import forget_index, sweep_vectors

REPO = Path("/tmp/tree/repo")
GIT = REPO / ".git"


class FakeCatalog:
    """A catalog that lists fixed entries and records each forget."""

    def __init__(self, *entries: IndexEntry) -> None:
        self.listed = list(entries)
        self.forgotten: list[IndexEntry] = []

    def entries(self) -> list[IndexEntry]:
        return list(self.listed)

    def forget(self, entry: IndexEntry) -> list[Path]:
        self.forgotten.append(entry)
        return [entry.path]

    def shared_store_for(self, repository: Path) -> Path:
        return Path("/tmp/idx") / f"shared-{repository.name}.db"


def entry(name: str, repository: Path | None = GIT, present: bool = True):
    return IndexEntry(
        tree=REPO / name,
        path=Path("/tmp/idx") / f"{name}.db",
        repository=repository,
        checkout=REPO if repository else None,
        present=present,
    )


def test_the_fake_keeps_the_port() -> None:
    assert isinstance(FakeCatalog(), IndexCatalog)


class TestForget:
    def test_every_tree_below_goes_in_order(self) -> None:
        catalog = FakeCatalog(entry("two"), entry("one"), entry("other", None))
        removed = forget_index(catalog, REPO)
        assert list(removed) == [REPO / "one", REPO / "other", REPO / "two"]
        assert removed[REPO / "one"] == [Path("/tmp/idx/one.db")]

    def test_a_gone_tree_goes_too(self) -> None:
        catalog = FakeCatalog(entry("one", present=False))
        assert list(forget_index(catalog, REPO / "one")) == [REPO / "one"]

    def test_a_prefix_is_no_parent(self) -> None:
        catalog = FakeCatalog(entry("one"))
        with pytest.raises(LookupError, match="or a tree under it"):
            forget_index(catalog, REPO / "o")
        assert catalog.forgotten == []

    def test_the_vectors_stay_and_the_log_says_where(self, caplog) -> None:
        catalog = FakeCatalog(entry("one"))
        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            forget_index(catalog, REPO / "one")
        assert any("shared-.git.db" in r.getMessage() for r in caplog.records)

    def test_a_tree_in_no_repository_names_no_store(self, caplog) -> None:
        catalog = FakeCatalog(entry("alone", None))
        with caplog.at_level(logging.INFO, logger="ish.application.stored"):
            forget_index(catalog, REPO / "alone")
        assert not any("--sweep" in r.getMessage() for r in caplog.records)


class TestSweep:
    def _prune(self, calls: list):
        def prune(keeper: IndexEntry, others: Sequence[IndexEntry]) -> int:
            calls.append((keeper, list(others)))
            return 7

        return prune

    def test_every_index_of_the_repository_is_asked(self) -> None:
        gone = entry("gone", present=False)
        catalog = FakeCatalog(entry("one"), gone, entry("x", Path("/tmp/b/.git")))
        calls: list = []

        def identity_of(path: Path) -> RepositoryCheckout:
            return GIT, REPO

        assert sweep_vectors(catalog, REPO, identity_of, self._prune(calls)) == 7
        assert calls == [(entry("one"), [gone])]

    def test_outside_a_repository_the_tree_alone(self) -> None:
        catalog = FakeCatalog(entry("alone", None), entry("one"))
        calls: list = []
        swept = sweep_vectors(
            catalog, REPO / "alone", lambda path: (None, None), self._prune(calls)
        )
        assert swept == 7
        assert calls == [(entry("alone", None), [])]

    def test_nothing_to_ask_is_an_error(self) -> None:
        calls: list = []
        with pytest.raises(LookupError, match="in no repository"):
            sweep_vectors(
                FakeCatalog(), REPO, lambda path: (None, None), self._prune(calls)
            )
        with pytest.raises(LookupError, match="belongs to the repository"):
            sweep_vectors(
                FakeCatalog(), REPO, lambda path: (GIT, REPO), self._prune(calls)
            )
        assert calls == []
