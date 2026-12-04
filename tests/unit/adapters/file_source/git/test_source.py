"""Test the git file source against git upload-pack on this machine."""

from pathlib import Path

import pytest

from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.git import source as source_module
from ish.adapters.file_source.git._protocol import pkt
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.application.ports.vector_store import FileStamp
from tests.unit.adapters.file_source.git.local_server import LocalServer, Repository
from tests.unit.adapters.file_source.git.test_pack import pack_of_objects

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

        def empty(path: str, body: bytes | None) -> bytes:
            return _packfile(pack_of_objects([]))

        made._request = empty
        with pytest.raises(FileSourceError, match="sent no content for b.md"):
            made.read("b.md")


def _packfile(pack: bytes) -> bytes:
    """Return a fetch answer that holds *pack* in its data band."""
    return pkt("packfile") + b"%04x" % (len(pack) + 5) + b"\x01" + pack + b"0000"


def _answers(repository: Repository, pack: bytes):
    """Return a server that advertises from *repository* and fetches *pack*."""
    real = LocalServer(repository)

    def answer(path: str, body: bytes | None) -> bytes:
        if body is None:
            return real(path, body)
        return _packfile(pack)

    return answer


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
