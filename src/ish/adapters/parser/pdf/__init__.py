"""PDF: sections from the outline, and tables through docling.

``parser.py`` holds the parser. ``_text.py`` reads a PDF with pypdfium2,
``_docling.py`` reads the document docling made of it, and ``_blocks.py``
turns either into chunks. ``_convert.py`` runs docling in the child
process of ``_child.py``, and ``_kept.py`` keeps what it made.
"""

from ish.adapters.parser.pdf.parser import PDF_PARSERS, PdfParser

__all__ = ["PDF_PARSERS", "PdfParser"]
