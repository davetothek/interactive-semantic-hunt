"""Test the git file source against git upload-pack on this machine."""

import hashlib
import http.client
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ish.adapters import _http
from ish.adapters.file_source._requests import TooLarge
from ish.adapters.file_source._silence import SILENT_SECONDS, SourceTimeout
from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git import source as source_module
from ish.adapters.file_source.git._pack import GitObject, object_id
from ish.adapters.file_source.git._protocol import pkt
from ish.adapters.file_source.git._transport import AGENT, Answered, HttpGit
from ish.application.ports.file_source import (
    Caching,
    FileSource,
    FileSourceError,
)
from ish.domain.stamp import FileStamp
from tests.unit.adapters.file_source.git.local_server import LocalServer, Repository
from tests.unit.adapters.file_source.git.test_pack import pack_of_objects
from tests.unit.adapters.file_source.git.test_transport import basic, refusal
from tests.unit.adapters.file_source.mutations import mutations

URL = "https://git.example.invalid/hw/specs.git"


@pytest.fixture()
def repository(tmp_path: Path) -> Repository:
    made = Repository(tmp_path / "repo")
    made.write("docs/a.adoc", "= A\n")
    made.write("b.md", "# B\n")
    made.write("tools/run.sh", "echo run\n")
    (made.path / "tools/run.sh").chmod(0o755)
    (made.path / "docs/link.adoc").symlink_to("a.adoc")
    made.commit("one")
    return made


def opened(repository: Repository, revision: str = "", **options) -> GitSource:
    return GitSource(URL + "/", revision, request=LocalServer(repository), **options)


class TestListing:
    """Verify a listing names each file of the commit with a stamp from its blob."""

    def test_satisfies_the_port(self, repository) -> None:
        made = opened(repository)
        assert isinstance(made, FileSource)
        assert made.url == URL
        assert GitSource(SIGNED_URL).url == URL

    def test_each_file_is_listed_and_a_link_is_left_out(self, repository) -> None:
        made = opened(repository)
        listed = made.listing()
        assert sorted(listed) == ["b.md", "docs/a.adoc", "tools/run.sh"]
        blob = repository.git("rev-parse", "HEAD:b.md")
        assert listed["b.md"] == source_module.stamp_of(blob)

    def test_a_submodule_is_left_out(self, repository) -> None:
        commit = repository.git("rev-parse", "HEAD")
        repository.git(
            "update-index", "--add", "--cacheinfo", f"160000,{commit},vendor/lib"
        )
        repository.git("commit", "-q", "-m", "sub")
        assert "vendor/lib" not in opened(repository).listing()

    def test_a_changed_file_has_a_new_stamp_and_the_others_keep_theirs(
        self, repository
    ) -> None:
        made = opened(repository)
        first = made.listing()
        repository.write("b.md", "# B, again\n")
        repository.commit("two")
        second = made.listing()
        assert second["b.md"] != first["b.md"]
        assert second["docs/a.adoc"] == first["docs/a.adoc"]

    def test_one_listing_costs_three_requests(self, repository) -> None:
        server = LocalServer(repository)
        GitSource(URL, request=server).listing()
        assert server.requests == [
            "info/refs?service=git-upload-pack",
            "ls-refs",
            "fetch",
        ]


class TestRevisions:
    """Verify a branch, a tag, a ref, and a commit id each name their commit."""

    @pytest.fixture()
    def history(self, repository) -> dict[str, str]:
        first = repository.git("rev-parse", "HEAD")
        repository.git("tag", "-a", "v1", "-m", "one")
        repository.git("tag", "light")
        repository.git("checkout", "-q", "-b", "next")
        repository.write("next.md", "# Next\n")
        second = repository.commit("next")
        repository.git("checkout", "-q", "main")
        return {"first": first, "second": second}

    @pytest.mark.parametrize(
        ("revision", "commit"),
        [
            ("", "first"),
            ("main", "first"),
            ("next", "second"),
            ("refs/heads/next", "second"),
            ("v1", "first"),
            ("light", "first"),
        ],
    )
    def test_a_name_reaches_its_commit(self, repository, history, revision, commit):
        listed = opened(repository, revision).listing()
        assert ("next.md" in listed) == (commit == "second")

    def test_a_commit_id_is_read_as_it_is(self, repository, history) -> None:
        server = LocalServer(repository)
        listed = GitSource(URL, history["second"], request=server).listing()
        assert "next.md" in listed
        assert "ls-refs" not in server.requests

    def test_a_tag_object_named_by_its_id_reaches_its_commit(
        self, repository, history
    ) -> None:
        tag = repository.git("rev-parse", "v1")
        assert tag != history["first"]
        assert "next.md" not in opened(repository, tag).listing()

    def test_an_unknown_name_fails(self, repository) -> None:
        with pytest.raises(FileSourceError, match="no branch or tag 'gone'"):
            opened(repository, "gone").listing()


class TestRead:
    """Verify a read fetches the files the scan asks for in batches."""

    def test_a_read_returns_the_content(self, repository) -> None:
        made = opened(repository)
        made.listing()
        assert made.read("docs/a.adoc") == b"= A\n"

    def test_the_queued_files_come_in_one_request(self, repository) -> None:
        server = LocalServer(repository)
        made = GitSource(URL, request=server)
        made.listing()
        made.prepare(["b.md", "docs/a.adoc", "tools/run.sh", "gone.md"])
        server.requests.clear()
        assert made.read("b.md") == b"# B\n"
        assert made.read("docs/a.adoc") == b"= A\n"
        assert made.read("tools/run.sh") == b"echo run\n"
        assert server.requests == ["fetch"]

    def test_a_batch_stops_at_its_size(self, repository, monkeypatch) -> None:
        monkeypatch.setattr(source_module, "BATCH", 2)
        server = LocalServer(repository)
        made = GitSource(URL, request=server)
        made.listing()
        made.prepare(["b.md", "docs/a.adoc", "tools/run.sh"])
        server.requests.clear()
        for name in ("b.md", "docs/a.adoc", "tools/run.sh"):
            made.read(name)
        assert server.requests == ["fetch", "fetch"]

    def test_a_path_the_commit_lacks_is_not_found(self, repository) -> None:
        made = opened(repository)
        made.listing()
        with pytest.raises(FileNotFoundError):
            made.read("gone.md")


class TestAReadOfTheIndexedVersion:
    """Verify a reader gets the blob its stamp names, after a newer commit too.

    A search reads the text of a chunk from the server, and a commit
    lands before the next refresh. Read at the newest commit, the lines
    of the chunk point into another text.
    """

    def test_the_stamp_holds_the_whole_blob_id(self, repository) -> None:
        stamp = opened(repository).listing()["b.md"]
        assert len(stamp.version) == 40
        assert stamp == source_module.stamp_of(stamp.version)

    def test_a_reader_gets_the_indexed_text_and_lists_nothing(self, repository) -> None:
        stamp = opened(repository).listing()["b.md"]
        repository.write("b.md", "# B, again\n")
        repository.commit("two")
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)

        assert reader.read("b.md", stamp) == b"# B\n"
        assert server.requests == ["fetch"]
        assert reader.read("b.md") == b"# B, again\n"

    def test_a_blob_the_server_does_not_send_fails(self, repository) -> None:
        stamp = opened(repository).listing()["b.md"]
        made = GitSource(URL, request=_answers(repository, pack_of_objects([])))
        with pytest.raises(FileSourceError, match="sent no content for b.md"):
            made.read("b.md", stamp)

    def test_a_stamp_with_no_version_reads_the_newest(self, repository) -> None:
        made = opened(repository)
        assert made.read("b.md", FileStamp(1, 2)) == b"# B\n"


class TestQueuedReadsOfTheIndexedVersion:
    """Verify a reader of indexed versions fetches its queued files together.

    A server took 6 to 7 s for each fetch. A reader that fetched one
    file a request spent 176 s on one specification of 26 files.
    """

    def test_the_queued_versions_come_in_one_request(self, repository) -> None:
        stamps = opened(repository).listing()
        names = ["b.md", "docs/a.adoc", "tools/run.sh"]
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)
        reader.prepare(names, {name: stamps[name] for name in names})
        for name in names:
            reader.read(name, stamps[name])
        assert server.requests == ["fetch"]

    def test_a_queued_path_with_no_version_is_left_out(self, repository) -> None:
        stamps = opened(repository).listing()
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)
        reader.prepare(["b.md", "docs/a.adoc"], {"b.md": stamps["b.md"]})
        assert reader.read("b.md", stamps["b.md"]) == b"# B\n"
        assert server.requests == ["fetch"]


class TestAFileReadBeforeIsKept:
    """Verify a file that many files include is fetched once, within a size."""

    def test_a_second_read_fetches_nothing(self, repository) -> None:
        stamps = opened(repository).listing()
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)
        reader.read("b.md", stamps["b.md"])
        reader.read("docs/a.adoc", stamps["docs/a.adoc"])
        reader.read("b.md", stamps["b.md"])
        assert server.requests == ["fetch", "fetch"]

    def test_a_drop_gives_the_memory_back(self, repository) -> None:
        stamps = opened(repository).listing()
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)
        assert isinstance(reader, Caching)
        reader.read("b.md", stamps["b.md"])
        reader.drop()
        assert (reader._held, len(reader._blobs)) == (0, 0)
        assert reader.read("b.md", stamps["b.md"]) == b"# B\n"
        assert server.requests == ["fetch", "fetch"]

    def test_the_oldest_file_goes_past_the_size(self, repository, monkeypatch) -> None:
        # "# B\n" and "= A\n" are 4 bytes each, so 6 bytes keep one.
        monkeypatch.setattr(source_module, "CACHE_BYTES", 6)
        stamps = opened(repository).listing()
        server = LocalServer(repository)
        reader = GitSource(URL, request=server)
        reader.read("b.md", stamps["b.md"])
        reader.read("docs/a.adoc", stamps["docs/a.adoc"])
        reader.read("docs/a.adoc", stamps["docs/a.adoc"])
        reader.read("b.md", stamps["b.md"])
        assert server.requests == ["fetch", "fetch", "fetch"]

    def test_a_file_larger_than_the_size_is_still_read(
        self, repository, monkeypatch
    ) -> None:
        monkeypatch.setattr(source_module, "CACHE_BYTES", 1)
        made = opened(repository)
        made.listing()
        assert made.read("b.md") == b"# B\n"


class TestSettling:
    """Verify a session that never lists follows its branch. A run keeps its commit."""

    def test_a_read_before_a_listing_settles_a_commit(self, repository) -> None:
        assert opened(repository).read("b.md") == b"# B\n"

    def test_a_session_asks_again_after_a_while(self, repository) -> None:
        now = [0.0]
        server = LocalServer(repository)
        made = GitSource(URL, request=server, clock=lambda: now[0])
        assert made.read("b.md") == b"# B\n"
        repository.write("b.md", "# B, again\n")
        repository.commit("two")
        assert made.read("b.md") == b"# B\n"
        now[0] = source_module.SETTLE_SECONDS + 1
        assert made.read("b.md") == b"# B, again\n"

    def test_an_unmoved_branch_fetches_no_tree_again(self, repository) -> None:
        now = [0.0]
        server = LocalServer(repository)
        made = GitSource(URL, request=server, clock=lambda: now[0])
        made.read("b.md")
        server.requests.clear()
        now[0] = source_module.SETTLE_SECONDS + 1
        made.read("docs/a.adoc")
        assert server.requests == ["ls-refs", "fetch"]

    def test_a_listed_run_keeps_the_commit_it_listed(self, repository) -> None:
        now = [0.0]
        made = GitSource(URL, request=LocalServer(repository), clock=lambda: now[0])
        made.listing()
        repository.write("b.md", "# B, again\n")
        repository.commit("two")
        now[0] = source_module.SETTLE_SECONDS + 1
        assert made.read("b.md") == b"# B\n"


class TestServers:
    """Verify a server that cannot serve a partial clone, or answers badly, fails."""

    def test_a_server_without_a_filter_fails(self, repository) -> None:
        made = GitSource(URL, request=LocalServer(repository, partial=False))
        with pytest.raises(FileSourceError, match="does not allow a partial clone"):
            made.listing()

    def test_a_pack_without_the_commit_fails(self, repository) -> None:
        made = GitSource(
            URL, "a" * 40, request=_answers(repository, pack_of_objects([]))
        )
        with pytest.raises(FileSourceError, match="sent no commit"):
            made.listing()

    def test_a_pack_without_the_tree_fails(self, repository) -> None:
        commit = b"tree " + b"b" * 40 + b"\n\nmessage\n"
        pack = pack_of_objects([(1, commit)])
        from ish.adapters.file_source.git._pack import GitObject, object_id

        oid = object_id(GitObject(1, commit))
        made = GitSource(URL, oid, request=_answers(repository, pack))
        with pytest.raises(FileSourceError, match="sent no tree"):
            made.listing()

    @pytest.mark.parametrize(
        "entry",
        [b"100644", b"100644 a.md", b"100644 a.md\0" + b"c" * 19],
    )
    def test_a_damaged_tree_fails_as_the_server(self, repository, entry) -> None:
        """A tree that cannot be read raises the error of a server, not ValueError.

        A refresh catches the error of a server and goes on with the
        other trees.
        """
        from ish.adapters.file_source.git._pack import GitObject, object_id

        tree = GitObject(2, entry)
        commit = b"tree " + object_id(tree).encode() + b"\n\nmessage\n"
        pack = pack_of_objects([(1, commit), (2, entry)])
        oid = object_id(GitObject(1, commit))
        made = GitSource(URL, oid, request=_answers(repository, pack))
        with pytest.raises(FileSourceError, match="sent a damaged tree"):
            made.listing()

    def test_a_fetch_that_brings_no_blob_fails(self, repository) -> None:
        server = LocalServer(repository)
        made = GitSource(URL, request=server)
        made.listing()

        def empty(path: str, body: bytes | None, limit: int) -> bytes:
            return _packfile(pack_of_objects([]))

        made._request = empty
        with pytest.raises(FileSourceError, match="sent no content for b.md"):
            made.read("b.md")

    def test_a_server_that_allows_no_filter_fails_each_time(self, repository) -> None:
        """The second call took the answer that the first call refused."""
        made = GitSource(URL, request=LocalServer(repository, partial=False))
        for _ in range(2):
            with pytest.raises(FileSourceError, match="does not allow a partial clone"):
                made.listing()

    @pytest.mark.parametrize("oid", ["", "main", "a" * 39, "z" * 40, "a" * 41])
    def test_a_branch_with_no_object_id_fails(self, repository, oid) -> None:
        server = LocalServer(repository)

        def answer(path: str, body: bytes | None, limit: int) -> bytes:
            if body is None:
                return server(path, body, limit)
            return pkt(f"{oid} HEAD") + b"0000"

        with pytest.raises(FileSourceError) as caught:
            GitSource(URL, request=answer).listing()
        assert str(caught.value) == f"{URL} sent no object id for HEAD"

    @pytest.mark.parametrize("kind", [1, 4], ids=["commit", "tag"])
    @pytest.mark.parametrize("data", [b"", b"tree", b"tree main\n", b"\xff\xfe\n"])
    def test_a_damaged_commit_or_tag_fails(self, repository, kind, data) -> None:
        """A first line that is not text raised a UnicodeDecodeError."""
        oid = object_id(GitObject(kind, data))
        pack = pack_of_objects([(kind, data)])
        made = GitSource(URL, oid, request=_answers(repository, pack))
        with pytest.raises(FileSourceError) as caught:
            made.listing()
        assert str(caught.value) == f"{URL} sent a damaged commit or tag"


SIGNED_URL = URL.replace("https://", "https://user:secret@")


class TestADamagedReplyFailsOneTree:
    """A damaged reply of a server stopped every tree after its own.

    A refresh goes on past an OSError alone, which a ``FileSourceError``
    is. git names an object by the hash of its content, so a reply gives
    the right files or that error, and never a wrong or a short listing.
    """

    FILES = {"b.md": b"# B\n", "docs/a.adoc": b"= A\n", "tools/run.sh": b"echo run\n"}

    def check_error(self, exc: Exception) -> None:
        """Verify the text of *exc* names the server, and is safe to show."""
        said = str(exc)
        assert "https://git.example.invalid/hw/specs.git" in said
        assert "secret" not in said
        assert said.isprintable()

    @pytest.mark.parametrize("damaged", range(4), ids=["info", "refs", "tree", "blobs"])
    def test_a_mutated_reply_gives_the_files_or_the_error(
        self, repository, damaged
    ) -> None:
        server = LocalServer(repository)
        replies: list[bytes] = []

        def record(path: str, body: bytes | None, limit: int) -> bytes:
            replies.append(server(path, body, limit))
            return replies[-1]

        def files_of(made: GitSource) -> dict[str, bytes]:
            names = list(made.listing())
            made.prepare(names)
            return {name: made.read(name) for name in names}

        assert files_of(GitSource(SIGNED_URL, request=record)) == self.FILES
        assert len(replies) == 4

        failed = 0
        for reply in mutations(replies[damaged], 1000):
            answers = [*replies[:damaged], reply, *replies[damaged + 1 :]]

            def replay(path: str, body: bytes | None, limit: int) -> bytes:
                # A read of a blob that did not come asks once more.
                return answers.pop(0) if len(answers) > 1 else answers[0]  # noqa: B023

            try:
                assert files_of(GitSource(SIGNED_URL, request=replay)) == self.FILES
            except FileSourceError as exc:
                self.check_error(exc)
                failed += 1
        assert failed > 100

    def test_a_mutated_batch_answer_gives_the_object_or_the_error(self, kept) -> None:
        server = cache(LocalServer(kept))
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        whole: list[bytes] = []

        def record(url: str, body: bytes | None, headers, limit: int) -> bytes:
            answer = lfs(url, body, headers, limit)
            whole.append(answer)
            return answer

        made = GitSource(SIGNED_URL, request=server, send=record)
        assert made.read("deck.pptx") == SLIDES

        failed = 0
        for reply in mutations(whole[0], 1000):

            def answer(request, timeout: float, limit: int) -> bytes:
                if request.full_url.endswith("/info/lfs/objects/batch"):
                    return reply  # noqa: B023
                if hashlib.sha256(SLIDES).hexdigest() in request.full_url:
                    return SLIDES
                raise refusal(404, "Not Found")

            sender = HttpGit(SIGNED_URL, credentials=lambda _url: None, opener=answer)
            made = GitSource(SIGNED_URL, request=server, send=sender.send)
            try:
                assert made.read("deck.pptx") == SLIDES
            except FileSourceError as exc:
                self.check_error(exc)
                failed += 1
        assert failed > 100


def _packfile(pack: bytes) -> bytes:
    """Return a fetch answer that holds *pack* in its data band."""
    return pkt("packfile") + b"%04x" % (len(pack) + 5) + b"\x01" + pack + b"0000"


def _answers(repository: Repository, pack: bytes):
    """Return a server that advertises from *repository* and fetches *pack*."""
    real = LocalServer(repository)

    def answer(path: str, body: bytes | None, limit: int) -> bytes:
        if body is None:
            return real(path, body, limit)
        return _packfile(pack)

    return answer


class TestAFetchPastItsLimit:
    """A server decided how much memory a fetch takes. Each fetch now has a limit.

    A batch of large files can pass a limit that each file is under, so
    such a batch must get smaller, and every file must still read.
    """

    @pytest.fixture()
    def large(self, tmp_path: Path, monkeypatch) -> Repository:
        made = Repository(tmp_path / "large")
        for name in "abcde":
            made.write(f"{name}.md", name * 1000)
        made.commit()
        monkeypatch.setattr(limits, "PACK_BYTES", 2500)
        return made

    def test_each_request_carries_its_limit(self, repository) -> None:
        asked: list[int] = []
        server = LocalServer(repository)

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            asked.append(limit)
            return server(path, body, limit)

        GitSource(URL, request=request).listing()
        assert asked == [limits.REFS_BYTES, limits.REFS_BYTES, limits.PACK_BYTES]

    def test_a_batch_that_is_too_large_gets_smaller(self, large) -> None:
        server = LocalServer(large)
        made = GitSource(URL, request=server)
        names = sorted(made.listing())
        made.prepare(names)
        server.requests.clear()
        assert [made.read(name) for name in names] == [
            name[0].encode() * 1000 for name in names
        ]
        # The batch of five fails, then two come at a time, then the last.
        assert server.requests == ["fetch"] * 4

    def test_a_prefetch_that_is_too_large_gets_smaller(self, large) -> None:
        server = LocalServer(large)
        made = GitSource(URL, request=server)
        names = sorted(made.listing())
        made.prefetch(names)
        assert made.read("e.md") == b"e" * 1000

    def test_a_file_past_the_limit_fails_and_names_it(self, large, monkeypatch) -> None:
        monkeypatch.setattr(limits, "OBJECT_BYTES", 900)
        made = opened(large)
        made.listing()
        with pytest.raises(FileSourceError, match="holds an object of 1000 bytes"):
            made.read("a.md")


class TestOneFileOverTheLimit:
    """One file past a limit made the small files beside it fail.

    Each read that waited for the batch got the error of the large file.
    Then each request fetched one file until the source ended, so a tree
    of 300 files took a request for nearly each of them.
    """

    SMALL = [f"{n:03}.md" for n in range(300)]
    LARGE = "150-large.md"

    @pytest.fixture()
    def mixed(self, tmp_path: Path, monkeypatch) -> Repository:
        made = Repository(tmp_path / "mixed")
        for name in self.SMALL:
            made.write(name, f"{name}\n")
        made.write(self.LARGE, "x" * 5000)
        made.commit()
        monkeypatch.setattr(limits, "OBJECT_BYTES", 4000)
        return made

    def opened(self, repository: Repository) -> tuple[GitSource, "Recording"]:
        """Return a source that listed *repository* before the limit counts."""
        server = Recording(repository)
        made = GitSource(URL, request=server)
        with pytest.MonkeyPatch.context() as patch:
            # The tree of the many files is one object past the lowered limit.
            patch.setattr(limits, "OBJECT_BYTES", 1 << 20)
            made.listing()
        return made, server

    def fetches_of_small(self, repository: Repository) -> int:
        """Return how many requests get the small files with no large one."""
        made, server = self.opened(repository)
        made.prepare(self.SMALL)
        for name in self.SMALL:
            made.read(name)
        return len(server.fetches)

    @pytest.mark.parametrize("threads", [1, 4])
    def test_only_the_large_file_fails(self, mixed, threads) -> None:
        plain = self.fetches_of_small(mixed)
        assert plain == 5
        made, server = self.opened(mixed)
        names = sorted([*self.SMALL, self.LARGE])
        made.prepare(names)

        def outcome(name: str) -> bytes | str:
            try:
                return made.read(name)
            except FileSourceError as exc:
                return str(exc)

        with ThreadPoolExecutor(threads) as pool:
            read = dict(zip(names, pool.map(outcome, names), strict=True))
        assert "holds an object of 5000 bytes" in str(read.pop(self.LARGE))
        assert read == {name: f"{name}\n".encode() for name in self.SMALL}
        # A batch that fails gets smaller three times, and the files that each
        # smaller batch leaves out come in batches of its size.
        assert len(server.fetches) <= plain + 15
        assert made._pending == {}

    def test_a_read_that_waits_beside_the_large_file_gets_its_own(
        self, mixed, monkeypatch
    ) -> None:
        """The wait for a small file ended with the error of the large one."""
        waits = threading.Event()
        parked_waits(monkeypatch, waits)
        server = LocalServer(mixed)
        entered = threading.Event()

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                entered.set()
                assert waits.wait(WAIT_SECONDS)
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(limits, "OBJECT_BYTES", 1 << 20)
            made.listing()
        made.prepare([self.LARGE, *self.SMALL])

        large = Reading(made, self.LARGE)
        assert entered.wait(WAIT_SECONDS)
        small = Reading(made, "062.md")
        with pytest.raises(FileSourceError, match="holds an object of 5000 bytes"):
            large.result()
        assert small.result() == b"062.md\n"

    def test_the_batch_grows_again(self, mixed) -> None:
        made, server = self.opened(mixed)
        made.prepare([self.LARGE, *self.SMALL])
        with pytest.raises(FileSourceError, match="holds an object of 5000 bytes"):
            made.read(self.LARGE)
        for name in self.SMALL:
            made.read(name)
        sizes = [len(fetch) for fetch in server.fetches]
        assert sizes == [64, 16, 4, 1, 64, 64, 64, 64, 44]

    def test_a_large_file_is_fetched_alone_after_it_failed(self, mixed) -> None:
        made, server = self.opened(mixed)
        made.prepare([self.LARGE, *self.SMALL])
        for _ in range(2):
            with pytest.raises(FileSourceError, match="holds an object of 5000"):
                made.read(self.LARGE)
        assert [len(fetch) for fetch in server.fetches] == [64, 16, 4, 1, 1]
        # A new run asks again, because a server can change its answer.
        made.prepare([self.LARGE, *self.SMALL])
        with pytest.raises(FileSourceError, match="holds an object of 5000"):
            made.read(self.LARGE)
        assert len(server.fetches[5]) == 64

    def test_a_prefetch_goes_on_past_the_large_file(self, mixed, caplog) -> None:
        caplog.set_level(logging.DEBUG, logger=source_module.__name__)
        made, server = self.opened(mixed)
        made.prefetch([self.LARGE, *self.SMALL])
        asked = len(server.fetches)
        assert asked == 9
        assert [made.read(name) for name in self.SMALL] == [
            f"{name}\n".encode() for name in self.SMALL
        ]
        assert len(server.fetches) == asked
        assert "Cannot prefetch a file of" in caplog.text

    def test_large_files_that_fit_come_in_smaller_batches(
        self, tmp_path, monkeypatch
    ) -> None:
        """The size of the last files sets how many the next request fetches."""
        repository = Repository(tmp_path / "even")
        names = [f"{n:03}.md" for n in range(200)]
        for name in names:
            repository.write(name, name * 100)
        repository.commit()
        made, server = self.opened(repository)
        monkeypatch.setattr(limits, "PACK_BYTES", 40 * 600)
        made.prepare(names)
        for name in names:
            made.read(name)
        sizes = [len(fetch) for fetch in server.fetches]
        # The first batch of 64 is too large. 40 files fill one fetch, so 20
        # fill the half of it that a batch aims at.
        assert sizes == [64, 16, 16, 16, 16, 20, 20, 20, 20, 20, 20, 16]


class TestDefaults:
    """Verify a source with no request speaks HTTP, and a commit id stays."""

    def test_a_source_with_no_request_speaks_http(self) -> None:
        from ish.adapters.file_source.git._transport import HttpGit

        assert isinstance(GitSource(URL)._request, HttpGit)

    def test_a_commit_id_is_never_asked_for_again(self, repository) -> None:
        now = [0.0]
        commit = repository.git("rev-parse", "HEAD")
        server = LocalServer(repository)
        made = GitSource(URL, commit, request=server, clock=lambda: now[0])
        made.read("b.md")
        server.requests.clear()
        now[0] = source_module.SETTLE_SECONDS + 1
        made.read("docs/a.adoc")
        assert server.requests == ["fetch"]

    def test_two_paths_of_one_content_fetch_it_once(self, repository) -> None:
        repository.write("copy.md", "# B\n")
        repository.commit("copy")
        made = opened(repository)
        made.listing()
        made.prepare(["b.md", "copy.md"])
        assert made.read("b.md") == made.read("copy.md") == b"# B\n"


def lfs_pointer(content: bytes) -> str:
    """Return the pointer that Git LFS stores in the blob of *content*."""
    oid = hashlib.sha256(content).hexdigest()
    return (
        f"version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{oid}\nsize {len(content)}\n"
    )


class LfsServer:
    """Answer the batch API of Git LFS and each download, and record each request.

    *objects* holds the content of each object by its SHA-256. *errors*
    gives the error of the batch answer for an object.
    """

    def __init__(
        self,
        objects: dict[str, bytes],
        errors: dict[str, dict] | None = None,
    ) -> None:
        self.objects = objects
        self.errors = errors or {}
        self.requests: list[tuple[str, bytes | None, dict[str, str]]] = []
        self.limits: list[int] = []

    def __call__(self, url: str, body: bytes | None, headers, limit: int) -> bytes:
        self.requests.append((url, body, dict(headers)))
        self.limits.append(limit)
        if url.endswith("/info/lfs/objects/batch"):
            answers = []
            for asked in json.loads(body or b"")["objects"]:
                oid = asked["oid"]
                if oid in self.errors:
                    answers.append({"oid": oid, "error": self.errors[oid]})
                    continue
                download = {
                    "href": f"https://media.example.com/lfs/{oid}?token=t",
                    "header": {"Authorization": "RemoteAuth t"},
                }
                answers.append({**asked, "actions": {"download": download}})
            return json.dumps({"transfer": "basic", "objects": answers}).encode()
        oid = urlsplit(url).path.rsplit("/", 1)[1]
        data = self.objects[oid]
        if len(data) > limit:
            raise TooLarge(f"{url} sent more than {limit} bytes")
        return data

    @property
    def batches(self) -> list[dict]:
        return [
            json.loads(body or b"")
            for url, body, _headers in self.requests
            if url.endswith("/info/lfs/objects/batch")
        ]


SLIDES = b"PK\x03\x04" + bytes(range(256)) * 4
SHEET = b"PK\x03\x04" + b"cells" * 100


class TestAFileKeptInGitLfs:
    """Verify a file that a tree keeps in Git LFS reads as its object.

    A blob of such a file holds a pointer of about 130 bytes, not the
    file. A parser must get the object, as a checkout holds it.
    """

    def source(self, repository, lfs: LfsServer) -> tuple[GitSource, LocalServer]:
        server = LocalServer(repository)
        made = GitSource(URL, request=server, send=lfs)
        made.listing()
        return made, server

    def test_a_pointer_reads_as_its_object(self, kept) -> None:
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        made, _server = self.source(kept, lfs)
        assert made.read("deck.pptx") == SLIDES
        batch_url, body, headers = lfs.requests[0]
        assert batch_url == f"{URL}/info/lfs/objects/batch"
        assert json.loads(body or b"") == {
            "operation": "download",
            "transfers": ["basic"],
            "objects": [
                {"oid": hashlib.sha256(SLIDES).hexdigest(), "size": len(SLIDES)}
            ],
        }
        assert headers == {
            "Accept": "application/vnd.git-lfs+json",
            "Content-Type": "application/vnd.git-lfs+json",
        }
        href, nobody, given = lfs.requests[1]
        assert href.startswith("https://media.example.com/lfs/")
        assert nobody is None
        assert given == {"Authorization": "RemoteAuth t"}

    def test_the_pointers_of_one_fetch_go_in_one_batch_request(self, kept) -> None:
        lfs = LfsServer(
            {
                hashlib.sha256(SLIDES).hexdigest(): SLIDES,
                hashlib.sha256(SHEET).hexdigest(): SHEET,
            }
        )
        made, server = self.source(kept, lfs)
        made.prepare(["deck.pptx", "b.md", "sheet.xlsx"])
        server.requests.clear()
        assert made.read("deck.pptx") == SLIDES
        assert made.read("b.md") == b"# B\n"
        assert made.read("sheet.xlsx") == SHEET
        assert server.requests == ["fetch"]
        assert len(lfs.batches) == 1
        assert len(lfs.batches[0]["objects"]) == 2
        assert len(lfs.requests) == 3

    def test_an_object_that_does_not_agree_with_its_pointer_fails(self, kept) -> None:
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES[:-1] + b"?"})
        made, _server = self.source(kept, lfs)
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value) == (
            f"{URL} keeps deck.pptx in Git LFS, and ish cannot read it: "
            f"{URL} sent an object that does not agree with its pointer"
        )

    def test_an_object_of_another_size_fails(self, kept) -> None:
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES[:-1]})
        made, _server = self.source(kept, lfs)
        with pytest.raises(FileSourceError, match="does not agree with its pointer"):
            made.read("deck.pptx")

    def test_a_server_without_lfs_fails_with_the_reason(self, kept) -> None:
        def no_lfs(url: str, body: bytes | None, headers, limit) -> bytes:
            raise FileSourceError(f"{url} answered 404 Not Found")

        server = LocalServer(kept)
        made = GitSource(URL, request=server, send=no_lfs)
        made.listing()
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value) == (
            f"{URL} keeps deck.pptx in Git LFS, and ish cannot read it: "
            f"{URL}/info/lfs/objects/batch answered 404 Not Found"
        )
        assert not isinstance(caught.value, FileNotFoundError)

    def test_an_object_error_fails_that_file_and_keeps_the_others(self, kept) -> None:
        slides = hashlib.sha256(SLIDES).hexdigest()
        lfs = LfsServer(
            {hashlib.sha256(SHEET).hexdigest(): SHEET},
            errors={slides: {"code": 404, "message": "Object does not exist"}},
        )
        made, server = self.source(kept, lfs)
        made.prepare(["deck.pptx", "sheet.xlsx"])
        server.requests.clear()
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value) == (
            f"{URL} keeps deck.pptx in Git LFS, and ish cannot read it: "
            f"{URL} cannot send the object: 404 Object does not exist"
        )
        assert made.read("sheet.xlsx") == SHEET
        assert server.requests == ["fetch"]

    def test_a_failed_object_is_asked_for_again_on_the_next_read(self, kept) -> None:
        slides = hashlib.sha256(SLIDES).hexdigest()
        lfs = LfsServer({slides: SLIDES}, errors={slides: {"code": 500}})
        made, _server = self.source(kept, lfs)
        with pytest.raises(FileSourceError, match="cannot send the object: 500"):
            made.read("deck.pptx")
        lfs.errors.clear()
        assert made.read("deck.pptx") == SLIDES
        assert len(lfs.batches) == 2

    def test_a_new_run_asks_again_for_a_queued_object_that_failed(self, kept) -> None:
        slides = hashlib.sha256(SLIDES).hexdigest()
        lfs = LfsServer({slides: SLIDES}, errors={slides: {"code": 500}})
        made, _server = self.source(kept, lfs)
        made.prepare(["b.md", "deck.pptx"])
        assert made.read("b.md") == b"# B\n"
        lfs.errors.clear()
        made.prepare(["deck.pptx"])
        assert made.read("deck.pptx") == SLIDES
        assert len(lfs.batches) == 2

    def test_a_blob_that_only_starts_like_a_pointer_stays(self, repository) -> None:
        text = "version https://git-lfs.github.com/spec/v1\nnot a pointer\n"
        repository.write("notes.md", text)
        repository.commit("notes")
        lfs = LfsServer({})
        made, _server = self.source(repository, lfs)
        assert made.read("notes.md") == text.encode()
        assert lfs.requests == []

    def test_the_cache_holds_the_object_by_its_own_size(
        self, kept, monkeypatch
    ) -> None:
        # The pointer holds about 130 bytes and the object 1,028. A cache
        # of the object and 2 bytes keeps the object alone.
        monkeypatch.setattr(source_module, "CACHE_BYTES", len(SLIDES) + 2)
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        made, server = self.source(kept, lfs)
        server.requests.clear()
        made.read("deck.pptx")
        made.read("b.md")
        assert made.read("deck.pptx") == SLIDES
        assert server.requests == ["fetch", "fetch", "fetch"]

    def test_the_failed_files_of_a_fetch_give_one_counted_warning(
        self, kept, caplog
    ) -> None:
        """A scan reports each unreadable file at INFO, so the warning names LFS.

        One counted line stands for every file of one reason.
        """
        notes = b"PK\x03\x04 notes"
        kept.write("notes.docx", lfs_pointer(notes))
        kept.commit("notes")

        def no_lfs(url: str, body: bytes | None, headers, limit) -> bytes:
            raise FileSourceError(f"{url} answered 404 Not Found")

        made = GitSource(URL, request=LocalServer(kept), send=no_lfs)
        made.listing()
        names = ["deck.pptx", "notes.docx", "sheet.xlsx"]
        made.prepare(names)
        with caplog.at_level(logging.WARNING, logger=source_module.__name__):
            for name in names:
                with pytest.raises(FileSourceError) as caught:
                    made.read(name)
                assert str(caught.value) == (
                    f"{URL} keeps {name} in Git LFS, and ish cannot read it: "
                    f"{URL}/info/lfs/objects/batch answered 404 Not Found"
                )
        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warned] == [
            f"3 file(s) of {URL} are in Git LFS and ish cannot read them: "
            f"{URL}/info/lfs/objects/batch answered 404 Not Found"
        ]


@pytest.fixture()
def kept(repository) -> Repository:
    repository.write("deck.pptx", lfs_pointer(SLIDES))
    repository.write("sheet.xlsx", lfs_pointer(SHEET))
    repository.commit("lfs")
    return repository


class TestLfsEndpointAddsDotGit:
    """Verify the batch API is asked under the URL with ``.git`` at its end.

    git-lfs finds the API so. GitHub and GitLab answer 422 to the
    address with no ``.git``.
    """

    @pytest.mark.parametrize(
        "url",
        [
            "https://git.example.com/hw/specs.git",
            "https://git.example.com/hw/specs",
            "https://git.example.com/hw/specs/",
        ],
    )
    def test_the_one_batch_request_goes_to_the_dot_git_address(self, kept, url) -> None:
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        made = GitSource(url, request=LocalServer(kept), send=lfs)
        made.listing()
        assert made.read("deck.pptx") == SLIDES
        posted = [sent for sent, body, _headers in lfs.requests if body is not None]
        assert posted == ["https://git.example.com/hw/specs.git/info/lfs/objects/batch"]


class TestLfsObjectTooLarge:
    """Verify an object larger than the cache is refused before any request."""

    def test_no_request_goes_out(self, kept, monkeypatch) -> None:
        monkeypatch.setattr(source_module, "CACHE_BYTES", len(SLIDES) - 1)
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        made = GitSource(URL, request=LocalServer(kept), send=lfs)
        made.listing()
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value) == (
            f"{URL} keeps deck.pptx in Git LFS, and ish cannot read it: the "
            f"object holds {len(SLIDES)} bytes, more than the {len(SLIDES) - 1} "
            f"bytes that a source keeps"
        )
        assert lfs.requests == []


class TestCacheStaysWithinBudget:
    """Keep the cache within ``CACHE_BYTES``, plus the files that one fetch adds.

    A pointer never enters the cache, so only the blobs and the objects
    that a fetch adds are kept from the drop.
    """

    def test_each_read_leaves_the_cache_within_its_size(
        self, repository, monkeypatch
    ) -> None:
        monkeypatch.setattr(source_module, "CACHE_BYTES", 1500)
        objects: dict[str, bytes] = {}
        contents: dict[str, bytes] = {}
        for n in range(6):
            content = bytes([n]) * 1000
            objects[hashlib.sha256(content).hexdigest()] = content
            contents[f"deck{n}.pptx"] = content
            repository.write(f"deck{n}.pptx", lfs_pointer(content))
            contents[f"note{n}.md"] = f"# Note {n}\n".encode()
            repository.write(f"note{n}.md", f"# Note {n}\n")
        repository.commit("many")
        made = GitSource(URL, request=LocalServer(repository), send=LfsServer(objects))
        made.listing()
        names = sorted(contents)
        made.prepare(names)
        for name in names:
            assert made.read(name) == contents[name]
            assert made._held <= 1500 + len(contents[name])


class TestLfsBatchByteBudget:
    """Verify one batch gets no more than the cache size of objects."""

    def test_the_rest_comes_with_the_read_that_asks_for_it(
        self, kept, monkeypatch
    ) -> None:
        # Each object fits the cache alone, and the two together do not.
        monkeypatch.setattr(source_module, "CACHE_BYTES", len(SLIDES) + 10)
        lfs = LfsServer(
            {
                hashlib.sha256(SLIDES).hexdigest(): SLIDES,
                hashlib.sha256(SHEET).hexdigest(): SHEET,
            }
        )
        server = LocalServer(kept)
        made = GitSource(URL, request=server, send=lfs)
        made.listing()
        made.prepare(["deck.pptx", "sheet.xlsx"])
        server.requests.clear()
        assert made.read("deck.pptx") == SLIDES
        assert made.read("sheet.xlsx") == SHEET
        assert [batch["objects"] for batch in lfs.batches] == [
            [{"oid": hashlib.sha256(SLIDES).hexdigest(), "size": len(SLIDES)}],
            [{"oid": hashlib.sha256(SHEET).hexdigest(), "size": len(SHEET)}],
        ]
        assert server.requests == ["fetch", "fetch"]


BATCH_URL = f"{URL}/info/lfs/objects/batch"
HREF = "https://media.example.com/lfs/object?token=t"


def batch_answer(href: object = HREF, oid: object = None) -> bytes:
    """Return a batch answer that gives *href* for the object of SLIDES."""
    download = {"href": href, "header": {"Authorization": "RemoteAuth t"}}
    entry = {
        "oid": hashlib.sha256(SLIDES).hexdigest() if oid is None else oid,
        "size": len(SLIDES),
        "actions": {"download": download},
    }
    return json.dumps({"objects": [entry]}).encode()


class Opener:
    """Answer each request of HttpGit at its opener, and record each request.

    *answers* gives the answers to each address in turn. An answer past the
    limit of its request fails, as at the real opener.
    """

    def __init__(self, answers: dict[str, list[bytes | Exception]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, str, dict[str, str], int]] = []

    def __call__(self, request, timeout: float, limit: int) -> bytes:
        headers = dict(request.header_items())
        self.requests.append((request.get_method(), request.full_url, headers, limit))
        answer = self.answers[request.full_url].pop(0)
        if isinstance(answer, Exception):
            raise answer
        if len(answer) > limit:
            raise _http.TooLarge(limit)
        return answer


def through_http(monkeypatch, repository: Repository, opener: Opener) -> GitSource:
    """Return a source whose LFS requests go through HttpGit to *opener*."""
    monkeypatch.setattr(
        source_module,
        "HttpGit",
        lambda url: HttpGit(url, credentials=lambda _url: ("u", "p"), opener=opener),
    )
    made = GitSource(URL, request=LocalServer(repository))
    made.listing()
    return made


class TestLfsThroughTheTransport:
    """Verify a source with no send asks for LFS objects through HttpGit."""

    def test_the_requests_reach_the_opener(self, kept, monkeypatch) -> None:
        opener = Opener(
            {
                BATCH_URL: [refusal(401), batch_answer()],
                HREF: [SLIDES],
            }
        )
        made = through_http(monkeypatch, kept, opener)
        assert made.read("deck.pptx") == SLIDES
        lfs_type = "application/vnd.git-lfs+json"
        assert opener.requests == [
            (
                "POST",
                BATCH_URL,
                {"Accept": lfs_type, "Content-type": lfs_type, "User-agent": AGENT},
                limits.BATCH_BYTES,
            ),
            (
                "POST",
                BATCH_URL,
                {
                    "Accept": lfs_type,
                    "Content-type": lfs_type,
                    "User-agent": AGENT,
                    "Authorization": basic("u", "p"),
                },
                limits.BATCH_BYTES,
            ),
            (
                "GET",
                HREF,
                {"Authorization": "RemoteAuth t", "User-agent": AGENT},
                len(SLIDES),
            ),
        ]


class TestLfsBodyLongerThanPointer:
    """Verify a download of more bytes than the pointer gives fails."""

    def test_a_longer_body_fails(self, kept, monkeypatch) -> None:
        opener = Opener({BATCH_URL: [batch_answer()], HREF: [SLIDES + b"x" * 100_000]})
        made = through_http(monkeypatch, kept, opener)
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value).endswith(
            f"{URL} sent an object longer than its pointer"
        )
        assert opener.requests[-1][3] == len(SLIDES)


class TestLfsBadAnswerFailsOneFile:
    """Verify a bad answer of an LFS server fails one file, not the refresh.

    A scan goes on past an OSError alone. So each of these answers gives
    a ``FileSourceError``, which is an OSError.
    """

    @pytest.mark.parametrize(
        ("answers", "reason"),
        [
            (
                {
                    BATCH_URL: [batch_answer()],
                    HREF: [http.client.IncompleteRead(b"PK", 1000)],
                },
                "https://media.example.com sent a broken answer: IncompleteRead",
            ),
            (
                {BATCH_URL: [batch_answer(oid=["a"])]},
                f"{URL} sent no batch answer for the object",
            ),
            (
                {BATCH_URL: [b"[" * 100_000]},
                f"{URL} sent a batch answer that is not JSON",
            ),
            (
                {BATCH_URL: [batch_answer(href="https://[x/o")]},
                f"{URL} sent an address that is not valid",
            ),
        ],
        ids=["broken-body", "oid-not-text", "deep-json", "bad-href"],
    )
    def test_the_read_fails_and_the_next_file_reads(
        self, kept, monkeypatch, answers, reason
    ) -> None:
        made = through_http(monkeypatch, kept, Opener(answers))
        made.prepare(["deck.pptx", "b.md"])
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value) == (
            f"{URL} keeps deck.pptx in Git LFS, and ish cannot read it: {reason}"
        )
        assert made.read("b.md") == b"# B\n"


# How long a test waits for a thread. A read that never ends fails the
# test at this limit and does not hang the suite.
WAIT_SECONDS = 10


class Gate:
    """Hold the first call that reaches the gate until the test opens it.

    Set *moved* for each later call, so a test learns that a second
    thread went to the server.
    """

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.opened = threading.Event()
        self.moved = threading.Event()
        self.calls: list[str] = []

    def hold(self, name: str) -> None:
        self.calls.append(name)
        if len(self.calls) > 1:
            self.moved.set()
            return
        self.entered.set()
        assert self.opened.wait(WAIT_SECONDS)


class Reading:
    """Read one file on a daemon thread, and keep the content or the error."""

    def __init__(self, made: GitSource, name: str) -> None:
        self.content: bytes | None = None
        self.error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run, args=(made, name), daemon=True
        )
        self._thread.start()

    def _run(self, made: GitSource, name: str) -> None:
        try:
            self.content = made.read(name)
        except BaseException as exc:
            self.error = exc

    def result(self) -> bytes | None:
        """Return the content, or raise the error of the read."""
        self._thread.join(WAIT_SECONDS)
        assert not self._thread.is_alive(), "the read did not end"
        if self.error is not None:
            raise self.error
        return self.content


def held_lfs(gate: Gate, lfs: LfsServer):
    """Return a send that holds the first batch request of Git LFS at *gate*."""

    def send(url: str, body: bytes | None, headers, limit: int) -> bytes:
        if url.endswith("/info/lfs/objects/batch"):
            gate.hold(url)
        return lfs(url, body, headers, limit)

    return send


def fetches_blobs(body: bytes | None) -> bool:
    """Return True for the body of a fetch of blobs, and False for all else."""
    return body is not None and b"want " in body and b"deepen" not in body


def parked_waits(monkeypatch, moved: threading.Event, readers: int = 1) -> None:
    """Set *moved* when *readers* reads wait for the fetch of another read."""
    parked: list[int] = []
    counting = threading.Lock()

    class Parked(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            with counting:
                parked.append(1)
                if len(parked) >= readers:
                    moved.set()
            return super().wait(timeout)

    monkeypatch.setattr(source_module, "Event", Parked)


class TestTwoThreadsReadOneSource:
    """Verify that any number of threads can read one git source.

    A server reads one source from several threads: the warm-up of the
    answers, and each question that reads past the reader of the answers.
    With Git LFS, one fetch can take minutes.
    """

    def test_a_fetch_of_another_file_drops_no_file_that_a_read_waits_for(
        self, kept, monkeypatch
    ) -> None:
        big = b"x" * 2000
        kept.write("big.md", big.decode())
        kept.commit("big")
        monkeypatch.setattr(source_module, "CACHE_BYTES", len(big))
        gate = Gate()
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        made = GitSource(URL, request=LocalServer(kept), send=held_lfs(gate, lfs))
        made.listing()
        made.prepare(["b.md", "deck.pptx"])

        first = Reading(made, "b.md")
        assert gate.entered.wait(WAIT_SECONDS)
        assert Reading(made, "big.md").result() == big
        gate.opened.set()
        assert first.result() == b"# B\n"

    def test_two_reads_of_one_file_fetch_it_once(self, kept, monkeypatch) -> None:
        gate = Gate()
        parked_waits(monkeypatch, gate.moved)
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        server = LocalServer(kept)
        made = GitSource(URL, request=server, send=held_lfs(gate, lfs))
        made.listing()
        server.requests.clear()

        first = Reading(made, "deck.pptx")
        assert gate.entered.wait(WAIT_SECONDS)
        second = Reading(made, "deck.pptx")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        assert first.result() == SLIDES
        assert second.result() == SLIDES
        assert server.requests == ["fetch"]
        assert len(lfs.batches) == 1

    def test_a_kept_file_reads_while_a_fetch_waits_on_the_server(self, kept) -> None:
        gate = Gate()
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        server = LocalServer(kept)
        made = GitSource(URL, request=server, send=held_lfs(gate, lfs))
        made.listing()
        assert made.read("b.md") == b"# B\n"
        server.requests.clear()

        slow = Reading(made, "deck.pptx")
        assert gate.entered.wait(WAIT_SECONDS)
        assert Reading(made, "b.md").result() == b"# B\n"
        gate.opened.set()
        assert slow.result() == SLIDES
        assert server.requests == ["fetch"]

    def test_a_read_that_waits_gets_the_reason_of_the_failed_object(
        self, kept, monkeypatch
    ) -> None:
        slides = hashlib.sha256(SLIDES).hexdigest()
        gate = Gate()
        parked_waits(monkeypatch, gate.moved)
        lfs = LfsServer({}, errors={slides: {"code": 404, "message": "Gone"}})
        made = GitSource(URL, request=LocalServer(kept), send=held_lfs(gate, lfs))
        made.listing()

        first = Reading(made, "deck.pptx")
        assert gate.entered.wait(WAIT_SECONDS)
        second = Reading(made, "deck.pptx")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        reason = f"{URL} cannot send the object: 404 Gone"
        for reading in (first, second):
            with pytest.raises(FileSourceError, match=reason):
                reading.result()
        assert len(lfs.batches) == 1
        assert made._lost == {}

    def test_a_read_that_waits_for_an_object_left_out_fetches_it_itself(
        self, kept, monkeypatch
    ) -> None:
        # Each object fits the cache alone, and the two together do not.
        monkeypatch.setattr(source_module, "CACHE_BYTES", len(SLIDES) + 10)
        slides = hashlib.sha256(SLIDES).hexdigest()
        sheet = hashlib.sha256(SHEET).hexdigest()
        gate = Gate()
        parked_waits(monkeypatch, gate.moved)
        lfs = LfsServer({slides: SLIDES, sheet: SHEET})
        server = LocalServer(kept)

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                gate.hold(path)
            return server(path, body, limit)

        made = GitSource(URL, request=request, send=lfs)
        made.listing()
        made.prepare(["deck.pptx", "sheet.xlsx"])
        server.requests.clear()

        first = Reading(made, "deck.pptx")
        assert gate.entered.wait(WAIT_SECONDS)
        second = Reading(made, "sheet.xlsx")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        assert first.result() == SLIDES
        assert second.result() == SHEET
        asked = sorted(o["oid"] for batch in lfs.batches for o in batch["objects"])
        assert len(lfs.batches) == 2
        assert asked == sorted([slides, sheet])
        assert server.requests == ["fetch", "fetch"]
        assert made._pending == {}

    def test_a_read_that_waits_asks_again_after_the_fetch_stops(
        self, repository, monkeypatch
    ) -> None:
        class Stop(BaseException):
            """Stop a thread as an exception that is not an error does."""

        gate = Gate()
        parked_waits(monkeypatch, gate.moved)
        server = LocalServer(repository)
        stopped: list[str] = []

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                gate.hold(path)
                if not stopped:
                    stopped.append(path)
                    raise Stop
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        made.listing()
        server.requests.clear()

        first = Reading(made, "b.md")
        assert gate.entered.wait(WAIT_SECONDS)
        second = Reading(made, "b.md")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        with pytest.raises(Stop):
            first.result()
        assert second.result() == b"# B\n"
        assert server.requests == ["fetch"]
        assert made._pending == {}

    def test_two_reads_before_a_listing_settle_one_commit(
        self, repository, monkeypatch
    ) -> None:
        gate = Gate()

        class Noting:
            """A lock that sets *moved* when a thread must wait for it."""

            def __init__(self) -> None:
                self._lock = threading.Lock()

            def __enter__(self) -> "Noting":
                if not self._lock.acquire(blocking=False):
                    gate.moved.set()
                    self._lock.acquire()
                return self

            def __exit__(self, *_exc: object) -> None:
                self._lock.release()

        monkeypatch.setattr(source_module, "Lock", Noting)
        server = LocalServer(repository)

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if body is None:
                gate.hold(path)
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        first = Reading(made, "b.md")
        assert gate.entered.wait(WAIT_SECONDS)
        second = Reading(made, "docs/a.adoc")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        assert first.result() == b"# B\n"
        assert second.result() == b"= A\n"
        assert server.requests.count("info/refs?service=git-upload-pack") == 1
        assert server.requests.count("ls-refs") == 1
        # One fetch of the trees, and one fetch for the blob of each read.
        assert server.requests.count("fetch") == 3


class TestWaitersShareAFailure:
    """Verify that each read that waits for a failed fetch fails with it at once.

    A server that hangs fails a request after ``REQUEST_SECONDS``. A read
    that asked the server again after such a fetch would wait that long
    again, and each read that waits would follow the one before it.
    """

    def test_each_read_gets_the_error_of_the_one_request(
        self, repository, monkeypatch
    ) -> None:
        three_wait = threading.Event()
        parked_waits(monkeypatch, three_wait, readers=3)
        server = LocalServer(repository)
        entered = threading.Event()
        asked: list[str] = []

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                asked.append(path)
                entered.set()
                assert three_wait.wait(WAIT_SECONDS)
                raise FileSourceError(f"Cannot reach {URL}: timed out")
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        made.listing()

        first = Reading(made, "b.md")
        assert entered.wait(WAIT_SECONDS)
        waiters = [Reading(made, "b.md") for _ in range(3)]
        for reading in [first, *waiters]:
            with pytest.raises(FileSourceError) as caught:
                reading.result()
            assert str(caught.value) == f"Cannot reach {URL}: timed out"
        assert asked == ["git-upload-pack"]
        assert made._pending == {}


class Silent:
    """Answer from a repository, and time out at each fetch of blobs.

    Hold each such fetch until *hold* of them wait, so they time out
    together.
    """

    def __init__(self, repository: Repository, hold: int = 1) -> None:
        self.server = LocalServer(repository)
        self.together = threading.Barrier(hold)
        self.fetches = 0
        self.silent = True

    def __call__(self, path: str, body: bytes | None, limit: int) -> bytes:
        if self.silent and fetches_blobs(body):
            self.fetches += 1
            number = self.fetches
            self.together.wait(WAIT_SECONDS)
            raise SourceTimeout(f"Cannot reach {URL}: timed out, {number}")
        return self.server(path, body, limit)


class TestASilentServer:
    """A server listed its tree and then sent nothing more.

    Each file waited for ``REQUEST_SECONDS``, one after another, and held
    every later tree.
    """

    NAMES = ("b.md", "docs/a.adoc", "tools/run.sh")

    def test_one_read_waits_and_the_others_fail_at_once(
        self, repository, caplog
    ) -> None:
        server = Silent(repository)
        made = GitSource(URL, request=server)
        made.listing()
        for name in self.NAMES:
            with pytest.raises(SourceTimeout, match="timed out"):
                made.read(name)
        assert server.fetches == 1
        assert len(caplog.records) == 1

    def test_the_next_run_asks_again(self, repository) -> None:
        server = Silent(repository)
        made = GitSource(URL, request=server)
        made.listing()
        with pytest.raises(SourceTimeout):
            made.read("b.md")
        server.silent = False
        with pytest.raises(SourceTimeout):
            made.read("b.md")
        made.prepare(["b.md"])
        assert made.read("b.md") == b"# B\n"

    def test_five_minutes_later_a_read_asks_again(self, repository) -> None:
        """A server of ish reads files for an answer, and starts no run."""
        clock = [0.0]
        server = Silent(repository)
        made = GitSource(URL, request=server, clock=lambda: clock[0])
        listed = made.listing()
        with pytest.raises(SourceTimeout):
            made.read("b.md", listed["b.md"])
        server.silent = False
        clock[0] = SILENT_SECONDS - 1
        with pytest.raises(SourceTimeout):
            made.read("b.md", listed["b.md"])
        clock[0] = SILENT_SECONDS
        assert made.read("b.md", listed["b.md"]) == b"# B\n"

    def test_each_waiting_read_ends_with_one_warning(
        self, repository, monkeypatch, caplog
    ) -> None:
        """Two fetches time out together, and a read waits for each."""
        monkeypatch.setattr(source_module, "BATCH", 1)
        two_wait = threading.Event()
        parked_waits(monkeypatch, two_wait, readers=2)
        server = Silent(repository, hold=3)
        made = GitSource(URL, request=server)
        made.listing()
        readings = [Reading(made, name) for name in self.NAMES[:2] * 2]
        assert two_wait.wait(WAIT_SECONDS)
        server.together.wait(WAIT_SECONDS)
        said = set()
        for reading in readings:
            with pytest.raises(SourceTimeout) as caught:
                reading.result()
            said.add(str(caught.value))
        assert server.fetches == 2
        assert len(said) == 1
        assert len(caplog.records) == 1
        assert made._pending == {}

    def test_a_listing_that_times_out_logs_no_warning(self, caplog) -> None:
        """The refresh names the source that it cannot list, once."""
        asked: list[str] = []

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            asked.append(path)
            raise SourceTimeout("timed out")

        made = GitSource(URL, request=request)
        for _ in range(2):
            with pytest.raises(SourceTimeout):
                made.listing()
        assert len(asked) == 1
        assert caplog.records == []


class SilentLfs(LfsServer):
    """Time out at each request of Git LFS while *silent*."""

    silent = True

    def __call__(self, url: str, body: bytes | None, headers, limit: int) -> bytes:
        if self.silent:
            self.requests.append((url, body, dict(headers)))
            raise SourceTimeout("Cannot reach https://media.example.com: timed out")
        return super().__call__(url, body, headers, limit)


class TestASilentServerOfGitLfs:
    """Verify the objects of Git LFS have a silence of their own.

    They can come from another server than the files of git, so the files
    of git still read.
    """

    @pytest.fixture()
    def lfs(self) -> SilentLfs:
        contents = (SLIDES, SHEET)
        return SilentLfs({hashlib.sha256(data).hexdigest(): data for data in contents})

    def test_one_request_waits_and_the_files_of_git_read(
        self, kept, lfs, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(source_module, "BATCH", 1)
        made = GitSource(URL, request=LocalServer(kept), send=lfs)
        made.listing()
        for name in ("deck.pptx", "sheet.xlsx", "deck.pptx"):
            with pytest.raises(SourceTimeout, match=f"keeps {name} in Git LFS"):
                made.read(name)
        assert len(lfs.requests) == 1
        assert made.read("b.md") == b"# B\n"
        (warning,) = [record.getMessage() for record in caplog.records]
        assert "no more of the other files that" in warning

    def test_a_download_that_times_out_ends_the_others(self, kept, lfs, caplog) -> None:
        def send(url: str, body: bytes | None, headers, limit: int) -> bytes:
            lfs.silent = body is None
            return lfs(url, body, headers, limit)

        made = GitSource(URL, request=LocalServer(kept), send=send)
        made.listing()
        made.prepare(["deck.pptx", "sheet.xlsx"])
        for name in ("deck.pptx", "sheet.xlsx"):
            with pytest.raises(SourceTimeout):
                made.read(name)
        assert [body is None for _url, body, _headers in lfs.requests] == [False, True]
        assert len(caplog.records) == 1

    def test_the_next_run_asks_again(self, kept, lfs) -> None:
        made = GitSource(URL, request=LocalServer(kept), send=lfs)
        made.listing()
        made.prepare(["deck.pptx"])
        with pytest.raises(SourceTimeout):
            made.read("deck.pptx")
        lfs.silent = False
        made.prepare(["deck.pptx"])
        assert made.read("deck.pptx") == SLIDES

    def test_five_minutes_later_a_lost_file_reads(self, kept, lfs) -> None:
        clock = [0.0]
        made = GitSource(
            URL, request=LocalServer(kept), send=lfs, clock=lambda: clock[0]
        )
        listed = made.listing()
        made.prepare(["deck.pptx", "sheet.xlsx"], listed)
        with pytest.raises(SourceTimeout):
            made.read("deck.pptx", listed["deck.pptx"])
        lfs.silent = False
        clock[0] = SILENT_SECONDS
        assert made.read("sheet.xlsx", listed["sheet.xlsx"]) == SHEET


def wanted_ids(body: bytes | None) -> list[str]:
    """Return the blob ids that the body of a fetch asks for."""
    lines = (body or b"").split(b"want ")[1:]
    return [line[:40].decode() for line in lines]


class Recording:
    """Answer from a repository, and keep the ids that each fetch of blobs wants."""

    def __init__(self, repository: Repository) -> None:
        self.server = LocalServer(repository)
        self.fetches: list[list[str]] = []

    def __call__(self, path: str, body: bytes | None, limit: int) -> bytes:
        if fetches_blobs(body):
            self.fetches.append(wanted_ids(body))
        return self.server(path, body, limit)


class TestAPrefetch:
    """Verify a prefetch gets the files a question names in one request.

    The first question after a server started sent one fetch for each
    file and each include it read, 44 fetches in 45 s, and each fetch
    took 63 blobs of the warm-up order that the question did not need.
    """

    def test_the_named_files_come_in_one_request_and_read_with_none(
        self, repository
    ) -> None:
        server = Recording(repository)
        made = GitSource(URL, request=server)
        made.listing()
        made.prefetch(["b.md", "docs/a.adoc", "gone.md"])
        assert len(server.fetches) == 1
        assert made.read("b.md") == b"# B\n"
        assert made.read("docs/a.adoc") == b"= A\n"
        assert len(server.fetches) == 1
        with pytest.raises(FileNotFoundError):
            made.read("gone.md")

    def test_a_prefetch_takes_no_blob_of_the_queue(self, repository) -> None:
        server = Recording(repository)
        made = GitSource(URL, request=server)
        listed = made.listing()
        made.prepare(["b.md", "docs/a.adoc", "tools/run.sh"])
        made.prefetch(["docs/a.adoc"])
        assert server.fetches == [[listed["docs/a.adoc"].version]]

    def test_a_held_file_is_not_fetched_again(self, repository) -> None:
        server = Recording(repository)
        made = GitSource(URL, request=server)
        made.listing()
        made.read("b.md")
        made.prefetch(["b.md"])
        made.prefetch(["b.md", "tools/run.sh"])
        assert [len(ids) for ids in server.fetches] == [1, 1]

    def test_a_stamp_names_the_blob_with_no_listing(self, repository) -> None:
        stamp = opened(repository).listing()["b.md"]
        repository.write("b.md", "# B, again\n")
        repository.commit("two")
        server = LocalServer(repository)
        made = GitSource(URL, request=server)
        made.prefetch(["b.md"], {"b.md": stamp})
        assert server.requests == ["fetch"]
        assert made.read("b.md", stamp) == b"# B\n"
        assert server.requests == ["fetch"]

    def test_the_request_stops_at_the_batch_size(self, repository, monkeypatch) -> None:
        monkeypatch.setattr(source_module, "BATCH", 2)
        server = Recording(repository)
        made = GitSource(URL, request=server)
        made.listing()
        made.prefetch(["b.md", "docs/a.adoc", "tools/run.sh"])
        assert [len(ids) for ids in server.fetches] == [2, 1]

    def test_an_object_of_git_lfs_comes_with_the_prefetch(self, kept) -> None:
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})
        server = Recording(kept)
        made = GitSource(URL, request=server, send=lfs)
        made.listing()
        made.prefetch(["deck.pptx"])
        assert made.read("deck.pptx") == SLIDES
        assert len(server.fetches) == 1
        assert len(lfs.batches) == 1

    def test_a_failed_object_of_git_lfs_is_not_asked_for_again(self, kept) -> None:
        slides = hashlib.sha256(SLIDES).hexdigest()
        lfs = LfsServer({}, errors={slides: {"code": 404, "message": "Gone"}})
        server = Recording(kept)
        made = GitSource(URL, request=server, send=lfs)
        made.listing()
        made.prefetch(["deck.pptx"])
        made.prefetch(["deck.pptx"])
        assert len(server.fetches) == 1
        with pytest.raises(FileSourceError, match="404 Gone"):
            made.read("deck.pptx")


class TestAFailedPrefetch:
    """Verify a prefetch that fails raises nothing, and each read fails as before."""

    def test_a_source_that_cannot_list_raises_nothing(self, repository) -> None:
        server = LocalServer(repository, partial=False)
        made = GitSource(URL, request=server)
        made.prefetch(["b.md"])
        assert server.requests == ["info/refs?service=git-upload-pack"]
        assert made._pending == {}

    def test_a_read_after_a_failed_fetch_asks_again(self, repository) -> None:
        server = LocalServer(repository)
        failed: list[str] = []

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body) and not failed:
                failed.append(path)
                raise FileSourceError(f"Cannot reach {URL}: timed out")
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        made.listing()
        made.prefetch(["b.md", "docs/a.adoc"])
        assert failed == ["git-upload-pack"]
        assert made._pending == {}
        assert made.read("b.md") == b"# B\n"

    def test_a_read_that_waits_fails_with_the_prefetch(
        self, repository, monkeypatch
    ) -> None:
        reader_waits = threading.Event()
        parked_waits(monkeypatch, reader_waits)
        server = LocalServer(repository)
        entered = threading.Event()
        asked: list[str] = []

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                asked.append(path)
                entered.set()
                assert reader_waits.wait(WAIT_SECONDS)
                raise FileSourceError(f"Cannot reach {URL}: timed out")
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        made.listing()
        prefetching = threading.Thread(
            target=made.prefetch, args=(["b.md"],), daemon=True
        )
        prefetching.start()
        assert entered.wait(WAIT_SECONDS)
        waiting = Reading(made, "b.md")
        with pytest.raises(FileSourceError) as caught:
            waiting.result()
        assert str(caught.value) == f"Cannot reach {URL}: timed out"
        prefetching.join(WAIT_SECONDS)
        assert asked == ["git-upload-pack"]
        assert made._pending == {}


class TestAReadWaitsForThePrefetch:
    """Verify a read of a file that a prefetch fetches waits for that fetch."""

    def test_the_read_and_the_prefetch_share_one_request(
        self, repository, monkeypatch
    ) -> None:
        gate = Gate()
        parked_waits(monkeypatch, gate.moved)
        server = Recording(repository)

        def request(path: str, body: bytes | None, limit: int) -> bytes:
            if fetches_blobs(body):
                gate.hold(path)
            return server(path, body, limit)

        made = GitSource(URL, request=request)
        made.listing()
        prefetching = threading.Thread(
            target=made.prefetch, args=(["b.md", "docs/a.adoc"],), daemon=True
        )
        prefetching.start()
        assert gate.entered.wait(WAIT_SECONDS)
        waiting = Reading(made, "docs/a.adoc")
        assert gate.moved.wait(WAIT_SECONDS)
        gate.opened.set()
        assert waiting.result() == b"= A\n"
        prefetching.join(WAIT_SECONDS)
        assert len(server.fetches) == 1
        assert made.read("b.md") == b"# B\n"
        assert len(server.fetches) == 1


class TestAServerWithNoLfsIsRemembered:
    """A batch request that a server answers with 404, 422, or 501 stops all later ones.

    A server with no Git LFS made one failing batch request for each fetch,
    and one warning for each fetch, on each refresh.
    """

    @staticmethod
    def refused(status: int, sent: list[tuple[str, bytes | None]]):
        def send(url: str, body: bytes | None, headers, limit) -> bytes:
            sent.append((url, body))
            raise Answered(f"{url} answered {status} No", status)

        return send

    @pytest.mark.parametrize("status", [404, 422, 501])
    def test_the_source_asks_once_and_warns_once_for_each_run(
        self, kept, caplog, status: int
    ) -> None:
        sent: list[tuple[str, bytes | None]] = []
        made = GitSource(
            URL, request=LocalServer(kept), send=self.refused(status, sent)
        )
        made.listing()
        reason = f"{BATCH_URL} answered {status} No"
        with caplog.at_level(logging.WARNING, logger=source_module.__name__):
            for name in ("deck.pptx", "sheet.xlsx"):
                with pytest.raises(FileSourceError) as caught:
                    made.read(name)
                assert str(caught.value) == (
                    f"{URL} keeps {name} in Git LFS, and ish cannot read it: {reason}"
                )
            assert [url for url, _body in sent] == [BATCH_URL]
            made.prepare(["deck.pptx", "sheet.xlsx"])
            with pytest.raises(FileSourceError):
                made.read("deck.pptx")
        assert [url for url, _body in sent] == [BATCH_URL]
        warned = [r.getMessage() for r in caplog.records if r.levelno == 30]
        line = f"file(s) of {URL} are in Git LFS and ish cannot read them: {reason}"
        assert [text.split(" ", 1)[1] for text in warned] == [line, line]

    def test_another_status_of_the_batch_request_is_asked_again(self, kept) -> None:
        sent: list[tuple[str, bytes | None]] = []
        made = GitSource(URL, request=LocalServer(kept), send=self.refused(500, sent))
        made.listing()
        for name in ("deck.pptx", "sheet.xlsx"):
            with pytest.raises(FileSourceError):
                made.read(name)
        assert len(sent) == 2

    def test_a_404_for_one_object_does_not_end_the_batch_requests(self, kept) -> None:
        sent: list[tuple[str, bytes | None]] = []
        lfs = LfsServer({hashlib.sha256(SLIDES).hexdigest(): SLIDES})

        def send(url: str, body: bytes | None, headers, limit) -> bytes:
            if body is None:
                sent.append((url, body))
                raise Answered(f"{url} answered 404 No", 404)
            return lfs(url, body, headers, limit)

        made = GitSource(URL, request=LocalServer(kept), send=send)
        made.listing()
        for _read in range(2):
            with pytest.raises(FileSourceError):
                made.read("deck.pptx")
        assert len(lfs.batches) == 2
        assert len(sent) == 2
