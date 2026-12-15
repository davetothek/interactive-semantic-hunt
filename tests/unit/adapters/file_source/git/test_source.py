"""Test the git file source against git upload-pack on this machine."""

import hashlib
import http.client
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.git import source as source_module
from ish.adapters.file_source.git._protocol import pkt
from ish.adapters.file_source.git._transport import AGENT, HttpGit
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.application.ports.vector_store import FileStamp
from tests.unit.adapters.file_source.git.local_server import LocalServer, Repository
from tests.unit.adapters.file_source.git.test_pack import pack_of_objects
from tests.unit.adapters.file_source.git.test_transport import basic, refusal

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
        self.limits: list[int | None] = []

    def __call__(
        self, url: str, body: bytes | None, headers, limit: int | None
    ) -> bytes:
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
        return data if limit is None else data[:limit]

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

    *answers* gives the answers to each address in turn. The answer to a
    request with a limit holds no more bytes than the limit.
    """

    def __init__(self, answers: dict[str, list[bytes | Exception]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, str, dict[str, str], int | None]] = []

    def __call__(self, request, timeout: float, limit: int | None) -> bytes:
        headers = dict(request.header_items())
        self.requests.append((request.get_method(), request.full_url, headers, limit))
        answer = self.answers[request.full_url].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if limit is None else answer[:limit]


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
                None,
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
                None,
            ),
            (
                "GET",
                HREF,
                {"Authorization": "RemoteAuth t", "User-agent": AGENT},
                len(SLIDES) + 1,
            ),
        ]


class TestLfsBodyLongerThanPointer:
    """Verify a download reads one byte past the size, and fails when it gets it."""

    def test_a_longer_body_fails(self, kept, monkeypatch) -> None:
        opener = Opener({BATCH_URL: [batch_answer()], HREF: [SLIDES + b"x" * 100_000]})
        made = through_http(monkeypatch, kept, opener)
        with pytest.raises(FileSourceError) as caught:
            made.read("deck.pptx")
        assert str(caught.value).endswith(
            f"{URL} sent an object longer than its pointer"
        )
        assert opener.requests[-1][3] == len(SLIDES) + 1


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
