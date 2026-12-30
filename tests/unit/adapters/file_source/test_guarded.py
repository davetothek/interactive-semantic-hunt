"""Test a file source that an installed package gives."""

import sys
import threading
from types import MappingProxyType
from typing import Any

import pytest

from ish.adapters.file_source import FILE_SOURCES, available_sources
from ish.adapters.file_source._guarded import (
    GuardedSource,
    describe_kinds,
    extension_sources,
)
from ish.adapters.file_source._silence import SourceTimeout
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.domain.stamp import FileStamp
from tests.unit.packages import SOURCE, Packages

GROUP = "ish.file_sources"
URL = "https://me:secret@wiki.example.invalid/hw?token=hidden"
SHOWN = "https://wiki.example.invalid/hw"
STAMP = FileStamp(3, 5, "v1")


class Inner:
    """A source of a package, whose answers a test sets."""

    def __init__(self, url: str = "", revision: str = "") -> None:
        self.url = url
        self.revision = revision
        self.answers: dict[str, Any] = {}
        self.calls: list[tuple] = []

    def _answer(self, name: str, *args: object) -> Any:
        self.calls.append((name, *args))
        answer = self.answers.get(name)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def listing(self):
        return self._answer("listing")

    def read(self, path, stamp=None):
        return self._answer("read", path, stamp)

    def prepare(self, paths, stamps=None):
        self._answer("prepare", paths, stamps)

    def prefetch(self, paths, stamps=None):
        self._answer("prefetch", paths, stamps)


class Entry:
    """An entry point that gives *made*, and counts each load."""

    name = "wiki"

    def __init__(self, made: Any) -> None:
        self.made = made
        self.loads = 0

    def load(self):
        self.loads += 1
        if isinstance(self.made, Exception):
            raise self.made
        return self.made


def guarded(**answers: Any) -> tuple[GuardedSource, Inner]:
    """Return a guarded source, and the source in it, with *answers*."""
    inner = Inner()
    inner.answers = answers
    source: Any = Entry(lambda url, revision: inner)
    return GuardedSource(source, URL), inner


CALLS = {
    "listing": lambda source: source.listing(),
    "read": lambda source: source.read("a.wiki"),
    "prepare": lambda source: source.prepare(["a.wiki"]),
}


class TestTheKinds:
    """Verify which kinds a package adds, and that nothing is imported for it."""

    def test_a_package_adds_its_kind_beside_the_built_in_ones(
        self, packages: Packages
    ) -> None:
        packages.install_wiki()
        assert available_sources() == FILE_SOURCES
        found = available_sources(("ish-wiki",))
        assert set(found) == {"svn", "git", "confluence", "wiki"}
        source = found["wiki"](URL, "7")
        assert isinstance(source, FileSource)
        assert source.url == SHOWN
        assert "ish_wiki_source" not in sys.modules

        assert list(source.listing()) == ["pages/Watchdog.py"]
        assert sys.modules["ish_wiki_source"].made == [(URL, "7")]

    @pytest.mark.parametrize("kind", ["svn", "git", "http", "https"])
    def test_a_package_replaces_no_built_in_source(
        self, packages: Packages, caplog, kind: str
    ) -> None:
        packages.install("ish-wiki", {GROUP: {kind: "x:y", "wiki": "x:y"}})
        for _ in range(2):
            found = available_sources(("ish-wiki",))
            assert set(found) == {"svn", "git", "confluence", "wiki"}
        assert found["svn"] is FILE_SOURCES["svn"]
        assert found["git"] is FILE_SOURCES["git"]
        (record,) = caplog.records
        assert f"the kind '{kind}', which ish reads itself" in record.getMessage()

    def test_a_package_replaces_no_wiki_that_ish_reads(
        self, packages: Packages, caplog
    ) -> None:
        packages.install("ish-wiki", {GROUP: {"confluence": "x:y"}})
        assert extension_sources(("ish-wiki",)) == {}
        assert available_sources(("ish-wiki",)) == FILE_SOURCES
        assert "kind 'confluence', which ish reads itself" in caplog.text

    @pytest.mark.parametrize("kind", ["Wiki", "1wiki", "wi+ki", "wi_ki"])
    def test_a_name_that_no_scheme_can_give_is_skipped(
        self, packages: Packages, caplog, kind: str
    ) -> None:
        packages.install("ish-wiki", {GROUP: {kind: "x:y"}})
        assert extension_sources(("ish-wiki",)) == {}
        assert "A kind starts with a lowercase letter" in caplog.text

    def test_of_two_packages_the_first_wins_with_a_warning(
        self, packages: Packages, caplog
    ) -> None:
        packages.install_wiki()
        packages.install(
            "ish-other",
            {GROUP: {"wiki": "other_source:WikiSource"}},
            {"other_source": SOURCE.replace("Watchdog", "Other")},
        )
        source = extension_sources(("ish-other", "ish-wiki"))["wiki"](URL, "")
        assert list(source.listing()) == ["pages/Other.py"]
        assert "claim the kind 'wiki'" in caplog.text


class TestTheReport:
    """Verify what a package is said to give."""

    def test_a_kind_in_use_that_does_not_import_is_a_problem(
        self, packages: Packages
    ) -> None:
        packages.install(
            "ish-wiki", {GROUP: {"wiki": "ish_gone:x", "svn": "x:y", "page": "x:y"}}
        )
        kinds, problems = describe_kinds("ish-wiki", {"wiki"}, {})
        assert kinds == ["page"]
        assert "ish-wiki (ish_gone:x) failed to load" in problems[0]
        assert "which ish reads itself" in problems[1]

    def test_a_kind_that_nobody_uses_is_not_imported(self, packages: Packages) -> None:
        packages.install_wiki()
        assert describe_kinds("ish-wiki", set(), {}) == (["wiki"], [])
        assert "ish_wiki_source" not in sys.modules
        assert describe_kinds("ish-wiki", {"wiki"}, {}) == (["wiki"], [])
        assert "ish_wiki_source" in sys.modules

    def test_a_kind_stays_with_the_first_package_when_that_one_is_broken(
        self, packages: Packages
    ) -> None:
        """ish chooses the package by the name of the kind, before the import."""
        packages.install("ish-broken", {GROUP: {"wiki": "ish_gone:x"}})
        packages.install_wiki()
        taken: dict[str, str] = {}
        assert describe_kinds("ish-broken", {"wiki"}, taken)[0] == []
        assert describe_kinds("ish-wiki", {"wiki"}, taken) == (
            [],
            [
                "ish-wiki gives the source kind 'wiki', which ish-broken already "
                "gives. ish uses the first."
            ],
        )


class TestAGoodSource:
    """Verify the guard passes on each call and each answer."""

    def test_each_call_reaches_the_source(self) -> None:
        listed = MappingProxyType({"a/b.wiki": STAMP, "c.wiki": FileStamp(0, 0)})
        source, inner = guarded(listing=listed, read=b"text")
        assert source.listing() == dict(listed)
        assert source.read("c.wiki") == b"text"
        assert source.read("a/b.wiki", STAMP) == b"text"
        source.prepare(["c.wiki"], {"c.wiki": STAMP})
        source.prefetch(["c.wiki"])
        assert inner.calls == [
            ("listing",),
            ("read", "c.wiki", None),
            ("read", "a/b.wiki", STAMP),
            ("prepare", ["c.wiki"], {"c.wiki": STAMP}),
            ("prefetch", ["c.wiki"], None),
        ]

    def test_two_threads_build_one_source(self) -> None:
        made = []
        both = threading.Barrier(2)

        def build(url: str, revision: str) -> Inner:
            made.append(url)
            inner = Inner(url, revision)
            inner.answers = {"read": b""}
            return inner

        entry: Any = Entry(build)
        source = GuardedSource(entry, URL)

        def read() -> None:
            both.wait()
            source.read("a.wiki")

        threads = [threading.Thread(target=read) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert (made, entry.loads) == ([URL], 1)


class TestAForeignError:
    """An IndexError of a source would stop the refresh of each tree after it."""

    @pytest.mark.parametrize("call", sorted(CALLS))
    @pytest.mark.parametrize(
        "error", [IndexError("no line"), MemoryError(), PermissionError("denied")]
    )
    def test_it_arrives_as_an_error_of_the_source(self, call, error) -> None:
        source, _inner = guarded(**{call: error})
        with pytest.raises(FileSourceError) as raised:
            CALLS[call](source)
        assert f"The 'wiki' source of {SHOWN} failed" in str(raised.value)
        assert type(error).__name__ in str(raised.value)

    @pytest.mark.parametrize("call", sorted(CALLS))
    def test_an_error_of_the_port_keeps_its_words(self, call) -> None:
        source, _inner = guarded(**{call: FileSourceError("down")})
        with pytest.raises(FileSourceError) as raised:
            CALLS[call](source)
        assert type(raised.value) is FileSourceError
        assert str(raised.value) == "down"

    @pytest.mark.parametrize("call", sorted(CALLS))
    @pytest.mark.parametrize("error", [FileSourceError, SourceTimeout])
    def test_an_error_of_the_port_holds_no_password(self, call, error) -> None:
        """The package gets the URL with its password, and can quote it."""
        source, _inner = guarded(**{call: error(f"cannot reach {URL}")})
        with pytest.raises(error) as raised:
            CALLS[call](source)
        assert type(raised.value) is error
        assert str(raised.value) == f"cannot reach {SHOWN}"
        assert raised.value.__cause__ is None
        assert raised.value.__suppress_context__

    def test_a_missing_file_holds_no_password(self) -> None:
        source, _inner = guarded(read=FileNotFoundError(f"{URL} is gone"))
        with pytest.raises(FileNotFoundError) as raised:
            source.read("a.wiki")
        assert str(raised.value) == f"{SHOWN} is gone"
        assert raised.value.__suppress_context__

    @pytest.mark.parametrize("error", [FileSourceError, SourceTimeout, ValueError])
    def test_a_failed_prefetch_logs_no_password(self, caplog, error) -> None:
        source, _inner = guarded(prefetch=error(f"cannot reach {URL}"))
        source.prefetch(["a.wiki"])
        assert f"cannot reach {SHOWN}" in caplog.text
        assert "secret" not in caplog.text
        assert "hidden" not in caplog.text

    @pytest.mark.parametrize("call", ["listing", "prepare"])
    def test_a_missing_file_is_an_answer_of_a_read_alone(self, call) -> None:
        source, _inner = guarded(**{call: FileNotFoundError("a.wiki")})
        with pytest.raises(FileSourceError, match="FileNotFoundError"):
            CALLS[call](source)

        source, _inner = guarded(read=FileNotFoundError("a.wiki"))
        with pytest.raises(FileNotFoundError):
            source.read("a.wiki")

    def test_a_timeout_stays_a_timeout(self) -> None:
        """A reader asks a silent server for no other version."""
        source, _inner = guarded(read=TimeoutError("slow"))
        with pytest.raises(TimeoutError) as raised:
            source.read("a.wiki")
        assert isinstance(raised.value, FileSourceError)

    def test_a_message_and_its_cause_hold_no_password(self) -> None:
        source, _inner = guarded(listing=ValueError(f"cannot read {URL}"))
        with pytest.raises(FileSourceError) as raised:
            source.listing()
        assert "secret" not in str(raised.value)
        assert "hidden" not in str(raised.value)
        assert raised.value.__cause__ is None
        assert raised.value.__suppress_context__

    @pytest.mark.parametrize("error", [IndexError("x"), FileSourceError("down")])
    def test_a_prefetch_raises_nothing(self, caplog, error) -> None:
        source, _inner = guarded(prefetch=error)
        source.prefetch(["a.wiki"])
        (record,) = caplog.records
        assert record.levelname == "WARNING"
        assert SHOWN in record.getMessage()


class TestASilentServer:
    """Each file would wait for its whole timeout, and the trees after it too."""

    def test_after_one_timeout_no_other_file_is_asked_for(self, caplog) -> None:
        source, inner = guarded(read=TimeoutError("slow"))
        for path in ("a.wiki", "b.wiki", "c.wiki"):
            with pytest.raises(SourceTimeout, match="slow"):
                source.read(path)
        source.prefetch(["d.wiki"])
        with pytest.raises(SourceTimeout, match="slow"):
            source.listing()
        assert inner.calls == [("read", "a.wiki", None)]
        (record,) = caplog.records
        assert record.levelname == "WARNING"
        assert f"no more of the other files of {SHOWN}" in record.getMessage()

    def test_a_new_run_asks_the_server_again(self) -> None:
        source, inner = guarded(read=TimeoutError("slow"))
        with pytest.raises(SourceTimeout):
            source.read("a.wiki")
        inner.answers = {"read": b"text"}
        source.prepare(["a.wiki"])
        assert source.read("a.wiki") == b"text"

    def test_another_failure_stops_no_later_read(self) -> None:
        source, inner = guarded(read=ValueError("damaged"))
        for path in ("a.wiki", "b.wiki"):
            with pytest.raises(FileSourceError):
                source.read(path)
        assert len(inner.calls) == 2


class TestASourceThatCannotBeBuilt:
    @pytest.mark.parametrize(
        ("made", "said"),
        [
            (ImportError("no module"), "ImportError: no module"),
            (FileNotFoundError("no command"), "FileNotFoundError: no command"),
            (42, "TypeError"),
            (lambda url, revision: 42, "something that is not a file source"),
        ],
    )
    def test_each_call_fails_as_the_source(self, caplog, made, said) -> None:
        entry: Any = Entry(made)
        source = GuardedSource(entry, URL)
        for call in CALLS.values():
            with pytest.raises(FileSourceError, match=said):
                call(source)
        source.prefetch(["a.wiki"])
        assert said in caplog.text


class TestABadAnswer:
    """A partial listing would prune the files it leaves out."""

    @pytest.mark.parametrize(
        "path",
        ["", "/a.wiki", "a//b.wiki", "../a.wiki", "a/./b.wiki", "a/", b"a.wiki", 3],
    )
    def test_a_path_that_names_no_file_fails_the_listing(self, path) -> None:
        source, _inner = guarded(listing={"good.wiki": STAMP, path: STAMP})
        with pytest.raises(FileSourceError, match="a listing with the path"):
            source.listing()

    @pytest.mark.parametrize(
        "stamp",
        [
            None,
            (3, 5, ""),
            FileStamp(-1, 5),
            FileStamp(3, 2**63),
            FileStamp(3.5, 5),  # type: ignore[arg-type]
            FileStamp(True, 5),
            FileStamp(3, 5, None),  # type: ignore[arg-type]
            FileStamp(3, 5, "\ud83d"),
            FileStamp(3, 5, "v1+dirty"),
        ],
    )
    def test_a_stamp_that_the_index_cannot_hold_fails_the_listing(self, stamp) -> None:
        source, _inner = guarded(listing={"good.wiki": STAMP, "bad.wiki": stamp})
        with pytest.raises(FileSourceError, match=r"no valid stamp of bad\.wiki"):
            source.listing()

    @pytest.mark.parametrize("listed", [None, ["a.wiki"], "a.wiki"])
    def test_a_listing_that_is_no_mapping_fails(self, listed) -> None:
        source, _inner = guarded(listing=listed)
        with pytest.raises(FileSourceError, match="a listing of the type"):
            source.listing()

    @pytest.mark.parametrize("data", [None, "text", bytearray(b"text")])
    def test_a_read_that_gives_no_bytes_fails(self, data) -> None:
        source, _inner = guarded(read=data)
        with pytest.raises(FileSourceError, match=r"a text of the type .* a\.wiki"):
            source.read("a.wiki")


class TestTheCreditOfAPackage:
    """A source can give the credit that its texts ask for."""

    def test_the_credit_builds_the_source_once(self) -> None:
        inner = Inner()
        inner.credit = "Example Wiki"
        entry: Any = Entry(lambda url, revision: inner)
        source = GuardedSource(entry, URL)
        assert (source.credit, source.credit) == ("Example Wiki", "Example Wiki")
        assert entry.loads == 1
        assert inner.calls == []

    def test_a_source_with_no_such_member_gives_none(self) -> None:
        source, _inner = guarded()
        assert source.credit == ""

    def test_a_credit_that_is_no_text_warns_once_and_a_text_still_reads(
        self, caplog
    ) -> None:
        source, inner = guarded(read=b"text")
        inner.credit = 7
        with caplog.at_level("WARNING"):
            assert (source.credit, source.credit) == ("", "")
        (record,) = caplog.records
        assert record.getMessage() == (
            f"Cannot get the credit of {SHOWN}: The 'wiki' source of {SHOWN} gave a "
            "credit of the type int"
        )
        assert source.read("a.wiki") == b"text"

    def test_a_package_that_fails_first_gives_its_credit_later(self, caplog) -> None:
        entry: Any = Entry(ImportError("no module"))
        source = GuardedSource(entry, URL)
        assert source.credit == ""
        inner = Inner()
        inner.credit = "Example Wiki"
        entry.made = lambda url, revision: inner
        assert source.credit == "Example Wiki"

    @pytest.mark.parametrize("failure", [TimeoutError("slow"), RuntimeError("no")])
    def test_a_credit_that_fails_is_asked_once_and_every_text_still_reads(
        self, failure: Exception, caplog
    ) -> None:
        """A credit that timed out must not start the silence of the source."""
        asked: list[str] = []

        class Failing(Inner):
            @property
            def credit(self) -> str:
                asked.append("credit")
                raise failure

        inner = Failing()
        inner.answers = {"read": b"text"}
        entry: Any = Entry(lambda url, revision: inner)
        source = GuardedSource(entry, URL)
        assert (source.credit, source.credit) == ("", "")
        assert asked == ["credit"]
        assert source.read("a.wiki") == b"text"
        (record,) = caplog.records
        assert "Cannot get the credit of" in record.getMessage()


class TestTheOriginalOfAPackage:
    """A source can say that the original of each file is a web page."""

    def test_the_answer_builds_the_source_once(self) -> None:
        inner = Inner()
        inner.web_original = True
        entry: Any = Entry(lambda url, revision: inner)
        source = GuardedSource(entry, URL)
        assert (source.web_original, source.web_original) == (True, True)
        assert entry.loads == 1
        assert inner.calls == []

    def test_a_source_with_no_such_member_has_no_page(self) -> None:
        source, _inner = guarded()
        assert source.web_original is False

    def test_an_answer_of_another_type_warns_once_and_counts_as_no(
        self, caplog
    ) -> None:
        source, inner = guarded(read=b"text")
        inner.web_original = "no"
        with caplog.at_level("WARNING"):
            assert (source.web_original, source.web_original) == (False, False)
        (record,) = caplog.records
        assert record.getMessage() == (
            f"Cannot get the web_original of {SHOWN}: The 'wiki' source of {SHOWN} "
            "gave a web_original of the type str"
        )
        assert source.read("a.wiki") == b"text"

    def test_one_member_that_fails_leaves_the_other(self, caplog) -> None:
        source, inner = guarded()
        inner.credit, inner.web_original = 7, True
        assert (source.credit, source.web_original) == ("", True)
        assert len(caplog.records) == 1

    def test_a_package_that_gives_no_source_is_built_once_for_the_question(
        self, caplog
    ) -> None:
        """Each result of a search asks, and each new try would import it again."""
        entry: Any = Entry(ImportError("no module"))
        source = GuardedSource(entry, URL)
        assert [source.web_original for _ in range(3)] == [False] * 3
        assert entry.loads == 1
        (record,) = caplog.records
        assert "Cannot get the web_original of" in record.getMessage()

    def test_a_read_that_builds_the_source_brings_the_answer(self) -> None:
        entry: Any = Entry(ImportError("no module"))
        source = GuardedSource(entry, URL)
        assert source.web_original is False
        inner = Inner()
        inner.web_original, inner.answers = True, {"read": b"text"}
        entry.made = lambda url, revision: inner
        assert source.web_original is False
        assert source.read("a.wiki") == b"text"
        assert source.web_original is True
