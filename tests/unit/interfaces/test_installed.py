"""Test which tool installed ish, read from what each tool leaves behind."""

import os
import shutil
from pathlib import Path

import pytest

from ish.interfaces import installed as module
from ish.interfaces.installed import (
    MISE,
    OTHER,
    PACKAGE,
    PIPX,
    UNKNOWN,
    UV,
    installed,
    replaced,
    version,
)


def receipt(prefix: Path, requirement: str) -> Path:
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "uv-receipt.toml").write_text(f"[tool]\nrequirements = [{requirement}]\n")
    return prefix


class TestInstalled:
    def test_a_uv_tool_from_pypi(self, tmp_path: Path) -> None:
        prefix = receipt(tmp_path, f'{{ name = "{PACKAGE}", specifier = ">=0.17" }}')
        found = installed(prefix, {})
        assert (found.kind, found.from_pypi) == (UV, True)
        assert found.requirement == {"name": PACKAGE, "specifier": ">=0.17"}

    def test_a_uv_tool_from_a_folder_is_not_from_pypi(self, tmp_path: Path) -> None:
        prefix = receipt(tmp_path, f'{{ name = "{PACKAGE}", directory = "/src" }}')
        assert installed(prefix, {}).from_pypi is False

    @pytest.mark.parametrize(
        "text", ["not toml [", '[tool]\nrequirements = [{ name = "other" }]\n']
    )
    def test_a_receipt_that_cannot_be_read_is_uv_and_not_from_pypi(
        self, tmp_path: Path, text: str
    ) -> None:
        (tmp_path / "uv-receipt.toml").write_text(text)
        found = installed(tmp_path, {})
        assert (found.kind, found.from_pypi, found.requirement) == (UV, False, None)

    def test_pipx(self, tmp_path: Path) -> None:
        (tmp_path / "pipx_metadata.json").write_text("{}")
        assert installed(tmp_path, {}) == module.Installed(PIPX, from_pypi=True)

    def test_mise_is_asked_before_the_receipt_its_backend_leaves(
        self, tmp_path: Path
    ) -> None:
        """The pipx backend of mise can run uv, which leaves a receipt."""
        prefix = tmp_path / "mise" / "installs" / f"pipx-{PACKAGE}" / "0.17.0"
        receipt(prefix, f'{{ name = "{PACKAGE}" }}')
        found = installed(prefix, {"MISE_DATA_DIR": str(tmp_path / "mise")})
        assert found == module.Installed(MISE, from_pypi=True, tool=f"pipx:{PACKAGE}")

    def test_mise_lives_under_the_data_directory_of_xdg(self, tmp_path: Path) -> None:
        prefix = tmp_path / "mise" / "installs" / "ubi-ish" / "1"
        prefix.mkdir(parents=True)
        found = installed(prefix, {"XDG_DATA_HOME": str(tmp_path)})
        # A backend this module does not read gets no name.
        assert (found.kind, found.from_pypi, found.tool) == (MISE, False, "")

    def test_mise_defaults_to_the_home(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        prefix = tmp_path / ".local" / "share" / "mise" / "installs" / "pipx-x"
        prefix.mkdir(parents=True)
        assert installed(prefix, {}).tool == "pipx:x"

    def test_the_folder_of_mise_itself_is_no_install(self, tmp_path: Path) -> None:
        installs = tmp_path / "mise" / "installs"
        installs.mkdir(parents=True)
        assert (
            installed(installs, {"MISE_DATA_DIR": str(tmp_path / "mise")}).kind == OTHER
        )

    def test_anything_else_is_other(self, tmp_path: Path) -> None:
        assert installed(tmp_path, {"MISE_DATA_DIR": str(tmp_path / "m")}).kind == OTHER

    def test_the_environment_of_the_process_is_the_default(self, tmp_path) -> None:
        assert installed(tmp_path).kind == OTHER


class TestVersion:
    def test_the_version_of_a_source_tree_is_unknown(self, monkeypatch) -> None:
        import importlib.metadata

        def missing(_name: str) -> str:
            raise importlib.metadata.PackageNotFoundError

        monkeypatch.setattr(importlib.metadata, "version", missing)
        assert version() == "unknown"

    @pytest.mark.parametrize("found", [TypeError, None, ""])
    def test_an_install_that_is_half_written_has_no_version(
        self, monkeypatch, found: object
    ) -> None:
        def half(_name: str) -> object:
            if found is TypeError:
                raise TypeError
            return found

        monkeypatch.setattr("importlib.metadata.version", half)
        assert version() == UNKNOWN
        assert not replaced("1.0") and not replaced(UNKNOWN)

    def test_every_reader_of_the_version_reads_it_here(self, monkeypatch) -> None:
        from ish.interfaces import doctor
        from ish.interfaces.cli import args
        from ish.interfaces.mcp import server

        monkeypatch.setattr(module, "version", lambda: "9.9.9")
        assert args.installed_version() == "9.9.9"
        assert server.installed_version() == "9.9.9"
        monkeypatch.setattr(doctor.updates, "version", lambda: "8.8.8")
        assert doctor.version() == "8.8.8"


class TestAnotherVersionOnTheDisk:
    @pytest.fixture()
    def disk(self, tmp_path: Path, monkeypatch) -> Path:
        """Install version 1.0, and run the code of that install."""
        monkeypatch.syspath_prepend(str(tmp_path))
        self.write(tmp_path, "1.0")
        running = tmp_path / "ish" / "interfaces" / "installed.py"
        monkeypatch.setattr(module, "__file__", str(running))
        return tmp_path

    def write(self, disk: Path, number: str) -> None:
        for old in disk.glob("*.dist-info"):
            shutil.rmtree(old)
        info = disk / f"{PACKAGE.replace('-', '_')}-{number}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Name: {PACKAGE}\nVersion: {number}\n")

    def test_an_update_is_seen_by_the_process_that_runs(self, disk: Path) -> None:
        assert version() == "1.0"
        assert not replaced("1.0")
        self.write(disk, "1.1")
        assert replaced("1.0")

    @pytest.mark.skipif(os.name != "posix", reason="Windows needs a right for a link")
    def test_an_install_of_links_into_a_cache_is_seen(
        self, disk: Path, tmp_path_factory
    ) -> None:
        """uv makes one with ``link-mode = "symlink"``."""
        cached = tmp_path_factory.mktemp("cache") / "installed.py"
        cached.touch()
        running = Path(str(module.__file__))
        running.parent.mkdir(parents=True)
        running.symlink_to(cached)
        assert not replaced("1.0")
        self.write(disk, "1.1")
        assert replaced("1.0")

    def test_a_moment_with_no_install_is_no_update(self, disk: Path) -> None:
        (info,) = disk.glob("*.dist-info")
        (info / "METADATA").unlink()
        assert not replaced("1.0")

    def test_code_from_another_place_is_not_replaced(
        self, disk: Path, monkeypatch
    ) -> None:
        """An editable install and a checkout run the source, which has no version."""
        monkeypatch.setattr(module, "__file__", str(disk / "src/ish/interfaces/x.py"))
        self.write(disk, "1.1")
        assert not replaced("1.0")
