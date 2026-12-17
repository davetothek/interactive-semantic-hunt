"""Test that the package ships the icons of the window and the launcher."""

import tomllib
from fnmatch import fnmatch
from pathlib import Path

import pytest

from ish.interfaces import icons

ROOT = Path(__file__).resolve().parents[3]


class TestThePackageShipsItsIcons:
    @pytest.mark.parametrize("icon", [icons.ICON, icons.ICNS, icons.ICO])
    def test_each_icon_is_a_file_the_wheel_keeps(self, icon: Path) -> None:
        assert icon.is_file()
        backend = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
        excluded = backend["tool"]["uv"]["build-backend"]["wheel-exclude"]
        shipped = icon.relative_to(ROOT / "src").as_posix()
        assert shipped.startswith("ish/interfaces/assets/")
        assert not any(
            shipped.startswith(f"{pattern}/") or fnmatch(shipped, pattern)
            for pattern in excluded
        )
