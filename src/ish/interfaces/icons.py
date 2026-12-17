"""The icons of ish, which the window and the launcher of a menu show.

``scripts/render_icons.py`` renders the ``.icns`` and the ``.ico`` from
the SVG.
"""

from pathlib import Path

ASSETS = Path(__file__).parent / "assets"
ICON = ASSETS / "ish-dark.svg"
ICNS = ASSETS / "ish.icns"
ICO = ASSETS / "ish.ico"
