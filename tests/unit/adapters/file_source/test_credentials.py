"""Test the question that the file sources ask git for a credential."""

import subprocess
from pathlib import Path

import pytest

from ish.adapters.file_source import _credentials
from ish.adapters.file_source._credentials import git_credentials

URL = "https://git.example.invalid/hw/specs.git"


class TestGitCredentials:
    """Verify ish asks git for the credential it keeps, and never prompts."""

    @pytest.fixture(autouse=True)
    def no_user_config(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for name in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_CONFIG_COUNT"):
            monkeypatch.delenv(name, raising=False)

    def test_a_helper_gives_the_credential(self, monkeypatch) -> None:
        helper = "!f() { cat >/dev/null; echo username=user; echo password=s=cret; }; f"
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", helper)
        assert git_credentials(URL) == ("user", "s=cret")

    @pytest.mark.parametrize(
        ("user", "password"), [("me", "first"), ("me%40corp.invalid", "second")]
    )
    def test_the_user_name_of_the_url_chooses_the_login(
        self, monkeypatch, tmp_path: Path, user: str, password: str
    ) -> None:
        """git got the user name as a part of the host, and found no login."""
        kept = tmp_path / "kept"
        kept.write_text(
            "https://me:first@git.example.invalid\n"
            "https://me%40corp.invalid:second@git.example.invalid\n"
        )
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"store --file={kept}")
        found = git_credentials(URL.replace("https://", f"https://{user}@"))
        assert found is not None
        assert found[1] == password

    @pytest.mark.parametrize("end", ["%0A", "%00"])
    def test_a_user_name_adds_no_field_to_the_question(self, monkeypatch, end) -> None:
        def runs(*args, **kwargs):
            raise AssertionError("git got the question")

        monkeypatch.setattr(_credentials.programs, "run", runs)
        url = URL.replace("https://", f"https://me{end}host=other.invalid@")
        assert git_credentials(url) is None

    def test_no_helper_gives_none(self) -> None:
        assert git_credentials(URL) is None

    @pytest.mark.parametrize("name", ["GIT_ASKPASS", "SSH_ASKPASS", "core.askPass"])
    def test_no_dialog_asks_for_a_password(
        self, monkeypatch, tmp_path: Path, name: str
    ) -> None:
        """A desktop sets such a program, and it opens a window for each host."""
        marker, dialog = tmp_path / "opened", tmp_path / "dialog"
        dialog.write_text(f"#!/bin/sh\necho \"$1\" >> '{marker}'\necho typed\n")
        dialog.chmod(0o755)
        if name == "core.askPass":
            monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
            monkeypatch.setenv("GIT_CONFIG_KEY_0", name)
            monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(dialog))
        else:
            monkeypatch.setenv(name, str(dialog))
        assert git_credentials(URL) is None
        assert not marker.exists()

    def test_no_git_gives_none(self, monkeypatch) -> None:
        monkeypatch.setenv("PATH", "")
        assert git_credentials(URL) is None

    def test_a_helper_that_hangs_gives_none(self, monkeypatch) -> None:
        def hangs(*args, **kwargs):
            raise subprocess.TimeoutExpired("git", 60)

        monkeypatch.setattr(_credentials.subprocess, "run", hangs)
        assert git_credentials(URL) is None


class TestTheRepositoryOfTheWorkingDirectory:
    """git asked for a credential reads the config of the repository it runs in.

    That config comes with the tree, and it can name a program as the
    credential helper or as the program that asks for a password. Only
    the helper of the user answers.
    """

    @pytest.fixture()
    def marker(self, tmp_path: Path, monkeypatch) -> Path:
        """Run in a repository whose config names a program that writes this file."""
        marker = tmp_path / "program-ran"
        program = tmp_path / "program"
        program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
        program.chmod(0o755)
        tree = tmp_path / "tree"
        tree.mkdir()
        for words in (
            ["init", "-q"],
            ["config", "credential.helper", f"!{program}"],
            ["config", "core.askPass", str(program)],
        ):
            subprocess.run(["git", "-C", str(tree), *words], check=True)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(tree)
        return marker

    def test_no_program_of_the_tree_runs(self, marker: Path) -> None:
        subprocess.run(
            ["git", "credential", "fill"],
            input=b"protocol=https\nhost=git.example.invalid\n\n",
            capture_output=True,
        )
        assert marker.exists()
        marker.unlink()

        assert git_credentials(URL) is None
        assert not marker.exists()

    def test_the_helper_of_the_user_answers(self, marker: Path, tmp_path) -> None:
        (tmp_path / "gitconfig").write_text(
            '[credential]\n\thelper = "!echo username=user; echo password=secret; :"\n'
        )
        assert git_credentials(URL) == ("user", "secret")
        assert not marker.exists()
