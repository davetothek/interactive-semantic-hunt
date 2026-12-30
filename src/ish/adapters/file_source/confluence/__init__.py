"""A tree of pages of a Confluence wiki, read over its REST API.

``source.py`` lists and reads the tree. ``_address.py`` reads its address, and
``_api.py`` sends a request with the token that git keeps, and reads the fields
of an answer. ``_listing.py`` lists every page or fails, ``_pages.py`` holds the
pages by number, and ``_paths.py`` gives each one a path. ``_storage.py`` turns
the storage format of one page into Markdown, and ``_limits.py`` bounds what ish
reads.

Two files on the disk also decide what a listing gives. ``_kept.py`` keeps the
list from one refresh to the next, and ``_failed.py`` keeps the pages that gave
no text. Both use ``_own_file.py``.
"""

from ish.adapters.file_source.confluence.source import ConfluenceSource

__all__ = ["ConfluenceSource"]
