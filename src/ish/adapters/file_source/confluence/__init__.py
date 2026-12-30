"""A tree of pages of a Confluence wiki, read over its REST API.

``source.py`` lists and reads the tree. ``_address.py`` reads its address,
``_paths.py`` gives each page a path, and ``_listing.py`` lists every page or
fails. ``_api.py`` sends a request with the token that git keeps, and reads
the fields of an answer. ``_storage.py`` turns the storage format of one page
into Markdown.
"""

from ish.adapters.file_source.confluence.source import ConfluenceSource

__all__ = ["ConfluenceSource"]
