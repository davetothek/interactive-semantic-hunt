"""Test ``poe scan-all``: each place a word hides, and each exit code."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import scan_all
import secret_scan

WORD = "acmecorp"
FAKE_TOKEN = "gh" + "p_" + "a1B2" * 9


def _git(where: Path, *args: str, env: dict[str, str] | None = None) -> str:
    found = subprocess.run(
        ["git", *args],
        cwd=where,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )
    assert found.returncode == 0, found.stderr
    return found.stdout


def _commit(where: Path, files: dict[str, str | bytes], message: str, **env: str):
    for name, content in files.items():
        target = where / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)
    _git(where, "add", "-A")
    _git(where, "commit", "-q", "--no-verify", "-m", message, env=env)


@pytest.fixture(autouse=True)
def words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    listed = tmp_path / "private-words"
    listed.write_text(f"# made-up\n{WORD}\n")
    monkeypatch.setenv("ISH_PRIVATE_WORDS", str(listed))
    return listed


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    where = tmp_path / "repo"
    where.mkdir()
    _git(where, "init", "-q", "-b", "main")
    _git(where, "config", "user.email", "test@example.com")
    _git(where, "config", "user.name", "Test")
    _commit(where, {"a.py": "def a():\n    return 1\n"}, "Start")
    monkeypatch.chdir(where)
    return where


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = scan_all.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


class TestObjects:
    def test_a_clean_repository_passes(self, repo: Path, capsys) -> None:
        code, out, _ = _run(capsys)
        assert (code, out) == (0, "")

    def test_a_word_in_an_old_blob_is_found_after_its_removal(
        self, repo: Path, capsys
    ) -> None:
        _commit(repo, {"notes.md": f"Built for {WORD}.\n"}, "Add notes")
        _git(repo, "rm", "-q", "notes.md")
        _git(repo, "commit", "-q", "--no-verify", "-m", "Drop notes")
        code, out, _ = _run(capsys)
        assert code == 1
        assert "notes.md: word 2 of the private list" in out
        assert WORD not in out.lower()

    def test_a_word_in_a_tree_name_is_found_without_naming_it(
        self, repo: Path, capsys
    ) -> None:
        _commit(repo, {f"{WORD}/x.txt": "plain\n"}, "Add folder")
        _git(repo, "rm", "-q", "-r", WORD)
        _git(repo, "commit", "-q", "--no-verify", "-m", "Drop folder")
        code, out, _ = _run(capsys)
        assert code == 1
        assert "in its name" in out
        assert WORD not in out.lower()

    def test_a_word_in_the_name_of_a_file_of_head_is_found(
        self, repo: Path, capsys
    ) -> None:
        _commit(repo, {f"{WORD}.md": "plain\n"}, "Add file")
        code, out, _ = _run(capsys)
        assert code == 1
        assert out.count("in its name") >= 1
        assert WORD not in out.lower()

    def test_a_word_in_a_commit_message_is_found(self, repo: Path, capsys) -> None:
        _commit(repo, {"b.py": "b = 1\n"}, f"Measure on {WORD}")
        code, out, _ = _run(capsys)
        assert code == 1
        assert "in its message" in out and "commit" in out
        assert WORD not in out.lower()

    def test_a_word_in_an_identity_is_found(self, repo: Path, capsys) -> None:
        _commit(
            repo,
            {"b.py": "b = 1\n"},
            "Add b",
            GIT_AUTHOR_EMAIL=f"dev@{WORD}.example",
        )
        code, out, _ = _run(capsys)
        assert code == 1
        assert "in its identity" in out
        assert WORD not in out.lower()

    def test_a_word_in_a_tag_message_is_found(self, repo: Path, capsys) -> None:
        _git(repo, "tag", "-a", "v1", "-m", f"For {WORD}")
        code, out, _ = _run(capsys)
        assert code == 1
        assert "tag " in out and "in its message" in out

    def test_a_branch_of_origin_is_read(self, repo: Path, tmp_path, capsys) -> None:
        origin = tmp_path / "origin.git"
        _git(tmp_path, "init", "-q", "--bare", str(origin))
        _git(repo, "remote", "add", "origin", str(origin))
        _git(repo, "switch", "-q", "-c", "side")
        _commit(repo, {"s.md": f"{WORD}\n"}, "Side")
        _git(repo, "push", "-q", "origin", "side")
        _git(repo, "switch", "-q", "main")
        _git(repo, "branch", "-q", "-D", "side")
        code, out, _ = _run(capsys)
        assert code == 1 and "s.md" in out

    def test_an_unreachable_object_is_not_read(self, repo: Path, capsys) -> None:
        _git(repo, "switch", "-q", "-c", "gone")
        _commit(repo, {"g.md": f"{WORD}\n"}, "Gone")
        _git(repo, "switch", "-q", "main")
        _git(repo, "branch", "-q", "-D", "gone")
        assert _run(capsys)[0] == 0

    def test_a_secret_in_the_tree_of_head_is_found(self, repo: Path, capsys) -> None:
        _commit(repo, {"k.py": f"TOKEN = '{FAKE_TOKEN}'\n"}, "Add key")
        code, out, _ = _run(capsys)
        assert code == 1 and "GitHub token" in out and "k.py" in out
        assert FAKE_TOKEN not in out

    def test_a_secret_in_an_old_blob_is_not_read(self, repo: Path, capsys) -> None:
        _commit(repo, {"k.py": f"TOKEN = '{FAKE_TOKEN}'\n"}, "Add key")
        _git(repo, "rm", "-q", "k.py")
        _git(repo, "commit", "-q", "--no-verify", "-m", "Drop key")
        assert _run(capsys)[0] == 0

    def test_a_secret_in_a_fixture_folder_is_not_read(self, repo: Path, capsys):
        _commit(repo, {"tests/k.py": f"TOKEN = '{FAKE_TOKEN}'\n"}, "Add fixture")
        assert _run(capsys)[0] == 0

    def test_a_fixture_folder_meets_the_private_list(self, repo: Path, capsys):
        _commit(repo, {"tests/k.py": f"{WORD}\n"}, "Add fixture")
        assert _run(capsys)[0] == 1

    def test_binary_content_meets_the_private_list(self, repo: Path, capsys) -> None:
        _commit(repo, {"b.bin": b"\0\1" + WORD.encode() + b"\0\2"}, "Add blob")
        code, out, _ = _run(capsys)
        assert code == 1 and "b.bin" in out and WORD not in out.lower()

    def test_a_word_of_utf16_text_is_found(self, repo: Path, capsys) -> None:
        _commit(repo, {"u.txt": f"Built for {WORD}.\n".encode("utf-16")}, "Add utf16")
        code, out, _ = _run(capsys)
        assert code == 1 and "u.txt" in out

    def test_binary_content_does_not_meet_the_secret_patterns(
        self, repo: Path, capsys
    ) -> None:
        _commit(repo, {"b.bin": b"\0" + FAKE_TOKEN.encode()}, "Add blob")
        assert _run(capsys)[0] == 0

    def test_a_word_after_a_long_run_is_found(self, repo: Path, capsys) -> None:
        _commit(repo, {"big.txt": "x" * 17_000_000 + WORD}, "Add big")
        code, out, _ = _run(capsys)
        assert code == 1 and "big.txt" in out

    def test_a_blob_past_the_memory_bound_exits_two(
        self, repo: Path, capsys, monkeypatch
    ) -> None:
        monkeypatch.setattr(scan_all, "MAX_BLOB", 10)
        _commit(repo, {"big.txt": "x" * 100 + WORD}, "Add big")
        code, _, err = _run(capsys)
        assert code == 2 and "not read, past 10 bytes" in err

    @pytest.mark.parametrize(
        ("setup", "kind"),
        [
            (["tag", f"v-{WORD}"], "tag ref"),
            (["branch", f"b-{WORD}"], "branch ref"),
        ],
    )
    def test_the_name_of_a_ref_is_found_without_naming_it(
        self, repo: Path, capsys, setup: list[str], kind: str
    ) -> None:
        _git(repo, *setup)
        if setup[0] == "branch":
            _git(repo, "switch", "-q", setup[1])
        code, out, _ = _run(capsys)
        assert code == 1 and kind in out and "in its name" in out
        assert WORD not in out.lower()

    def test_the_name_of_a_branch_of_origin_is_found(
        self, repo: Path, tmp_path: Path, capsys
    ) -> None:
        origin = tmp_path / "origin.git"
        _git(tmp_path, "init", "-q", "--bare", str(origin))
        _git(repo, "remote", "add", "origin", str(origin))
        _git(repo, "push", "-q", "origin", f"main:refs/heads/x-{WORD}")
        _git(repo, "fetch", "-q", "origin")
        code, out, _ = _run(capsys)
        assert code == 1 and "remote branch ref" in out
        assert WORD not in out.lower()

    def test_a_branch_that_is_not_current_is_not_read(self, repo: Path, capsys) -> None:
        _git(repo, "branch", f"b-{WORD}")
        assert _run(capsys)[0] == 0

    def test_a_detached_head_reads_no_branch(self, repo: Path, capsys) -> None:
        _git(repo, "switch", "-q", "--detach")
        assert _run(capsys)[0] == 0

    def test_a_path_with_a_private_name_is_not_printed(
        self, repo: Path, capsys
    ) -> None:
        _commit(repo, {f"{WORD}.md": f"{WORD}\n"}, "Add file")
        code, out, _ = _run(capsys)
        assert code == 1 and WORD not in out.lower()


class TestExitCodes:
    def test_a_missing_list_exits_two(self, repo: Path, words: Path, capsys) -> None:
        words.unlink()
        code, _, err = _run(capsys)
        assert code == 2 and "is missing" in err

    def test_a_line_that_does_not_compile_exits_two_when_clean(
        self, repo: Path, words: Path, capsys
    ) -> None:
        words.write_text("(broken\n")
        code, _, err = _run(capsys)
        assert code == 2 and "does not compile" in err

    def test_a_finding_beats_an_unused_list(
        self, repo: Path, words: Path, capsys
    ) -> None:
        words.write_text(f"(broken\n{WORD}\n")
        _commit(repo, {"b.md": f"{WORD}\n"}, "Add b")
        assert _run(capsys)[0] == 1

    def test_git_that_fails_exits_two(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.chdir(tmp_path)
        code, _, err = _run(capsys)
        assert code == 2 and "scan-all:" in err

    def test_it_runs_as_a_script(self, repo: Path) -> None:
        script = Path(scan_all.__file__)
        found = subprocess.run(
            [sys.executable, str(script)], capture_output=True, text=True, cwd=repo
        )
        assert found.returncode == 0, found.stderr


class TestTreeNames:
    def test_each_entry_gives_its_child_and_name(self) -> None:
        raw = b"100644 a.py\0" + b"\x01" * 20 + b"40000 src\0" + b"\x02" * 20
        assert list(scan_all.tree_names(raw, 20)) == [
            ("01" * 20, "a.py"),
            ("02" * 20, "src"),
        ]

    def test_an_identity_loses_its_timestamp(self) -> None:
        raw = "tree x\nauthor A <a@b> 1700000000 +0100\ntag v1\n\nBody\n"
        idents, rest = scan_all.ident_lines(raw)
        assert idents == ["A <a@b>"]
        assert rest == "v1\nBody\n"


class TestGithub:
    @pytest.fixture
    def pages(self, monkeypatch) -> dict[str, list[dict]]:
        served: dict[str, list[dict]] = {}
        monkeypatch.setattr(scan_all, "remote_repository", lambda: ("h", "o", "r"))

        def fake(host: str, endpoint: str) -> list[dict]:
            assert host == "h"
            for noun, path in scan_all.GITHUB_TEXT.items():
                if endpoint == f"repos/o/r/{path}":
                    return served.get(noun, [])
            raise AssertionError(endpoint)

        monkeypatch.setattr(scan_all, "gh_pages", fake)
        return served

    def test_the_default_never_calls_gh(self, repo: Path, monkeypatch, capsys):
        def boom(*args):
            raise AssertionError("network")

        monkeypatch.setattr(scan_all, "gh_pages", boom)
        assert _run(capsys)[0] == 0

    @pytest.mark.parametrize("noun", list(scan_all.GITHUB_TEXT))
    def test_a_word_in_each_kind_of_text_is_found(
        self, repo: Path, pages, noun: str, capsys
    ) -> None:
        pages[noun] = [{"number": 7, "title": "Fine", "body": f"On {WORD}"}]
        code, out, _ = _run(capsys, "--github")
        assert code == 1 and f"{noun} 7" in out
        assert WORD not in out.lower()

    def test_clean_text_passes(self, repo: Path, pages, capsys) -> None:
        pages["issue"] = [{"id": 1, "title": "Fine", "body": None}]
        assert _run(capsys, "--github")[0] == 0

    def test_a_failed_call_exits_two(self, repo: Path, monkeypatch, capsys) -> None:
        monkeypatch.setattr(scan_all, "remote_repository", lambda: ("h", "o", "r"))

        def broken(host, endpoint):
            raise OSError("gh api issues failed")

        monkeypatch.setattr(scan_all, "gh_pages", broken)
        code, _, err = _run(capsys, "--github")
        assert code == 2 and "gh api issues failed" in err


class TestRemote:
    @pytest.mark.parametrize(
        ("url", "found"),
        [
            ("https://github.com/o/r.git", ("github.com", "o", "r")),
            ("git@github.com:o/r.git", ("github.com", "o", "r")),
            ("ssh://git@host.example/o/r", ("host.example", "o", "r")),
        ],
    )
    def test_an_address_gives_host_owner_and_name(
        self, repo: Path, url: str, found: tuple[str, str, str]
    ) -> None:
        _git(repo, "remote", "add", "origin", url)
        assert scan_all.remote_repository() == found

    def test_no_origin_fails(self, repo: Path) -> None:
        with pytest.raises(OSError):
            scan_all.remote_repository()

    def test_an_address_that_does_not_parse_fails(self, repo: Path) -> None:
        _git(repo, "remote", "add", "origin", "nothing")
        with pytest.raises(OSError, match="not an address"):
            scan_all.remote_repository()


class TestGhPages:
    @pytest.fixture
    def fake_gh(self, tmp_path: Path, monkeypatch) -> Path:
        directory = tmp_path / "bin"
        directory.mkdir()
        script = directory / "gh"
        script.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$GH_LOG"\n'
            'if [ "$GH_FAIL" = 1 ]; then echo boom >&2; exit 1; fi\n'
            'echo \'[{"id": 1}] [{"id": 2}]\'\n'
            "echo '{\"id\": 3}'\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("GH_LOG", str(tmp_path / "log"))
        return script

    def test_pages_are_joined(self, fake_gh: Path, tmp_path: Path) -> None:
        found = scan_all.gh_pages("github.com", "repos/o/r/issues?state=all")
        assert [item["id"] for item in found] == [1, 2, 3]
        assert "--hostname" not in (tmp_path / "log").read_text()

    def test_another_host_is_named(self, fake_gh: Path, tmp_path: Path) -> None:
        scan_all.gh_pages("git.example", "repos/o/r/issues")
        assert "--hostname git.example" in (tmp_path / "log").read_text()

    def test_a_failure_raises(self, fake_gh: Path, monkeypatch) -> None:
        monkeypatch.setenv("GH_FAIL", "1")
        with pytest.raises(OSError, match="failed: boom"):
            scan_all.gh_pages("github.com", "repos/o/r/issues")

    def test_a_missing_gh_raises(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("PATH", str(tmp_path))
        with pytest.raises(OSError, match="gh cannot run"):
            scan_all.gh_pages("github.com", "repos/o/r/issues")

    def test_the_json_decoder_reads_an_empty_answer(
        self, fake_gh: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a, 0, b"  \n", b""),
        )
        assert scan_all.gh_pages("github.com", "x") == []


def test_secret_scan_exports_what_scan_all_reads() -> None:
    assert hasattr(secret_scan, "private_list_problem")
    assert json.dumps(sorted(scan_all.GITHUB_TEXT))
