"""Write a docling document as plain data, in the shape ``export_to_dict()`` gives.

The tests read documents built here in place of a conversion, so no
test needs docling, torch, or a model.
"""

from collections.abc import Sequence
from typing import Any


class Document:
    """Build a docling document item by item, in reading order."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {
            "schema_name": "DoclingDocument",
            "body": {"self_ref": "#/body", "children": []},
            "furniture": {"self_ref": "#/furniture", "children": []},
            "groups": [],
            "texts": [],
            "tables": [],
            "pictures": [],
        }

    def _add(self, kind: str, item: dict[str, Any], parent: dict[str, Any] | None):
        items = self.data[kind]
        ref = {"$ref": f"#/{kind}/{len(items)}"}
        item.setdefault("children", [])
        items.append(item)
        (parent if parent is not None else self.data["body"])["children"].append(ref)
        return item

    def text(
        self,
        text: str,
        page: int = 1,
        label: str = "text",
        parent: dict[str, Any] | None = None,
        layer: str = "body",
    ) -> dict[str, Any]:
        """Add a text item with *label* on *page*."""
        item = {
            "label": label,
            "text": text,
            "content_layer": layer,
            "prov": [{"page_no": page}],
        }
        return self._add("texts", item, parent)

    def heading(self, text: str, page: int = 1) -> dict[str, Any]:
        """Add a heading, as docling labels one."""
        return self.text(text, page, label="section_header")

    def group(self, label: str = "list") -> dict[str, Any]:
        """Add a group, which holds the items added under it."""
        return self._add("groups", {"label": label}, None)

    def table(
        self,
        rows: Sequence[Sequence[str]],
        pages: Sequence[int] = (1,),
        label: str = "table",
        spans: Sequence[tuple[int, int, int, int, str]] = (),
    ) -> dict[str, Any]:
        """Add a table of *rows*, and cells that span *(row, end, col, end, text)*."""
        cells = [
            {
                "text": text,
                "start_row_offset_idx": r,
                "end_row_offset_idx": r + 1,
                "start_col_offset_idx": c,
                "end_col_offset_idx": c + 1,
            }
            for r, row in enumerate(rows)
            for c, text in enumerate(row)
        ]
        cells += [
            {
                "text": text,
                "start_row_offset_idx": r0,
                "end_row_offset_idx": r1,
                "start_col_offset_idx": c0,
                "end_col_offset_idx": c1,
            }
            for r0, r1, c0, c1, text in spans
        ]
        cols = max((len(row) for row in rows), default=0)
        cols = max([cols, *(c1 for _r0, _r1, _c0, c1, _t in spans)])
        item = {
            "label": label,
            "content_layer": "body",
            "prov": [{"page_no": page} for page in pages],
            "captions": [],
            "data": {"num_rows": len(rows), "num_cols": cols, "table_cells": cells},
        }
        return self._add("tables", item, None)

    def caption(self, owner: dict[str, Any], text: str, listed: bool = True) -> None:
        """Add a caption under *owner*, and name it in its captions when *listed*."""
        self.text(text, label="caption", parent=owner)
        if listed:
            owner.setdefault("captions", []).append(owner["children"][-1])

    def picture(self) -> dict[str, Any]:
        """Add a picture, whose texts are added under it."""
        return self._add(
            "pictures", {"label": "picture", "content_layer": "body"}, None
        )
