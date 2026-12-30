"""Test how a file source leaves a server alone after a timeout."""

import logging
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.file_source import FILE_SOURCES
from ish.adapters.file_source._silence import SILENT_SECONDS, Silence, SourceTimeout
from ish.adapters.file_source.confluence import ConfluenceSource
from ish.adapters.file_source.git import GitSource
from ish.adapters.file_source.svn import SvnSource
from ish.application.ports.file_source import FileSourceError
from ish.settings import Settings
from tests.config_files import of_the_user
from tests.unit.adapters.file_source.confluence.fake_wiki import TREE, FakeWiki, keeps
from tests.unit.adapters.file_source.git.local_server import LocalServer, Repository

WAIT_SECONDS = 10
FILES = "the other files of https://svn.example.invalid/hw"


class Clock:
    """Tell the time that a test sets."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def ask(silence: Silence, answer: Exception | None = None) -> bool:
    """Send one request that fails with *answer*. Return True when it was sent."""
    sent = False
    try:
        with silence.guard():
            sent = True
            if answer is not None:
                raise answer
    except FileSourceError:
        pass
    return sent


class TestSilence:
    """Verify that one timeout fails each later request at once, for a while."""

    @pytest.fixture()
    def clock(self) -> Clock:
        return Clock()

    @pytest.fixture()
    def silence(self, clock) -> Silence:
        return Silence(FILES, clock)

    def test_a_request_after_a_timeout_is_not_sent(self, silence) -> None:
        with pytest.raises(SourceTimeout, match="no answer in 600 s"), silence.guard():
            raise SourceTimeout("no answer in 600 s")
        with pytest.raises(SourceTimeout, match="no answer in 600 s"), silence.guard():
            pytest.fail("the request was sent")

    def test_a_caller_can_begin_one_with_a_reason_of_its_own(
        self, silence, clock, caplog
    ) -> None:
        """A server can answer each request, and give nothing."""
        silence.begin("it refused the token")
        silence.begin("another reason")
        with pytest.raises(SourceTimeout, match="it refused the token"):
            with silence.guard():
                pytest.fail("the request was sent")
        silence.warn()
        silence.warn()
        (record,) = caplog.records
        assert record.getMessage().startswith("it refused the token. ish reads no more")
        clock.now += SILENT_SECONDS
        assert ask(silence)
        silence.begin("another reason")
        assert silence.caused("another reason")
        silence.end()
        assert ask(silence)

    def test_another_failure_starts_no_silence(self, silence) -> None:
        assert ask(silence, FileSourceError("404"))
        assert ask(silence)

    def test_the_time_ends_a_silence(self, silence, clock) -> None:
        ask(silence, SourceTimeout("slow"))
        clock.now += SILENT_SECONDS - 1
        assert not ask(silence)
        clock.now += 1
        assert ask(silence)

    def test_a_new_run_ends_a_silence(self, silence) -> None:
        ask(silence, SourceTimeout("slow"))
        silence.end()
        assert ask(silence)

    def test_a_silence_after_another_starts_its_own_time(self, silence, clock) -> None:
        ask(silence, SourceTimeout("slow"))
        clock.now += SILENT_SECONDS
        ask(silence, SourceTimeout("slow again"))
        clock.now += SILENT_SECONDS - 1
        assert not ask(silence)

    def test_a_timeout_during_a_silence_keeps_its_time_and_its_text(
        self, silence, clock
    ) -> None:
        """Two requests waited, and the second timed out a minute later."""
        with pytest.raises(SourceTimeout) as caught, silence.guard():
            ask(silence, SourceTimeout("the first"))
            clock.now += 60
            raise SourceTimeout("the second")
        assert str(caught.value) == "the first"
        clock.now += SILENT_SECONDS - 60
        assert ask(silence)

    def test_one_silence_gives_one_warning(self, silence, clock, caplog) -> None:
        for reason in ("no answer.", "no answer."):
            caplog.clear()
            for _ in range(3):
                ask(silence, SourceTimeout(reason))
                silence.warn()
            assert [record.getMessage() for record in caplog.records] == [
                f"no answer. ish reads no more of {FILES} for 5 minutes, or until "
                f"the next refresh."
            ]
            clock.now += SILENT_SECONDS

    def test_a_reason_is_past_when_its_silence_ended(self, silence, clock) -> None:
        ask(silence, SourceTimeout("slow"))
        assert silence.caused("slow")
        assert not silence.is_past("slow")
        clock.now += SILENT_SECONDS
        assert silence.is_past("slow")
        assert not silence.is_past("another")

    def test_no_request_waits_for_another(self, silence) -> None:
        """The guard holds no lock during a request, which can take minutes."""
        entered, opened = threading.Event(), threading.Event()

        def slow() -> None:
            with silence.guard():
                entered.set()
                assert opened.wait(WAIT_SECONDS)

        waiting = threading.Thread(target=slow, daemon=True)
        waiting.start()
        assert entered.wait(WAIT_SECONDS)
        assert ask(silence)
        opened.set()
        waiting.join(WAIT_SECONDS)
        assert not waiting.is_alive()


class Embedder:
    """Embed each text as the same vector."""

    model_name = "stub"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [[1.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0]


class SilentGit:
    """Serve a repository, and stop at each fetch of files when *silent*."""

    kind, url = "git", "https://git.example.invalid/hw/specs.git"

    def __init__(self, folder: Path) -> None:
        self.repository = Repository(folder / "repo")
        self.server = LocalServer(self.repository)
        self.silent = False
        self.waits = 0

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            self.repository.write(name, text)
        self.repository.commit()

    def source(self, url: str, revision: str) -> GitSource:
        return GitSource(url, revision, request=self)

    def __call__(self, path: str, body: bytes | None, limit: int) -> bytes:
        if self.silent and body and b"want " in body and b"deepen" not in body:
            self.waits += 1
            raise SourceTimeout("timed out")
        return self.server(path, body, limit)


class SilentSvn:
    """Answer as svn does, and stop at each read of a file when *silent*."""

    kind, url = "svn", "https://svn.example.invalid/hw/trunk"

    def __init__(self, folder: Path) -> None:
        self.files: dict[str, str] = {}
        self.revision = 0
        self.silent = False
        self.waits = 0

    def write(self, files: dict[str, str]) -> None:
        self.files = files
        self.revision += 1

    def source(self, url: str, revision: str) -> SvnSource:
        return SvnSource(url, revision, run=self)

    def __call__(
        self, argv: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        if argv[2] == "cat":
            if self.silent:
                self.waits += 1
                raise subprocess.TimeoutExpired(argv, timeout)
            name = argv[-1].removeprefix(f"{self.url}/").partition("@")[0]
            return subprocess.CompletedProcess(argv, 0, self.files[name].encode(), b"")
        entries = "".join(
            f'<entry kind="file"><name>{name}</name><size>{len(text)}</size>'
            f'<commit revision="{self.revision}"/></entry>'
            for name, text in self.files.items()
        )
        answers = {
            "info": f'<info><entry revision="{self.revision}"/></info>',
            "propget": "<properties/>",
            "list": f"<lists><list>{entries}</list></lists>",
        }
        return subprocess.CompletedProcess(argv, 0, answers[argv[2]].encode(), b"")


class SilentWiki:
    """Serve the pages of a wiki, and stop at each read of a text when *silent*."""

    kind, url = "confluence", TREE

    def __init__(self, folder: Path) -> None:
        self.wiki = FakeWiki()
        # Each change comes long after the one before it, so a refresh asks for it.
        self.now = 0.0
        self.silent = False
        self.waits = 0

    def write(self, files: dict[str, str]) -> None:
        self.now += 3600
        # The first file is the page at the top of the tree.
        for number, text in enumerate(files.values(), start=12345):
            title, _, body = text.removeprefix("# ").partition("\n\n")
            if str(number) in self.wiki.pages:
                self.wiki.edit(number, f"<p>{body}</p>")
            else:
                above = 12345 if number > 12345 else 0
                self.wiki.add(number, title, f"<p>{body}</p>", above)

    def source(self, url: str, revision: str) -> ConfluenceSource:
        return ConfluenceSource(
            url, revision, credentials=keeps, opener=self, now=lambda: self.now
        )

    def __call__(self, request, timeout: float, limit: int, **named) -> bytes:
        if self.silent and "body.storage" in request.full_url:
            self.waits += 1
            raise TimeoutError("timed out")
        return self.wiki(request, timeout, limit, **named)


@pytest.mark.parametrize("make", [SilentGit, SilentSvn, SilentWiki])
class TestARefreshOfASilentServer:
    """A server listed its tree and then sent nothing more.

    Each changed file waited for the whole timeout, one after another, so
    40 files held each later tree for 6.7 hours.
    """

    @pytest.fixture()
    def refresh(self, tmp_path, monkeypatch) -> Callable[..., int]:
        """Return a call that refreshes the tree of a server, and counts its chunks."""
        monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: Embedder())
        project = tmp_path / "project"
        project.mkdir()
        (project / "one.py").write_text("def one():\n    pass\n")

        def run(server: SilentGit | SilentSvn | SilentWiki) -> int:
            monkeypatch.setitem(FILE_SOURCES, server.kind, server.source)
            settings = replace(
                Settings(),
                git=False,
                cache_dir=str(tmp_path / "cache"),
                sources=(f"specs={server.kind}+{server.url}",),
            )
            of_the_user(settings)
            kept = {"git": False, "cache_dir": settings.cache_dir}
            bootstrap.refresh_indexes(settings, project, overrides=kept, create=True)
            (root,) = bootstrap.source_roots(settings)
            files = bootstrap.build_files(settings)
            stored = bootstrap.build_search(
                replace(settings, federate=False, refresh=False), root, files=files
            )
            try:
                return len(stored.all_chunks())
            finally:
                stored.close()

        return run

    def test_one_file_waits_and_the_index_keeps_its_chunks(
        self, make, refresh, tmp_path, caplog
    ) -> None:
        server = make(tmp_path)
        names = [f"f{n}.md" for n in range(5)]
        server.write({name: f"# {name}\n\nOne.\n" for name in names})
        assert refresh(server) == 5
        assert server.waits == 0

        server.write({name: f"# {name}\n\nTwo, and more.\n" for name in names})
        server.silent = True
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="ish"):
            assert refresh(server) == 5
        assert server.waits == 1
        (warning,) = [record.getMessage() for record in caplog.records]
        assert f"no more of the other files of {server.url}" in warning
