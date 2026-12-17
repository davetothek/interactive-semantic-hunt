"""Render the icon of ish for the menus of macOS and Windows, from its SVG.

The SVG in ``src/ish/interfaces/assets`` is the source. A Linux menu
reads it as it is. macOS reads an ``.icns`` and Windows an ``.ico``, and
neither system can draw an SVG for a menu, so the package ships both,
rendered here. The Marketplace takes a PNG for the listing of the VS
Code extension, rendered here too. Change the SVG, then run this again:

    uvx --with cairosvg --with pillow python scripts/render_icons.py

cairosvg draws the SVG and Pillow writes both files. Neither is a
dependency of ish.
"""

import io
import sys
from pathlib import Path

import cairosvg
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
# uvx runs the script without an install of ish, so read the names of
# the icons from the source tree.
sys.path.insert(0, str(ROOT / "src"))

from ish.interfaces.icons import ICNS, ICO, ICON  # noqa: E402

# The icon of the VS Code extension, which its manifest names.
EXTENSION_ICON = ROOT / "contrib/vscode/icon.png"
EXTENSION_SIZE = 256

# The sizes each system picks from, largest first.
ICNS_SIZE = 1024
ICO_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]


def drawn(size: int) -> Image.Image:
    """Return the SVG drawn at *size* pixels square."""
    png = cairosvg.svg2png(url=str(ICON), output_width=size, output_height=size)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def main() -> None:
    """Write the icons of the menus beside the SVG, and the PNG of the extension."""
    drawn(ICNS_SIZE).save(ICNS)
    drawn(256).save(ICO, sizes=ICO_SIZES)
    drawn(EXTENSION_SIZE).save(EXTENSION_ICON)
    for written in (ICNS, ICO, EXTENSION_ICON):
        print(f"{written}: {written.stat().st_size} bytes")


if __name__ == "__main__":
    main()
