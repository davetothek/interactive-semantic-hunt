"""Test the git-aware file filter."""

import os
import subprocess
from pathlib import Path

import pytest

from ish.adapters.vcs.git import GitVisibleFiles


def git(root: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "Test")
    (tmp_path / ".gitignore").write_text("build/\n*.log\n")
    (tmp_path / "app.py").write_text("pass\n")
    (tmp_path / "notes.log").write_text("noise\n")
    build = tmp_path / "build"
    build.mkdir()
    (build / "gen.py").write_text("pass\n")
    git(tmp_path, "add", "app.py", ".gitignore")
    git(tmp_path, "commit", "-qm", "first")
    return tmp_path


class TestInsideARepository:
    """Verify the answers git gives."""

    def test_tracked_file_is_visible(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).ignores(repo / "app.py") is False

    def test_ignored_directory(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).ignores(repo / "build" / "gen.py") is True

    def test_ignored_suffix(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).ignores(repo / "notes.log") is True

    def test_untracked_but_not_ignored_is_visible(self, repo: Path) -> None:
        """A file just written must be indexed before it is committed."""
        (repo / "fresh.py").write_text("pass\n")
        assert GitVisibleFiles(repo).ignores(repo / "fresh.py") is False

    def test_a_name_that_is_not_utf_8_hides_no_file(self, repo: Path) -> None:
        """git prints the bytes of a name, and one bad name stops no listing."""
        odd = repo / os.fsdecode(b"caf\xe9.py")
        subprocess.run(
            ["git", "-C", str(repo), "update-index", "-z", "--index-info"],
            input=b"100644 " + b"1" * 40 + b"\tcaf\xe9.py\0",
            check=True,
        )
        visible = GitVisibleFiles(repo)
        assert visible.ignores(odd) is False
        assert visible.ignores(repo / "app.py") is False
        assert visible.ignores(repo / "notes.log") is True

    def test_nested_gitignore_is_honored(self, repo: Path) -> None:
        """Reimplementing the rules would miss this; git does not."""
        nested = repo / "pkg"
        nested.mkdir()
        (nested / ".gitignore").write_text("secret.py\n")
        (nested / "secret.py").write_text("pass\n")
        (nested / "open.py").write_text("pass\n")

        visible = GitVisibleFiles(repo)
        assert visible.ignores(nested / "secret.py") is True
        assert visible.ignores(nested / "open.py") is False

    def test_the_repository_is_read_once(self, repo: Path, monkeypatch) -> None:
        """The scan asks about every file, so the answer must be cached."""
        visible = GitVisibleFiles(repo)
        visible.ignores(repo / "app.py")

        calls: list[list[str]] = []
        real = subprocess.run

        def counted(command, **kwargs):
            calls.append(command)
            return real(command, **kwargs)

        monkeypatch.setattr(subprocess, "run", counted)
        for _ in range(20):
            visible.ignores(repo / "app.py")
        assert calls == []

    def test_a_known_checkout_is_not_asked_for_again(
        self, repo: Path, monkeypatch
    ) -> None:
        """The caller that knows the checkout spares the filter one command."""
        calls: list[list[str]] = []
        real = subprocess.run

        def counted(command, **kwargs):
            calls.append(command)
            return real(command, **kwargs)

        monkeypatch.setattr(subprocess, "run", counted)
        visible = GitVisibleFiles(repo, checkout=repo)
        assert visible.ignores(repo / "build" / "gen.py") is True
        assert visible.ignores(repo / "app.py") is False
        assert [command[7] for command in calls] == ["ls-files"]


class TestOutsideARepository:
    """Verify that the filter is inert where git cannot help."""

    def test_plain_directory_ignores_nothing(self, tmp_path: Path) -> None:
        assert GitVisibleFiles(tmp_path).ignores(tmp_path / "a.py") is False

    def test_path_outside_the_repository(self, repo: Path, tmp_path_factory) -> None:
        elsewhere = tmp_path_factory.mktemp("elsewhere") / "x.py"
        assert GitVisibleFiles(repo).ignores(elsewhere) is False

    def test_a_sibling_whose_name_begins_alike_is_outside(self, repo: Path) -> None:
        """`repo2/x.py` is not under `repo/`, however the names begin."""
        sibling = repo.with_name(repo.name + "2")
        sibling.mkdir()
        (sibling / "x.py").write_text("pass\n")
        assert GitVisibleFiles(repo).ignores(sibling / "x.py") is False

    def test_missing_git_is_not_fatal(self, repo: Path, monkeypatch) -> None:
        def unavailable(*args, **kwargs):
            raise FileNotFoundError("git")

        monkeypatch.setattr(subprocess, "run", unavailable)
        assert GitVisibleFiles(repo).ignores(repo / "build" / "gen.py") is False

    def test_a_failing_command_is_not_fatal(self, repo: Path, monkeypatch) -> None:
        class Failed:
            returncode = 128
            stdout = ""
            stderr = "fatal: not a git repository"

        monkeypatch.setattr(subprocess, "run", lambda *a, **k: Failed())
        assert GitVisibleFiles(repo).ignores(repo / "app.py") is False

    def test_a_timeout_is_not_fatal(self, repo: Path, monkeypatch) -> None:
        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="git", timeout=10)

        monkeypatch.setattr(subprocess, "run", slow)
        assert GitVisibleFiles(repo).ignores(repo / "app.py") is False


class TestATreeOutsideGitAsksOnce:
    """Outside a repository, git answers nothing, and the filter keeps that.

    A scan of a 20-copy tree outside git ran one `git rev-parse` per
    file: 2,742 processes and 5.6 s for a query that costs 0.4 s.
    """

    def test_git_is_asked_once_for_many_files(self, tmp_path: Path, monkeypatch):
        calls: list[list[str]] = []
        real = subprocess.run

        def counted(command, **kwargs):
            calls.append(command)
            return real(command, **kwargs)

        monkeypatch.setattr(subprocess, "run", counted)
        visible = GitVisibleFiles(tmp_path)
        for index in range(20):
            assert visible.ignores(tmp_path / f"f{index}.py") is False
        assert len(calls) == 1


def test_a_second_call_reuses_the_cached_answer(repo: Path) -> None:
    """The loader returns the same set rather than re-reading."""
    visible = GitVisibleFiles(repo)
    first = visible._load()
    assert first is not None
    assert visible._load() is first


def test_a_failure_listing_files_is_not_fatal(repo: Path, monkeypatch) -> None:
    """Finding the repository may succeed while listing it fails."""
    real = subprocess.run

    def selective(command, **kwargs):
        if "ls-files" in command:

            class Failed:
                returncode = 128
                stdout = ""
                stderr = "fatal: index corrupt"

            return Failed()
        return real(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", selective)
    assert GitVisibleFiles(repo).ignores(repo / "build" / "gen.py") is False


class TestScanningASubdirectory:
    """Verify the answers hold when the scan root is below the repository.

    `git ls-files` reports paths relative to the working directory, so a
    subdirectory scan resolved every path against the wrong base and
    reported the whole tree as ignored.
    """

    @pytest.fixture()
    def nested(self, repo: Path) -> Path:
        package = repo / "pkg"
        package.mkdir()
        (package / "real.py").write_text("pass\n")
        (package / "junk.log").write_text("noise\n")
        git(repo, "add", "pkg/real.py")
        git(repo, "commit", "-qm", "nested")
        return package

    def test_tracked_file_below_the_root_is_visible(self, nested: Path) -> None:
        assert GitVisibleFiles(nested).ignores(nested / "real.py") is False

    def test_ignored_file_below_the_root_is_ignored(self, nested: Path) -> None:
        assert GitVisibleFiles(nested).ignores(nested / "junk.log") is True

    def test_a_subdirectory_scan_sees_its_files(self, nested: Path) -> None:
        """The whole point: the scan must not report everything ignored."""
        visible = GitVisibleFiles(nested)
        assert visible.ignores(nested / "real.py") is False


class TestAFolderThatHoldsNoVisibleFile:
    """Verify ``empty`` says what ``ignores`` says for every file below a folder."""

    def test_an_ignored_folder_is_empty(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).empty(repo / "build") is True

    def test_a_folder_below_an_ignored_one_is_empty(self, repo: Path) -> None:
        (repo / "build" / "out").mkdir()
        (repo / "build" / "out" / "x.py").write_text("pass\n")
        assert GitVisibleFiles(repo).empty(repo / "build" / "out") is True

    def test_a_folder_with_a_tracked_file_is_not_empty(self, repo: Path) -> None:
        (repo / "src").mkdir()
        (repo / "src" / "a.py").write_text("pass\n")
        git(repo, "add", "src/a.py")
        assert GitVisibleFiles(repo).empty(repo / "src") is False

    def test_a_folder_with_a_new_file_is_not_empty(self, repo: Path) -> None:
        (repo / "fresh").mkdir()
        (repo / "fresh" / "a.py").write_text("pass\n")
        assert GitVisibleFiles(repo).empty(repo / "fresh") is False

    def test_a_folder_above_a_visible_file_is_not_empty(self, repo: Path) -> None:
        (repo / "a" / "b").mkdir(parents=True)
        (repo / "a" / "b" / "c.py").write_text("pass\n")
        assert GitVisibleFiles(repo).empty(repo / "a") is False
        assert GitVisibleFiles(repo).empty(repo / "a" / "b") is False

    def test_a_folder_that_holds_no_file_is_empty(self, repo: Path) -> None:
        (repo / "void").mkdir()
        assert GitVisibleFiles(repo).empty(repo / "void") is True

    def test_a_nested_repository_is_empty(self, repo: Path) -> None:
        """git lists the folder of a nested repository, and none of its files."""
        nested = repo / "nested"
        nested.mkdir()
        git(nested, "init", "-q")
        (nested / "a.py").write_text("pass\n")
        visible = GitVisibleFiles(repo)
        assert visible.empty(nested) is True
        assert visible.ignores(nested / "a.py") is True

    def test_the_answer_matches_the_answer_for_each_file(self, repo: Path) -> None:
        (repo / "src" / "deep").mkdir(parents=True)
        (repo / "src" / "deep" / "a.py").write_text("pass\n")
        (repo / "build" / "x").mkdir()
        (repo / "build" / "x" / "b.py").write_text("pass\n")
        visible = GitVisibleFiles(repo)
        for folder in (repo / "src", repo / "src" / "deep", repo / "build" / "x"):
            files = [p for p in folder.rglob("*") if p.is_file()]
            assert visible.empty(folder) == all(visible.ignores(p) for p in files)

    def test_a_folder_outside_the_repository_is_not_empty(
        self, repo: Path, tmp_path_factory
    ) -> None:
        elsewhere = tmp_path_factory.mktemp("elsewhere")
        assert GitVisibleFiles(repo).empty(elsewhere) is False

    def test_a_sibling_whose_name_begins_alike_is_outside(self, repo: Path) -> None:
        sibling = repo.with_name(repo.name + "2")
        sibling.mkdir()
        assert GitVisibleFiles(repo).empty(sibling) is False

    def test_the_top_of_the_repository_is_inside(self, repo: Path) -> None:
        assert GitVisibleFiles(repo).empty(repo) is False

    def test_a_tree_reached_through_a_link_is_outside(
        self, repo: Path, tmp_path_factory
    ) -> None:
        """The files git lists are real paths, so a path through a link is no one's."""
        link = tmp_path_factory.mktemp("links") / "view"
        link.symlink_to(repo, target_is_directory=True)
        assert GitVisibleFiles(link).empty(link / "build") is False

    def test_a_plain_directory_is_not_empty(self, tmp_path: Path) -> None:
        assert GitVisibleFiles(tmp_path).empty(tmp_path / "x") is False

    def test_without_git_no_folder_is_empty(self, repo: Path, monkeypatch) -> None:
        def unavailable(*args, **kwargs):
            raise FileNotFoundError("git")

        monkeypatch.setattr(subprocess, "run", unavailable)
        assert GitVisibleFiles(repo).empty(repo / "build") is False

    def test_the_repository_is_read_once(self, repo: Path, monkeypatch) -> None:
        calls: list[object] = []
        original = subprocess.run

        def counting(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)

        monkeypatch.setattr(subprocess, "run", counting)
        visible = GitVisibleFiles(repo, checkout=repo)
        visible.empty(repo / "build")
        visible.ignores(repo / "build" / "gen.py")
        visible.empty(repo / "build")
        assert len(calls) == 1


class TestTheWalkOfARepositoryWithAnIgnoredFolder:
    """Verify the walk skips a folder that git ignores, and reports what it must.

    A repository that ignores a large build folder was walked to its
    last file, only to drop each file. The walk now skips the folder
    when git shows nothing in it. It must still reach the folder when
    ``unignore`` names a path in it, and when a grepable entry could be
    hidden by an ignored name below it.
    """

    @pytest.fixture()
    def tree(self, repo: Path) -> Path:
        (repo / "build" / "out").mkdir()
        (repo / "build" / "out" / "gen.py").write_text("x = 1\n")
        (repo / "build" / "docs").mkdir()
        (repo / "build" / "docs" / "d.py").write_text("x = 1\n")
        return repo

    @staticmethod
    def _scan(tree: Path, **options):
        from dataclasses import replace

        from ish import bootstrap
        from ish.settings import Settings

        settings = replace(Settings(), **options)
        return bootstrap.build_scan(settings, tree, identity=(tree / ".git", tree))

    @staticmethod
    def _listed(scan, tree: Path, monkeypatch) -> list[str]:
        listed: list[str] = []
        original = os.scandir

        def watched(directory: Path):
            listed.append(Path(directory).name)
            return original(directory)

        monkeypatch.setattr(os, "scandir", watched)
        scan.discover(tree)
        return listed

    def test_the_folder_is_not_listed(self, tree: Path, monkeypatch) -> None:
        listed = self._listed(self._scan(tree), tree, monkeypatch)
        assert "build" not in listed

    def test_the_files_are_those_of_a_walk_that_enters_it(self, tree: Path) -> None:
        found = self._scan(tree).discover(tree)
        assert found == [tree / "app.py"]

    def test_unignore_finds_a_file_in_it(self, tree: Path, monkeypatch) -> None:
        scan = self._scan(tree, unignore=["build/out/"])
        assert scan.discover(tree) == [tree / "app.py", tree / "build/out/gen.py"]

    def test_a_grepable_path_below_it_is_still_reported(
        self, tree: Path, caplog
    ) -> None:
        scan = self._scan(
            tree, grepable=[r"(?:^|/)build/docs(?:/|$)"], ignore=["docs", ".git"]
        )
        with caplog.at_level("WARNING", logger="ish.application.scan"):
            found = scan.discover(tree)
        assert found == [tree / "app.py"]
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "'docs'" in warnings[0]
