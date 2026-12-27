"""Start the ish daemon as ``python -m ish.interfaces.daemon``."""

from ish.interfaces.daemon import main

# The service of the user runs this module. A person runs ``ish daemon``.
raise SystemExit(main(started_by="service"))
