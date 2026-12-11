"""Render the icon of ish for the menus of macOS and Windows, from its SVG.

The SVG in ``src/ish/interfaces/gui/assets`` is the source. A Linux menu
reads it as it is. macOS reads an ``.icns`` and Windows an ``.ico``, and
neither system can draw an SVG for a menu, so the package ships both,
rendered here. Change the SVG, then run this again:

    uvx --with cairosvg --with pillow python scripts/render_icons.py

cairosvg draws the SVG and Pillow writes both files. Neither is a
dependency of ish.
"""

import io
from pathlib import Path

import cairosvg
from PIL import Image

ASSETS = Path(__file__).resolve().parent.parent / "src/ish/interfaces/gui/assets"
SOURCE = ASSETS / "ish-dark.svg"

# The sizes each system picks from, largest first.
ICNS_SIZE = 1024
ICO_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]


def drawn(size: int) -> Image.Image:
    """Return the SVG drawn at *size* pixels square."""
    png = cairosvg.svg2png(url=str(SOURCE), output_width=size, output_height=size)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def main() -> None:
    """Write ``ish.icns`` and ``ish.ico`` beside the SVG."""
    drawn(ICNS_SIZE).save(ASSETS / "ish.icns")
    drawn(256).save(ASSETS / "ish.ico", sizes=ICO_SIZES)
    for name in ("ish.icns", "ish.ico"):
        print(f"{ASSETS / name}: {(ASSETS / name).stat().st_size} bytes")


if __name__ == "__main__":
    main()
