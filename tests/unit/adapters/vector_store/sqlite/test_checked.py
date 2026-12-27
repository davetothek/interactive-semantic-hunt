"""Verify the file that keeps when the last complete check of an index ended."""

import logging
import os
from pathlib import Path

import pytest

from ish.adapters.vector_store._catalog import IndexCatalog
from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.adapters.vector_store.sqlite._checked import (
    checked_file,
    read_checked,
    write_checked,
)
from ish.adapters.vector_store.sqlite._schema import SCHEMA_VERSION
from ish.application.ranking import rank

ENDED = 1_800_000_000.75


@pytest.fixture()
def index(tmp_path: Path) -> Path:
    return tmp_path / "proj-1.db"


def opened(index: Path) -> SqliteVectorStore:
    return SqliteVectorStore(index, model_id="m", root=index.parent, ranker=rank)


def test_the_file_holds_the_time_and_nothing_else(index: Path) -> None:
    write_checked(index, ENDED)
    assert index.with_name("proj-1.db.checked").read_bytes() == b"1800000000"
    assert read_checked(index) == 1_800_000_000.0


def test_a_new_time_replaces_a_longer_text(index: Path) -> None:
    checked_file(index).write_text("not a time, and longer than one")
    write_checked(index, ENDED)
    assert read_checked(index) == 1_800_000_000.0


@pytest.mark.parametrize("text", [b"", b"inf", b"nan", b"-5", b"1e9", b"\xff\x00"])
def test_a_text_that_is_no_time_gives_none(index: Path, text: bytes) -> None:
    checked_file(index).write_bytes(text)
    assert read_checked(index) is None


def test_no_file_gives_none(index: Path) -> None:
    assert read_checked(index) is None


@pytest.mark.skipif(os.name != "posix", reason="Windows keeps no mode bits")
def test_the_user_alone_reads_it(index: Path) -> None:
    write_checked(index, ENDED)
    assert checked_file(index).stat().st_mode & 0o777 == 0o600


def test_a_time_that_nobody_can_write_stops_no_refresh(index: Path, caplog) -> None:
    checked_file(index).mkdir()
    with caplog.at_level(logging.INFO, logger="ish"):
        write_checked(index, ENDED)
    assert "Cannot record the check of the index" in caplog.text
    assert read_checked(index) is None


def test_a_store_records_it_and_the_catalog_gives_it(index: Path) -> None:
    store = opened(index)
    catalog = IndexCatalog(index.parent)
    assert catalog.checked(index) is None
    store.record_check(ENDED)
    store.close()
    assert catalog.checked(index) == 1_800_000_000.0


def test_an_index_that_is_gone_has_no_check(index: Path) -> None:
    """The time of an index that a person deleted by hand can stay."""
    store = opened(index)
    store.record_check(ENDED)
    store.close()
    index.unlink()
    assert checked_file(index).exists()
    assert IndexCatalog(index.parent).checked(index) is None


def test_a_store_that_opens_keeps_it(index: Path) -> None:
    opened(index).close()
    write_checked(index, ENDED)
    opened(index).close()
    assert read_checked(index) == 1_800_000_000.0


@pytest.mark.parametrize("before", ["deleted", "another schema"])
def test_new_tables_have_no_check(index: Path, before: str) -> None:
    """A deleted index can leave its time, and the new one holds no file yet."""
    store = opened(index)
    if before == "another schema":
        store._db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        store._db.commit()
    store.close()
    if before == "deleted":
        index.unlink()
    write_checked(index, ENDED)
    store = opened(index)
    assert store._meta()["schema_version"] == SCHEMA_VERSION
    store.close()
    assert read_checked(index) is None
