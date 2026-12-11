"""Test the launcher the GUI puts in the menu of a Linux desktop."""

from pathlib import Path

from ish.interfaces.gui import launcher


class TestEntry:
    def test_the_entry_opens_the_window_of_its_tree(self) -> None:
        text = launcher.entry("/usr/bin/ish", Path("/src/fw"), Path("/i/ish.svg"))
        assert "Exec=/usr/bin/ish gui /src/fw\n" in text
        assert "Name=ish — fw\n" in text
        assert "Icon=/i/ish.svg\n" in text
        assert "Terminal=false\n" in text
        assert "Categories=Development;\n" in text

    def test_a_path_with_a_space_stays_one_word(self) -> None:
        text = launcher.entry("ish", Path("/my src"), Path("/i.svg"))
        assert "Exec=ish gui '/my src'\n" in text

    def test_the_path_of_the_shell_goes_with_the_launcher(self) -> None:
        """A menu gave no PATH with claude on it, which mise puts there."""
        text = launcher.entry("ish", Path("/fw"), Path("/i.svg"), "/a b:/usr/bin")
        assert "Exec=env 'PATH=/a b:/usr/bin' ish gui /fw\n" in text

    def test_the_root_is_named_by_its_path(self) -> None:
        assert "Name=ish — /\n" in launcher.entry("ish", Path("/"), Path("/i.svg"))


class TestInstall:
    def test_install_writes_the_entry_and_a_copy_of_the_icon(
        self, tmp_path: Path
    ) -> None:
        written = launcher.install(tmp_path, "ish", Path("/src/my fw"), "/usr/bin")
        assert written == tmp_path / "applications" / "ish-my-fw.desktop"
        icon = tmp_path / "icons" / "hicolor" / "scalable" / "apps" / "ish.svg"
        assert icon.read_bytes() == launcher.ICON.read_bytes()
        text = written.read_text(encoding="utf-8")
        assert f"Icon={icon}\n" in text
        assert "Exec=env PATH=/usr/bin ish gui '/src/my fw'\n" in text

    def test_the_root_has_a_file_name(self, tmp_path: Path) -> None:
        written = launcher.install(tmp_path, "ish", Path("/"))
        assert written.name == "ish-root.desktop"
