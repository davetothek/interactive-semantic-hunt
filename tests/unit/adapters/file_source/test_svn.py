"""Test the Subversion file source, against a fake command and a real repository."""

import contextlib
import fcntl
import io
import shutil
import signal
import subprocess
import sys
import time
import traceback
import tracemalloc
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from ish.adapters.file_source import svn as module
from ish.adapters.file_source._silence import SILENT_SECONDS, SourceTimeout
from ish.adapters.file_source.svn import SvnSource
from ish.application.ports.file_source import FileSource, FileSourceError
from ish.domain.stamp import FileStamp
from tests.unit.adapters.file_source.mutations import mutations

URL = "https://svn.example.invalid/hw/trunk"

INFO = (
    b'<info><entry path="trunk" revision="42" kind="dir">'
    b"<url>https://svn.example.invalid/hw/trunk</url></entry></info>"
)
LIST = b"""<lists><list path="x">
<entry kind="file"><name>b @x.md</name><size>5</size><commit revision="40"/></entry>
<entry kind="dir"><name>docs</name><commit revision="7"/></entry>
<entry kind="file"><name>docs/a.adoc</name><size>11</size><commit revision="7"/></entry>
<entry kind="file"><name>docs/a link.adoc</name><size>9</size>
<commit revision="7"/></entry>
</list></lists>"""
LINKS = b"""<properties>
<target path="https://svn.example.invalid/hw/trunk/docs/a%20link.adoc">
<property name="svn:special">*</property></target>
<target path="https://elsewhere.invalid/x"/>
</properties>"""


class FakeSvn:
    """Answer each svn command from a table, and record every command line."""

    def __init__(self, answers: dict[str, tuple[int, bytes, bytes]]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(argv))
        code, out, err = self.answers[argv[2]]
        return subprocess.CompletedProcess(argv, code, out, err)


def source(**answers: tuple[int, bytes, bytes]) -> tuple[SvnSource, FakeSvn]:
    fake = FakeSvn(
        {
            "info": (0, INFO, b""),
            "list": (0, LIST, b""),
            "propget": (0, LINKS, b""),
            **answers,
        }
    )
    return SvnSource(URL + "/", run=fake), fake


class TestListing:
    """Verify a listing settles the revision and stamps each file."""

    def test_satisfies_the_port(self) -> None:
        made, _fake = source()
        assert isinstance(made, FileSource)
        assert made.url == URL

    def test_each_file_but_a_link_has_its_last_revision_and_its_size(self) -> None:
        made, fake = source()
        assert made.listing() == {
            "b @x.md": FileStamp(40, 5),
            "docs/a.adoc": FileStamp(7, 11),
        }
        assert fake.calls == [
            ["svn", "--non-interactive", "info", "--xml", f"{URL}@HEAD"],
            [
                "svn",
                "--non-interactive",
                "propget",
                "-R",
                "--xml",
                "svn:special",
                f"{URL}@42",
            ],
            ["svn", "--non-interactive", "list", "-R", "--xml", f"{URL}@42"],
        ]

    def test_a_pinned_revision_is_asked_for(self) -> None:
        _made, fake = source()
        SvnSource(URL, "41", run=fake).listing()
        assert fake.calls[0][-1] == f"{URL}@41"

    def test_a_command_that_fails_fails_the_listing(self) -> None:
        made, _fake = source(info=(1, b"", b"svn: E170013: Unable to connect"))
        with pytest.raises(FileSourceError, match="E170013"):
            made.listing()

    @pytest.mark.parametrize(
        "info", [b"<info/>", b'<info><entry kind="dir"/></info>', b"<info"]
    )
    def test_an_answer_with_no_revision_fails(self, info: bytes) -> None:
        made, _fake = source(info=(0, info, b""))
        with pytest.raises(FileSourceError):
            made.listing()

    def test_a_file_with_no_commit_fails_the_listing(self) -> None:
        listed = (
            b'<lists><list><entry kind="file"><name>a</name></entry></list></lists>'
        )
        made, _fake = source(list=(0, listed, b""))
        with pytest.raises(FileSourceError, match="no name or commit"):
            made.listing()


def listed(*entries: bytes) -> bytes:
    """Return the answer of ``svn list`` with *entries*."""
    return b"<lists><list>" + b"".join(entries) + b"</list></lists>"


def listed_file(name: str, revision: str = "7", size: str = "5") -> bytes:
    """Return the entry of one file in the answer of ``svn list``."""
    return (
        f'<entry kind="file"><name>{name}</name><size>{size}</size>'
        f'<commit revision="{revision}"/></entry>'
    ).encode()


class TestADamagedAnswerFailsTheListing:
    """A damaged answer of svn stopped every tree, or gave a short listing.

    A refresh goes on past the error of a server alone. A file that a
    listing leaves out is pruned, so a listing is whole or it fails.
    """

    @pytest.mark.parametrize("info", [b"HEAD", b"", b"-1", b"4_2", b"9" * 19])
    def test_a_revision_that_is_no_number_fails(self, info: bytes) -> None:
        answer = b'<info><entry revision="' + info + b'"/></info>'
        made, _fake = source(info=(0, answer, b""))
        with pytest.raises(FileSourceError, match="svn named no revision of"):
            made.listing()

    @pytest.mark.parametrize(
        ("revision", "size"),
        [("x", "5"), ("", "5"), ("-7", "5"), ("7", "5.0"), ("7", "9" * 19)],
    )
    def test_a_file_with_a_damaged_number_fails(self, revision, size) -> None:
        answer = listed(listed_file("a.md", revision, size))
        made, _fake = source(list=(0, answer, b""))
        with pytest.raises(FileSourceError) as caught:
            made.listing()
        assert str(caught.value) == f"svn listed a damaged entry of {URL}: a.md"

    @pytest.mark.parametrize("name", ["/etc/x", "../x", "a/../../x", "a//b", "a/."])
    def test_a_name_that_leaves_the_tree_fails(self, name) -> None:
        made, _fake = source(list=(0, listed(listed_file(name)), b""))
        with pytest.raises(FileSourceError, match="svn listed a damaged entry of"):
            made.listing()

    def test_a_file_named_twice_fails(self) -> None:
        answer = listed(listed_file("a.md", "7"), listed_file("a.md", "8"))
        made, _fake = source(list=(0, answer, b""))
        with pytest.raises(FileSourceError, match="svn listed a damaged entry of"):
            made.listing()

    @pytest.mark.parametrize("entry", [b'<entry kind="link"/>', b"<entry/>"])
    def test_an_entry_of_another_kind_fails(self, entry) -> None:
        made, _fake = source(list=(0, listed(entry), b""))
        with pytest.raises(FileSourceError, match="that is no file or folder"):
            made.listing()

    def test_an_answer_with_no_list_is_not_an_empty_tree(self) -> None:
        made, _fake = source(list=(0, b"<lists/>", b""))
        with pytest.raises(FileSourceError, match=f"svn listed no tree at {URL}"):
            made.listing()

    def test_an_empty_tree_lists_no_file(self) -> None:
        made, _fake = source(list=(0, listed(), b""))
        assert made.listing() == {}

    @pytest.mark.parametrize("encoding", [b"no-such", b"utf-7", b"big5", b"idna"])
    def test_an_encoding_that_the_parser_lacks_fails(self, encoding) -> None:
        head = b'<?xml version="1.0" encoding="' + encoding + b'"?>'
        made, _fake = source(list=(0, head + listed(), b""))
        with pytest.raises(FileSourceError, match="wrote XML that does not parse"):
            made.listing()

    @pytest.mark.parametrize("command", ["info", "propget", "list"])
    def test_no_mutated_answer_raises_another_error(self, command) -> None:
        whole = {"info": INFO, "propget": LINKS, "list": LIST}[command]
        for answer in mutations(whole, 400):
            made, _fake = source(**{command: (0, answer, b"")})
            with contextlib.suppress(FileSourceError):
                made.listing()


class TestAFailureIsSafeToShow:
    """A message quoted what svn wrote, and the URL with its user part.

    svn quotes the address of a request in an error, and the server
    chooses some of its words.
    """

    SIGNED_URL = URL.replace("https://", "https://user:secret@")
    ERROR = b"svn: E170013: no \x1b[2J at 'https://user:secret@a.invalid/x'\n"
    SAID = "svn: E170013: no \N{REPLACEMENT CHARACTER}[2J at 'https://a.invalid/x'"

    def test_the_url_of_the_source_holds_no_user(self) -> None:
        assert SvnSource(self.SIGNED_URL).url == URL

    def test_a_failed_listing(self) -> None:
        _made, fake = source(info=(1, b"", self.ERROR))
        with pytest.raises(FileSourceError) as caught:
            SvnSource(self.SIGNED_URL, run=fake).listing()
        assert str(caught.value) == f"svn info of {URL} failed: {self.SAID}"
        # The command still gets the address that the user wrote.
        assert fake.calls[0][-1] == f"{self.SIGNED_URL}@HEAD"

    def test_a_failed_read(self) -> None:
        _made, fake = source(cat=(1, b"", self.ERROR))
        with pytest.raises(FileSourceError) as caught:
            SvnSource(self.SIGNED_URL, run=fake).read("a.md")
        assert str(caught.value) == f"svn cannot read {URL}/a.md@HEAD: {self.SAID}"

    def test_a_file_that_is_gone(self) -> None:
        _made, fake = source(cat=(1, b"", b"svn: warning: W160013: not found"))
        with pytest.raises(FileNotFoundError) as caught:
            SvnSource(self.SIGNED_URL, run=fake).read("a.md")
        assert str(caught.value) == f"{URL}/a.md@HEAD is not in the repository"

    def test_a_traceback_of_a_slow_command_holds_no_password(self) -> None:
        """The cause held the command line, and a log can write the cause."""

        def slow(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        with pytest.raises(FileSourceError) as caught:
            SvnSource(self.SIGNED_URL, run=slow).listing()
        lines = traceback.format_exception(caught.value, limit=0)
        assert "took more than" in "".join(lines)
        assert "secret" not in "".join(lines)

    def test_a_traceback_of_a_damaged_answer_holds_no_raw_words(self) -> None:
        damaged = b"<?xml version='1.0' encoding='secret'?><info/>"
        with pytest.raises(FileSourceError) as caught:
            SvnSource(URL, run=source(info=(0, damaged, b""))[1]).listing()
        assert caught.value.__suppress_context__
        assert caught.value.__cause__ is None


class TestRead:
    """Verify a read uses the revision of the listing."""

    def test_a_read_after_a_listing_uses_its_revision(self) -> None:
        made, fake = source(cat=(0, b"# B\n", b""))
        made.listing()
        assert made.read("b @x.md") == b"# B\n"
        assert fake.calls[-1][-1] == f"{URL}/b%20%40x.md@42"
        made.prepare(["b @x.md"])
        assert len(fake.calls) == 4

    def test_a_prefetch_runs_no_command(self) -> None:
        made, fake = source()
        made.prefetch(["a.md", "b.md"], {"a.md": FileStamp(mtime_ns=17, size=1)})
        assert fake.calls == []

    def test_a_read_before_a_listing_uses_the_configured_revision(self) -> None:
        made, fake = source(cat=(0, b"x", b""))
        made.read("a.md")
        assert fake.calls[-1][-1] == f"{URL}/a.md@HEAD"

    def test_a_stamp_reads_the_revision_that_last_changed_the_file(self) -> None:
        made, fake = source(cat=(0, b"x", b""))
        made.read("a.md", FileStamp(mtime_ns=17, size=1))
        assert fake.calls[-1][2:] == ["cat", "-r", "17", f"{URL}/a.md@HEAD"]

    def test_a_path_the_revision_lacks_is_not_found(self) -> None:
        missing = b"svn: warning: W160013: '/trunk/a.md' path not found\n"
        made, _fake = source(cat=(1, b"", missing))
        with pytest.raises(FileNotFoundError):
            made.read("a.md")

    def test_any_other_failure_is_the_source_failing(self) -> None:
        made, _fake = source(cat=(1, b"", b"svn: E215004: No more credentials"))
        with pytest.raises(FileSourceError, match="E215004"):
            made.read("a.md")


class TestTheCommand:
    """Verify a command that cannot run is the source failing, not a gone file."""

    def test_a_missing_command_is_the_source_failing(self) -> None:
        made = SvnSource(URL, command="/nonexistent/svn")
        with pytest.raises(FileSourceError, match="Cannot run") as caught:
            made.read("a.md")
        assert not isinstance(caught.value, FileNotFoundError)

    def test_a_missing_command_on_windows_is_the_source_failing(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        """The starter of programs raises the error there, and not the system."""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("PATH", "")
        monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
        with pytest.raises(
            FileSourceError, match="Cannot run svn: .*svn.exe"
        ) as caught:
            SvnSource(URL).read("a.md")
        assert not isinstance(caught.value, FileNotFoundError)

    def test_a_command_that_runs_too_long_fails(self) -> None:
        def slow(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        with pytest.raises(FileSourceError, match="took more than"):
            SvnSource(URL, run=slow).listing()


# What svn 1.14 writes on Linux when a server does not answer in time.
UNREACHED = (
    b"svn: E170013: Unable to connect to a repository at URL "
    b"'svn://svn.example.invalid/hw/trunk/b.md'\n"
)


class TestASilentServer:
    """A server listed its tree and then sent nothing more.

    Each ``svn cat`` waited for its whole timeout, one after another.
    """

    def slow(self, clock: list[float]) -> tuple[SvnSource, list[str]]:
        """Return a source whose reads time out, and the command of each call."""
        answer = source()[1]
        calls: list[str] = []

        def run(argv: Sequence[str], timeout: float):
            calls.append(argv[2])
            if argv[2] == "cat":
                raise subprocess.TimeoutExpired(argv, timeout)
            return answer(argv, timeout)

        return SvnSource(URL, run=run, clock=lambda: clock[0]), calls

    def test_one_read_waits_and_the_others_fail_at_once(self, caplog) -> None:
        made, calls = self.slow([0.0])
        for name in ("a.md", "b.md", "c.md"):
            with pytest.raises(SourceTimeout, match="took more than 300 s"):
                made.read(name)
        assert calls == ["cat"]
        assert len(caplog.records) == 1

    def test_five_minutes_later_a_read_asks_again(self) -> None:
        clock = [0.0]
        made, calls = self.slow(clock)
        for now in (0.0, SILENT_SECONDS - 1, SILENT_SECONDS):
            clock[0] = now
            with pytest.raises(SourceTimeout):
                made.read("a.md")
        assert calls == ["cat", "cat"]

    def test_the_next_run_asks_again(self) -> None:
        made, calls = self.slow([0.0])
        for _ in range(2):
            made.prepare(["a.md"])
            with pytest.raises(SourceTimeout):
                made.read("a.md")
        assert calls == ["cat", "cat"]

    @pytest.mark.parametrize(
        "error",
        [
            UNREACHED + b"svn: E000110: Can't connect to host: Connection timed out\n",
            UNREACHED + b"svn: E175012: Connection timed out\n",
            b"ssh: connect to host svn.example.invalid port 22: Connection timed out\n"
            b"svn: E170013: Unable to connect to a repository\n",
        ],
    )
    def test_a_connect_that_times_out_counts(self, error) -> None:
        made, fake = source(cat=(1, b"", error))
        for name in ("a.md", "b.md"):
            with pytest.raises(SourceTimeout, match="Unable to connect"):
                made.read(name)
        assert len(fake.calls) == 1

    @pytest.mark.parametrize(
        "error",
        [
            UNREACHED + b"svn: E000111: Can't connect to host: Connection refused\n",
            b"svn: warning: W160013: 'svn: E175012: a.md' path not found\n",
        ],
    )
    def test_another_failure_does_not(self, error) -> None:
        made, fake = source(cat=(1, b"", error))
        for name in ("a.md", "b.md"):
            with pytest.raises(OSError) as caught:
                made.read(name)
            assert not isinstance(caught.value, SourceTimeout)
        assert len(fake.calls) == 2

    def test_a_listing_that_times_out_logs_no_warning(self, caplog) -> None:
        """The refresh names the source that it cannot list, once."""

        def slow(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        with pytest.raises(SourceTimeout):
            SvnSource(URL, run=slow).listing()
        assert caplog.records == []


def program(code: str, *args: object) -> list[str]:
    """Return the command line of a program that runs *code*."""
    return [sys.executable, "-c", code, *map(str, args)]


class TestWhatACommandWrites:
    """One file of 1.2 GB took 2.4 GB of memory, and nothing limited a listing."""

    @pytest.fixture(autouse=True)
    def limit(self, monkeypatch) -> None:
        monkeypatch.setattr(module, "OUTPUT_BYTES", 2**20)

    @pytest.fixture()
    def command(self, tmp_path: Path) -> str:
        """Return a program in the place of svn, whose large file has no end."""
        fake = tmp_path / "svn"
        fake.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "sys.stdout.write('small')\n"
            "while 'large' in sys.argv[-1] or sys.argv[2] == 'info':\n"
            "    sys.stdout.write('x' * 65536)\n"
        )
        fake.chmod(0o755)
        return str(fake)

    def test_a_file_past_the_limit_fails_alone(self, command) -> None:
        made = SvnSource(URL, command=command)
        for _ in range(2):
            with pytest.raises(FileSourceError) as caught:
                made.read("large.bin")
            assert not isinstance(caught.value, SourceTimeout)
            assert str(caught.value) == (
                f"svn cat of {URL} wrote more than 1 MB, the most that ish reads "
                f"of one command"
            )
            assert made.read("a.md") == b"small"

    def test_a_listing_past_the_limit_fails(self, command) -> None:
        with pytest.raises(FileSourceError, match="svn info of .* wrote more than 1"):
            SvnSource(URL, command=command).listing()

    def test_a_file_that_the_listing_gives_as_too_large_is_not_asked_for(self) -> None:
        """Each refresh reads such a file again, and got 512 MB of it each time."""
        answer = listed(
            listed_file("a.md", size=str(2**20)),
            listed_file("b c.bin", size=str(2**20 + 1)),
        )
        made, fake = source(list=(0, answer, b""), cat=(0, b"x", b""))
        stamps = made.listing()
        assert made.read("a.md") == made.read("a.md", stamps["a.md"]) == b"x"
        ran = len(fake.calls)
        for stamp in (None, stamps["b c.bin"]):
            with pytest.raises(FileSourceError) as caught:
                made.read("b c.bin", stamp)
            assert str(caught.value) == (
                f"{URL}/b%20c.bin is larger than 1 MB, the most that ish reads of "
                f"one file"
            )
        assert len(fake.calls) == ran

    def test_a_command_at_the_limit_reads_whole(self) -> None:
        code = "import sys; sys.stdout.write('x' * int(sys.argv[1]))"
        assert module._run(program(code, 2**20), 60).stdout == b"x" * 2**20
        with pytest.raises(module._PastLimit):
            module._run(program(code, 2**20 + 1), 60)

    def test_only_the_start_of_the_errors_is_kept(self) -> None:
        """A full pipe of errors never stops a command that writes to the other."""
        code = (
            "import sys\n"
            "sys.stderr.write('start')\n"
            "for _ in range(8):\n"
            "    sys.stderr.write('e' * 131072)\n"
            "    sys.stdout.write('x' * 131072)\n"
            "sys.exit(3)\n"
        )
        done = module._run(program(code), 60)
        assert done.returncode == 3
        assert done.stdout == b"x" * 2**20
        assert done.stderr == b"start" + b"e" * (module.ERROR_BYTES - 5)

    def test_an_answer_that_fits_no_memory_is_no_short_file(self, monkeypatch) -> None:
        """The thread that reads ended early, and the command had written all."""

        class Full(io.BytesIO):
            def write(self, part) -> int:
                raise MemoryError

        monkeypatch.setattr(module.io, "BytesIO", Full)
        with pytest.raises(MemoryError):
            module._run(program("print('x')"), 60)

    def test_a_listing_takes_little_more_than_its_text(self, monkeypatch) -> None:
        """The elements of a listing took seven times the memory of its text."""
        monkeypatch.setattr(module, "OUTPUT_BYTES", 2**29)
        count = 20_000
        answer = listed(*(listed_file(f"docs/{n:05}.md") for n in range(count)))
        made, _fake = source(list=(0, answer, b""))
        tracemalloc.start()
        try:
            assert len(made.listing()) == count
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < count * 400


# Start a process that holds the pipes and the lock, as svn starts an ssh.
STARTS_ANOTHER = """
import fcntl, subprocess, sys, time
from pathlib import Path
held = open(sys.argv[1], "w")
fcntl.flock(held, fcntl.LOCK_EX)
wait = [sys.executable, "-c", "import time; time.sleep(60)"]
if sys.argv[3] != "alone":
    subprocess.Popen(wait, pass_fds=[held.fileno()])
Path(sys.argv[2]).touch()
while sys.argv[3] == "writes":
    sys.stdout.write("x" * 65536)
if sys.argv[3] != "ends":
    time.sleep(60)
"""


def until(is_done: Callable[[], bool]) -> bool:
    """Return True once *is_done* gives True, and False after 20 seconds."""
    end = time.monotonic() + 20
    while not is_done():
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True


class TestNoProcessStaysBehind:
    """A stopped svn left the ssh that it had started.

    Each process of the command holds one lock, so a free lock proves that
    all of them ended.
    """

    @pytest.fixture()
    def ready(self, tmp_path: Path) -> Path:
        return tmp_path / "ready"

    @pytest.fixture()
    def argv(self, tmp_path: Path, ready: Path) -> Callable[[str], list[str]]:
        """Return the command line of ``STARTS_ANOTHER`` for one way to go on."""
        return lambda way: program(STARTS_ANOTHER, tmp_path / "lock", ready, way)

    @pytest.fixture()
    def is_free(self, tmp_path: Path) -> Callable[[], bool]:
        """Return a call that tells whether no process holds the lock."""

        def ask() -> bool:
            with (tmp_path / "lock").open("w") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
            return True

        return ask

    @pytest.fixture()
    def when_ready(self, ready: Path, monkeypatch) -> Callable[..., None]:
        """Return a call that ends the wait for a command once all of it runs."""

        def end_with(error: type[BaseException] | None = None) -> None:
            def join(reader, timeout: float) -> None:
                assert until(ready.exists)
                if error is not None:
                    raise error

            monkeypatch.setattr(module._Reader, "join", join)

        return end_with

    @pytest.mark.parametrize("way", ["waits", "ends"])
    def test_after_the_timeout(self, way, argv, when_ready, is_free) -> None:
        when_ready()
        with pytest.raises(subprocess.TimeoutExpired):
            module._run(argv(way), 300)
        assert until(is_free)

    def test_after_the_limit(self, argv, ready, is_free, monkeypatch) -> None:
        monkeypatch.setattr(module, "OUTPUT_BYTES", 2**20)
        with pytest.raises(module._PastLimit):
            module._run(argv("writes"), 60)
        assert ready.exists()
        assert until(is_free)

    def test_after_an_interrupt(self, argv, when_ready, is_free) -> None:
        when_ready(KeyboardInterrupt)
        with pytest.raises(KeyboardInterrupt):
            module._run(argv("waits"), 300)
        assert until(is_free)

    def test_on_a_platform_with_no_session(
        self, argv, when_ready, is_free, monkeypatch
    ) -> None:
        monkeypatch.setattr(module, "_POSIX", False)
        when_ready()
        started = []

        class Recorded(subprocess.Popen):
            def __init__(self, *args, **options) -> None:
                super().__init__(*args, **options)
                started.append(self)

        monkeypatch.setattr(module.subprocess, "Popen", Recorded)
        with pytest.raises(subprocess.TimeoutExpired):
            module._run(argv("alone"), 300)
        assert [child.returncode for child in started] == [-signal.SIGKILL]
        assert until(is_free)

    def test_a_process_that_ended_needs_no_kill(self) -> None:
        with subprocess.Popen(program(""), start_new_session=True) as child:
            child.wait()
            module._stop(child)
        assert child.returncode == 0

    def test_at_the_exit_of_ish(self, argv, ready, is_free) -> None:
        """A thread that waits for a command does not hold the exit."""
        code = (
            "import sys, threading, time\n"
            "from pathlib import Path\n"
            "from ish.adapters.file_source import svn\n"
            "run = threading.Thread(\n"
            "    target=svn._run, args=(sys.argv[2:], 300), daemon=True\n"
            ")\n"
            "run.start()\n"
            "while not Path(sys.argv[1]).exists():\n"
            "    time.sleep(0.005)\n"
        )
        done = subprocess.run(
            program(code, ready, *argv("waits")), capture_output=True, timeout=60
        )
        assert done.returncode == 0, done.stderr
        assert until(is_free)

    def test_no_command_starts_after_the_exit(
        self, argv, ready, is_free, monkeypatch
    ) -> None:
        """A thread went on to the next file, with a new command."""
        monkeypatch.setattr(module, "_running", set())
        monkeypatch.setattr(module, "_exiting", Event())
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(module._run, argv("waits"), 300)
            assert until(ready.exists)
            module._stop_all()
            assert running.result(20).returncode == -signal.SIGKILL
        made = SvnSource(URL, command=sys.executable)
        with pytest.raises(FileSourceError, match="Cannot run .*: ish exits"):
            made.read("a.md")
        assert until(is_free)
        assert module._running == set()


@pytest.mark.skipif(shutil.which("svnadmin") is None, reason="svn is not installed")
class TestARealRepository:
    """Verify the commands against a repository that svnadmin makes."""

    def test_list_change_and_read(self, tmp_path: Path) -> None:
        def svn(*args: str) -> None:
            subprocess.run(args, check=True, capture_output=True, cwd=tmp_path)

        svn("svnadmin", "create", "repo")
        url = (tmp_path / "repo").as_uri()
        svn("svn", "checkout", "-q", url, "wc")
        trunk = tmp_path / "wc" / "trunk"
        (trunk / "docs").mkdir(parents=True)
        (trunk / "docs" / "a.adoc").write_text("= A\n")
        (trunk / "b @x.md").write_text("# B\n")
        (trunk / "docs" / "link.adoc").symlink_to("a.adoc")
        svn("svn", "add", "-q", "wc/trunk")
        svn("svn", "commit", "-q", "-m", "one", "wc")

        head = SvnSource(url + "/trunk")
        first = head.listing()
        assert set(first) == {"docs/a.adoc", "b @x.md"}
        assert head.read("b @x.md") == b"# B\n"

        (trunk / "b @x.md").write_text("# B, again\n")
        svn("svn", "commit", "-q", "-m", "two", "wc")
        second = head.listing()
        assert second["docs/a.adoc"] == first["docs/a.adoc"]
        assert second["b @x.md"] != first["b @x.md"]
        assert head.read("b @x.md") == b"# B, again\n"

        pinned = SvnSource(url + "/trunk", "1")
        pinned.listing()
        assert pinned.read("b @x.md") == b"# B\n"

        # A reader that never listed reads the version a stamp names,
        # in a tree that a copy made after that version as well.
        assert SvnSource(url + "/trunk").read("b @x.md", first["b @x.md"]) == b"# B\n"
        svn("svn", "copy", "-q", "-m", "branch", f"{url}/trunk", f"{url}/branch")
        branch = SvnSource(url + "/branch")
        assert branch.read("b @x.md", first["b @x.md"]) == b"# B\n"
        with pytest.raises(FileNotFoundError):
            pinned.read("gone.md")
