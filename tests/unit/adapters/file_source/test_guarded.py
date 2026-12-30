"""Test a file source that an installed package gives."""

import sys
import threading
from collections.abc import Sequence
from types import MappingProxyType
from typing import Any

import pytest

from ish.adapters.file_source import FILE_SOURCES, _guarded, available_sources
from ish.adapters.file_source._guarded import (
    LABEL_CHARS,
    LABELS_REST,
    RESERVED,
    GuardedSource,
    describe_kinds,
    extension_sources,
)
from ish.adapters.file_source._silence import SourceTimeout
from ish.application.named_sources import may_be_of_a_package
from ish.application.ports.file_source import FileSource, FileSourceError, Labeled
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

    def test_a_kind_that_no_package_can_give_names_no_package(self) -> None:
        """A completion asks for no package where the scheme rules one out."""
        assert not any(may_be_of_a_package(f"{kind}://h/hw") for kind in RESERVED)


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


def labeled(answer: Any) -> tuple[GuardedSource, Inner, Entry]:
    """Return a guarded source that gives the labels *answer*, and what it holds.

    An answer that is an error is raised. The calls of the inner source say how
    often ish asked for the labels.
    """

    class Labels(Inner):
        def labels(self) -> Any:
            return self._answer("labels")

    inner = Labels()
    inner.answers = {"labels": answer, "read": b"text"}
    entry: Any = Entry(lambda url, revision: inner)
    return GuardedSource(entry, URL), inner, entry


class Chapter(str):
    """A text that writes itself in another way, as a member of an enum does."""

    def __str__(self) -> str:
        return f"Chapter.{self.upper()}"


class NoEnd(Sequence):
    """A sequence that gives a wrong length and has no end."""

    read = 0

    def __len__(self) -> int:
        return 1

    def __getitem__(self, index: Any) -> Any:
        self.read += 1
        assert self.read < 100, "ish read past its bound"
        return "brakes"


class Broken(dict):
    """A mapping that fails when somebody reads it."""

    def items(self):
        raise KeyError("no such row")


class TestTheLabelsOfAPackage:
    """A source can say what each of its files is about."""

    def test_the_labels_come_as_the_package_gives_them(self) -> None:
        source, inner, entry = labeled({"a.wiki": ["brakes", "old"], "b.wiki": ()})
        assert source.labels() == {"a.wiki": ("brakes", "old")}
        assert isinstance(source, Labeled)
        assert (entry.loads, inner.calls) == (1, [("labels",)])

    def test_each_question_reaches_the_package(self) -> None:
        """A refresh of another process can bring new labels at any time."""
        source, inner, _entry = labeled({"a.wiki": ["draft"]})
        assert source.labels() == {"a.wiki": ("draft",)}
        inner.answers["labels"] = {"a.wiki": ["brakes"]}
        assert source.labels() == {"a.wiki": ("brakes",)}

    def test_a_source_with_no_such_member_gives_none(self, caplog) -> None:
        source, _inner = guarded()
        assert source.labels() == {}
        assert caplog.records == []

    @pytest.mark.parametrize(
        ("answer", "said"),
        [
            (TimeoutError("slow"), "TimeoutError: slow"),
            (RuntimeError("no"), "RuntimeError: no"),
            (Broken(), "no such row"),
            (["brakes"], "gave labels of the type list"),
            (None, "gave labels of the type NoneType"),
        ],
    )
    def test_labels_that_fail_warn_once_and_every_text_still_reads(
        self, caplog, answer: Any, said: str
    ) -> None:
        """A person types a key while the package waits, so ask it once."""
        source, inner, _entry = labeled(answer)
        assert [source.labels() for _ in range(3)] == [{}, {}, {}]
        assert inner.calls == [("labels",)]
        assert source.read("a.wiki") == b"text"
        (record,) = caplog.records
        assert f"Cannot get the labels of {SHOWN}: " in record.getMessage()
        assert said in record.getMessage()

    def test_a_member_that_is_no_method_warns_once(self, caplog) -> None:
        source, inner = guarded()
        inner.labels = {"a.wiki": ["brakes"]}
        assert source.labels() == {}
        (record,) = caplog.records
        assert "'dict' object is not callable" in record.getMessage()

    def test_the_package_is_asked_again_after_a_rest(self, caplog, monkeypatch) -> None:
        """A window stays open for days, so no failure can last."""
        now = [100.0]
        source, inner, _entry = labeled(ValueError("half written"))
        monkeypatch.setattr(source._unlabeled, "_clock", lambda: now[0])
        assert source.labels() == {}
        inner.answers["labels"] = {"a.wiki": ["brakes"]}
        now[0] += LABELS_REST - 1
        assert source.labels() == {}
        now[0] += 1
        assert source.labels() == {"a.wiki": ("brakes",)}
        assert len(caplog.records) == 1

    def test_a_failure_after_a_good_answer_warns_again(
        self, caplog, monkeypatch
    ) -> None:
        """A server is open for days, and its log must say why each label went."""
        now = [100.0]
        source, inner, _entry = labeled(ValueError("half written"))
        monkeypatch.setattr(source._unlabeled, "_clock", lambda: now[0])
        for answer, given in (
            (ValueError("half written"), {}),
            (ValueError("half written"), {}),
            ({"a.wiki": ["brakes"]}, {"a.wiki": ("brakes",)}),
            (OSError("no such file"), {}),
            (OSError("no such file"), {}),
        ):
            inner.answers["labels"] = answer
            assert source.labels() == given
            now[0] += LABELS_REST
        first, second = [record.getMessage() for record in caplog.records]
        assert "half written" in first
        assert "no such file" in second

    def test_a_wrong_name_after_a_good_answer_warns_again(self, caplog) -> None:
        source, inner, _entry = labeled({"a.wiki": ["two words"]})
        for name in ("two words", "two words", "brakes", "a b"):
            inner.answers["labels"] = {"a.wiki": [name]}
            source.labels()
        first, second = [record.getMessage() for record in caplog.records]
        assert "such as 'two words'" in first
        assert "such as 'a b'" in second

    def test_a_new_run_asks_the_package_again(self) -> None:
        source, inner, _entry = labeled(TimeoutError("slow"))
        assert source.labels() == {}
        inner.answers["labels"] = {"a.wiki": ["brakes"]}
        source.prepare([])
        assert source.labels() == {"a.wiki": ("brakes",)}

    def test_a_package_that_gives_no_source_is_imported_once(self, caplog) -> None:
        entry: Any = Entry(ImportError("no module"))
        source = GuardedSource(entry, URL)
        assert [source.labels() for _ in range(3)] == [{}, {}, {}]
        assert entry.loads == 1
        (record,) = caplog.records
        assert "ImportError: no module" in record.getMessage()

    def test_a_server_that_is_silent_still_gives_its_labels(self) -> None:
        """The labels come from this machine, so no silence of the server counts."""
        source, inner, _entry = labeled({"a.wiki": ["brakes"]})
        inner.answers["read"] = TimeoutError("slow")
        with pytest.raises(SourceTimeout):
            source.read("a.wiki")
        assert source.labels() == {"a.wiki": ("brakes",)}

    def test_what_is_no_label_is_left_out_with_one_warning(self, caplog) -> None:
        long = "x" * (LABEL_CHARS + 1)
        source, _inner, _entry = labeled(
            {
                "a.wiki": ["two words", "brakes", 7],
                "b.wiki": ["two words", long, long[1:]],
                "c.wiki": "brakes",
                "d.wiki": {"brakes"},
                3: ["brakes"],
            }
        )
        expected = {"a.wiki": ("brakes",), "b.wiki": (long[1:],)}
        assert (source.labels(), source.labels()) == (expected, expected)
        (record,) = caplog.records
        assert record.getMessage() == (
            f"ish leaves out 6 of the labels that the 'wiki' source of {SHOWN} gives, "
            "such as 'two words'. A label is one word of at most 64 letters, digits, "
            "'_', '.', and '-'. ish takes the first 1000 different labels of a source."
        )

    @pytest.mark.parametrize(
        ("answer", "shown"),
        [
            ({"a.wiki": [7]}, "a label of the type int"),
            ({"a.wiki": "brakes"}, "labels of the type str"),
            ({7: ["brakes"]}, "a path of the type int"),
            ({"a.wiki": ["https://me:secret@h/x"]}, "'https://h/x"),
            # A cut before the "@" would leave no sign of a password.
            (
                {"a.wiki": [f"https://me:{'secret' * 12}@h/x"]},
                "a label of 87 characters",
            ),
            ({"a.wiki": [f"https://{'secret' * 12}@h/x"]}, "a label of 84 characters"),
        ],
    )
    def test_the_warning_shows_the_first_one_with_no_secret(
        self, caplog, answer: Any, shown: str
    ) -> None:
        source, _inner, _entry = labeled(answer)
        assert source.labels() == {}
        (record,) = caplog.records
        assert f"such as {shown}" in record.getMessage()
        assert "secret" not in record.getMessage()

    def test_a_label_past_the_bound_is_left_out(self, caplog, monkeypatch) -> None:
        monkeypatch.setattr(_guarded, "MOST_LABELS", 2)
        source, _inner, _entry = labeled(
            {"a.wiki": ["one", "two", "three"], "b.wiki": ["one", "four"]}
        )
        assert source.labels() == {"a.wiki": ("one", "two"), "b.wiki": ("one",)}
        (record,) = caplog.records
        assert "leaves out 2 of the labels" in record.getMessage()
        assert "such as 'three'" in record.getMessage()

    def test_a_source_that_gives_too_much_counts_as_none(
        self, caplog, monkeypatch
    ) -> None:
        monkeypatch.setattr(_guarded, "MOST_LABELED", 5)
        source, inner, _entry = labeled({"a.wiki": ["one", "two"], "b.wiki": ["one"]})
        assert source.labels() == {"a.wiki": ("one", "two"), "b.wiki": ("one",)}
        inner.answers["labels"] = {"a.wiki": ["one", "two"], "b.wiki": ["one", "two"]}
        assert source.labels() == {}
        (record,) = caplog.records
        assert "gave more than 5 files and labels" in record.getMessage()

    @pytest.mark.parametrize("labels", [NoEnd(), range(10**12)])
    def test_no_label_past_the_bound_is_read(
        self, caplog, monkeypatch, labels: Sequence[Any]
    ) -> None:
        """A person waits for the answer, so one file must not pass the bound."""
        monkeypatch.setattr(_guarded, "MOST_LABELED", 5)
        source, _inner, _entry = labeled({"a.wiki": labels})
        assert source.labels() == {}
        (record,) = caplog.records
        assert "gave more than 5 files and labels" in record.getMessage()

    def test_a_label_of_an_enum_is_its_value(self) -> None:
        """A list shows the text of a label, and a search compares its value."""
        source, _inner, _entry = labeled({Chapter("a.wiki"): [Chapter("brakes")]})
        assert str(source.labels()) == "{'a.wiki': ('brakes',)}"
        ((path, (label,)),) = source.labels().items()
        assert f"{path} {label}" == "a.wiki brakes"
