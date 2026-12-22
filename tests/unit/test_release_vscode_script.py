"""Test the script that cuts a release of the VS Code extension.

The script lives outside the package, and takes its version arithmetic
from the release script beside it. Load both by path.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load():
    """Import the script by path, with its directory on the path as a run has it."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location(
            "release_vscode_script", SCRIPTS / "release_vscode.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


extension = _load()
ReleaseError = extension.ReleaseError

CHANGELOG = (
    "# Changelog\n"
    "\n"
    "## Unreleased\n"
    "\n"
    "### Added\n"
    "\n"
    "- Ask a question.\n"
    "\n"
    "## 0.1.0 - 2026-09-23\n"
    "\n"
    "- Shipped.\n"
)


def manifest(version: str) -> str:
    """Return a manifest laid out by hand, with an array on one line."""
    return (
        "{\n"
        '  "name": "ish",\n'
        f'  "version": "{version}",\n'
        '  "keywords": ["search", "mcp"],\n'
        '  "engines": {\n'
        '    "vscode": "^1.90.0"\n'
        "  }\n"
        "}\n"
    )


def lock(version: str) -> str:
    """Return a lock file as npm writes one."""
    packages = {
        "": {"name": "ish", "version": version},
        "node_modules/typescript": {"version": "5.6.3"},
    }
    whole = {"name": "ish", "version": version, "packages": packages}
    return json.dumps(whole, indent=2) + "\n"


@pytest.fixture()
def repository(tmp_path, monkeypatch):
    """Build a throwaway repository whose extension declares 0.1.0."""
    folder = tmp_path / "contrib" / "vscode"
    folder.mkdir(parents=True)
    (folder / "package.json").write_text(manifest("0.1.0"))
    (folder / "package-lock.json").write_text(lock("0.1.0"))
    (folder / "CHANGELOG.md").write_text(CHANGELOG)
    # The package has a version and a changelog of its own.
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.17.0"\n')
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## Unreleased\n")
    monkeypatch.chdir(tmp_path)
    extension.git("init", "-q")
    extension.git("config", "user.email", "test@example.com")
    extension.git("config", "user.name", "Test")
    extension.git("add", ".")
    extension.git("commit", "-qm", "First")

    # It does not belong in a test: it installs packages from the network.
    monkeypatch.setattr(extension, "check", lambda: None)
    return tmp_path


def declared(repository: Path, name: str = "package.json") -> str:
    text = (repository / "contrib" / "vscode" / name).read_text()
    return json.loads(text)["version"]


class TestReadVersion:
    def test_reads_the_declared_version(self) -> None:
        assert extension.read_version(manifest("0.1.0")) == "0.1.0"

    @pytest.mark.parametrize("text", ['{"name": "ish"}', '{"version": 2}', "[]"])
    def test_refuses_a_manifest_declaring_none(self, text: str) -> None:
        with pytest.raises(ReleaseError, match="declares no version"):
            extension.read_version(text)

    def test_refuses_a_manifest_that_is_not_json(self) -> None:
        with pytest.raises(ReleaseError, match="is not JSON"):
            extension.read_version("{")

    def test_reads_the_version_of_this_extension(self) -> None:
        text = (SCRIPTS.parent / extension.MANIFEST).read_text()
        assert extension.SEMVER.match(extension.read_version(text))


class TestSetVersion:
    """npm version wrote the whole manifest again, and moved lines of it."""

    def test_the_manifest_changes_in_its_version_line_alone(self) -> None:
        written = extension.set_manifest_version(manifest("0.1.0"), "0.2.0")
        assert written == manifest("0.2.0")
        assert '  "keywords": ["search", "mcp"],\n' in written

    def test_a_version_of_a_dependency_is_left_alone(self) -> None:
        text = manifest("0.1.0").replace(
            '    "vscode": "^1.90.0"', '    "version": "9.9.9",\n    "vscode": "^1"'
        )
        written = extension.set_manifest_version(text, "0.2.0")
        assert '  "version": "0.2.0",\n' in written
        assert '    "version": "9.9.9",\n' in written

    def test_a_manifest_with_no_version_line_is_refused(self) -> None:
        with pytest.raises(ReleaseError, match="declares no version"):
            extension.set_manifest_version('{\n  "name": "ish"\n}\n', "0.2.0")

    def test_the_lock_file_names_the_version_in_both_places(self) -> None:
        written = extension.set_lock_version(lock("0.1.0"), "0.2.0")
        assert written == lock("0.2.0")
        assert json.loads(written)["packages"]["node_modules/typescript"] == {
            "version": "5.6.3"
        }

    @pytest.mark.parametrize("text", ["{", "[]", '{"name": "ish"}'])
    def test_a_lock_file_that_does_not_name_the_extension_is_refused(
        self, text: str
    ) -> None:
        with pytest.raises(ReleaseError, match="does not name the extension"):
            extension.set_lock_version(text, "0.2.0")

    def test_the_real_files_change_in_their_version_alone(self) -> None:
        """Write the version each file declares, and expect the same bytes."""
        root = SCRIPTS.parent
        text = (root / extension.MANIFEST).read_text()
        version = extension.read_version(text)
        assert extension.set_manifest_version(text, version) == text
        locked = (root / extension.LOCK).read_text()
        assert extension.set_lock_version(locked, version) == locked


class TestCut:
    def test_a_named_version_is_written_committed_and_tagged(self, repository) -> None:
        assert extension.cut("0.2.0") == "0.2.0"
        assert declared(repository) == "0.2.0"
        assert declared(repository, "package-lock.json") == "0.2.0"
        assert (repository / "contrib/vscode/package.json").read_text() == (
            manifest("0.2.0")
        )
        assert extension.git("tag", "--list") == "vscode-v0.2.0"
        assert extension.git("log", "-1", "--format=%s") == (
            "Release the VS Code extension 0.2.0"
        )
        assert extension.git("status", "--porcelain") == ""

    def test_no_version_takes_the_one_the_changelog_asks_for(self, repository) -> None:
        # The changelog holds an Added entry, so the minor number goes up.
        assert extension.cut(None) == "0.2.0"
        assert extension.git("tag", "--list") == "vscode-v0.2.0"

    @pytest.mark.parametrize("asked", ["v0.2.0", "vscode-v0.2.0"])
    def test_a_tag_names_the_same_version(self, repository, asked: str) -> None:
        assert extension.cut(asked) == "0.2.0"

    def test_the_entries_are_named_for_the_version(self, repository) -> None:
        extension.cut("0.2.0")
        notes = (repository / "contrib/vscode/CHANGELOG.md").read_text()
        assert f"## Unreleased\n\n## 0.2.0 - {extension.today()}\n" in notes
        assert extension.section(notes, "## 0.2.0") == "### Added\n\n- Ask a question."

    def test_the_package_keeps_its_version_and_its_changelog(self, repository) -> None:
        extension.cut("0.2.0")
        assert 'version = "0.17.0"' in (repository / "pyproject.toml").read_text()
        assert (repository / "CHANGELOG.md").read_text() == (
            "# Changelog\n\n## Unreleased\n"
        )

    def test_a_version_already_declared_is_tagged_not_raised(self, repository) -> None:
        before = extension.git("rev-parse", "HEAD")
        assert extension.cut("0.1.0") == "0.1.0"
        assert extension.git("rev-parse", "HEAD") == before
        assert extension.git("tag", "--list") == "vscode-v0.1.0"

    def test_a_declared_version_needs_an_entry_of_its_own(self, repository) -> None:
        notes = repository / "contrib/vscode/CHANGELOG.md"
        notes.write_text("# Changelog\n\n## Unreleased\n")
        extension.git("commit", "-qam", "Drop the entry")
        with pytest.raises(ReleaseError, match="has no entry for 0.1.0"):
            extension.cut("0.1.0")

    def test_refuses_to_go_backwards(self, repository) -> None:
        with pytest.raises(ReleaseError, match="does not come after"):
            extension.cut("0.0.9")

    def test_refuses_a_version_that_is_not_plain(self, repository) -> None:
        with pytest.raises(ReleaseError, match="not a plain X.Y.Z"):
            extension.cut("0.2.0-rc1")

    def test_refuses_a_tag_that_exists(self, repository) -> None:
        extension.git("tag", "vscode-v0.2.0")
        with pytest.raises(ReleaseError, match="vscode-v0.2.0 exists already"):
            extension.cut("0.2.0")

    def test_a_tag_of_the_package_is_another_tag(self, repository) -> None:
        extension.git("tag", "v0.2.0")
        assert extension.cut("0.2.0") == "0.2.0"

    def test_refuses_a_working_tree_with_changes(self, repository) -> None:
        (repository / "stray.txt").write_text("x")
        with pytest.raises(ReleaseError, match="working tree has changes"):
            extension.cut("0.2.0")

    def test_refuses_a_tree_with_no_extension(self, repository) -> None:
        extension.git("rm", "-q", "contrib/vscode/package.json")
        extension.git("commit", "-qm", "Drop the manifest")
        with pytest.raises(ReleaseError, match="package.json is missing"):
            extension.cut("0.2.0")

    def test_refuses_a_missing_changelog(self, repository) -> None:
        extension.git("rm", "-q", "contrib/vscode/CHANGELOG.md")
        extension.git("commit", "-qm", "Drop the changelog")
        with pytest.raises(ReleaseError, match="CHANGELOG.md is missing"):
            extension.cut("0.2.0")

    def test_a_release_that_says_nothing_writes_no_version(self, repository) -> None:
        notes = repository / "contrib/vscode/CHANGELOG.md"
        notes.write_text("# Changelog\n\n## Unreleased\n\n## 0.1.0 - 2026-09-23\n")
        extension.git("commit", "-qam", "Empty the entries")
        with pytest.raises(ReleaseError, match="contrib/vscode/CHANGELOG.md: "):
            extension.cut("0.2.0")
        assert declared(repository) == "0.1.0"
        assert extension.git("status", "--porcelain") == ""

    def test_a_failing_check_puts_every_file_back(
        self, repository, monkeypatch
    ) -> None:
        def boom() -> None:
            raise ReleaseError("npm run check failed, so nothing was committed")

        monkeypatch.setattr(extension, "check", boom)
        before = extension.git("rev-parse", "HEAD")
        with pytest.raises(ReleaseError, match="npm run check failed"):
            extension.cut("0.2.0")
        assert declared(repository) == "0.1.0"
        assert declared(repository, "package-lock.json") == "0.1.0"
        assert (repository / "contrib/vscode/CHANGELOG.md").read_text() == CHANGELOG
        assert extension.git("rev-parse", "HEAD") == before
        assert extension.git("tag", "--list") == ""


class Ran:
    """Stand in for subprocess.run, and keep each command line."""

    def __init__(self, code: int = 0, fail: OSError | None = None) -> None:
        self.code = code
        self.fail = fail
        self.calls: list[tuple[tuple[str, ...], Path]] = []

    def __call__(self, words, cwd, check):
        if self.fail:
            raise self.fail
        self.calls.append((tuple(words), cwd))
        return type("Done", (), {"returncode": self.code})()


class TestNpm:
    """npm runs in the directory of the extension, never at the top of the tree."""

    def test_the_check_installs_then_compiles_and_tests(self, monkeypatch) -> None:
        ran = Ran()
        monkeypatch.setattr(extension.subprocess, "run", ran)
        extension.check()
        assert ran.calls == [
            (("npm", "ci"), extension.EXTENSION),
            (("npm", "run", "check"), extension.EXTENSION),
        ]

    def test_a_command_that_fails_stops_the_release(self, monkeypatch) -> None:
        monkeypatch.setattr(extension.subprocess, "run", Ran(code=1))
        with pytest.raises(ReleaseError, match="npm ci failed"):
            extension.check()

    def test_a_machine_with_no_npm_says_so(self, monkeypatch) -> None:
        missing = FileNotFoundError("npm")
        monkeypatch.setattr(extension.subprocess, "run", Ran(fail=missing))
        with pytest.raises(ReleaseError, match="cannot run npm"):
            extension.check()


class TestMain:
    def test_it_names_the_tag_to_push(self, repository, capsys) -> None:
        assert extension.main(["0.2.0"]) == 0
        said = capsys.readouterr().out
        assert "Tagged vscode-v0.2.0." in said
        assert " vscode-v0.2.0\n" in said

    def test_a_refusal_is_one_line_and_an_exit_code(self, repository, capsys) -> None:
        assert extension.main(["0.0.1"]) == 1
        assert capsys.readouterr().err == (
            "release-vscode: 0.0.1 does not come after the declared 0.1.0\n"
        )


class TestNext:
    def test_prints_the_version_the_changelog_asks_for(
        self, repository, capsys
    ) -> None:
        assert extension.main(["--next"]) == 0
        assert capsys.readouterr().out == "0.2.0\n"
        assert extension.git("status", "--porcelain") == ""

    def test_prints_nothing_when_no_release_is_owed(self, repository, capsys) -> None:
        changelog = repository / "contrib" / "vscode" / "CHANGELOG.md"
        changelog.write_text("# Changelog\n\n## Unreleased\n\n## 0.1.0\n\n- Old.\n")
        assert extension.main(["--next"]) == 0
        assert capsys.readouterr().out == ""

    def test_a_missing_changelog_is_one_line(self, repository, capsys) -> None:
        (repository / "contrib" / "vscode" / "CHANGELOG.md").unlink()
        assert extension.main(["--next"]) == 1
        assert capsys.readouterr().err.startswith("release-vscode: ")


class TestTheReleaseOfThePackageNamesTheToolsOfTheExtension:
    """A release that changes a tool the extension calls owes an extension release."""

    def test_the_release_skill_names_each_tool_the_extension_calls(self) -> None:
        root = SCRIPTS.parent
        client = (root / "contrib" / "vscode" / "src" / "server.ts").read_text()
        called = set(re.findall(r'callTool\(\s*"(\w+)"', client))
        skill = (root / ".claude" / "skills" / "release" / "SKILL.md").read_text()
        assert called
        assert sorted(name for name in called if f"`{name}`" not in skill) == []
