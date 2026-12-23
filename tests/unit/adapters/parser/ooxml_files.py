"""Build small Office Open XML packages in memory, for the Office parser tests.

Each builder writes the parts a parser reads and nothing more, so a test
shows the XML it depends on.
"""

import io
import zipfile

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
SLIDES = "http://schemas.openxmlformats.org/presentationml/2006/main"
SHEETS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DIAGRAM = "http://schemas.openxmlformats.org/drawingml/2006/diagram"
RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
COMPAT = "http://schemas.openxmlformats.org/markup-compatibility/2006"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"

NAMESPACES = (
    f'xmlns:w="{WORD}" xmlns:a="{DRAWING}" xmlns:p="{SLIDES}" '
    f'xmlns:r="{RELS}" xmlns:mc="{COMPAT}" xmlns:dgm="{DIAGRAM}"'
)


def package(parts: dict[str, str | bytes]) -> bytes:
    """Return a zip file that holds *parts*."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def rels(*targets: tuple[str, str, str]) -> str:
    """Return a relationship part of (id, type, target) entries."""
    entries = "".join(
        f'<Relationship Id="{rel_id}" Type="{RELS}/{kind}" Target="{target}"/>'
        for rel_id, kind, target in targets
    )
    return f'<Relationships xmlns="{PACKAGE}">{entries}</Relationships>'


def main_rels(target: str) -> str:
    return rels(("rId1", "officeDocument", target))


def linked(data: bytes, part: str, *, to: str) -> bytes:
    """Return the package *data* with each relationship to *part* changed to *to*."""
    with zipfile.ZipFile(io.BytesIO(data)) as source:
        parts: dict[str, str | bytes] = {n: source.read(n) for n in source.namelist()}
    for name, content in parts.items():
        if name.endswith(".rels") and isinstance(content, bytes):
            parts[name] = content.replace(part.encode(), to.encode())
    return package(parts)


def docx(body: str, styles: str | None = None) -> bytes:
    """Return a Word document whose body holds *body*."""
    parts: dict[str, str | bytes] = {
        "_rels/.rels": main_rels("word/document.xml"),
        "word/document.xml": (
            f"<w:document {NAMESPACES}><w:body>{body}</w:body></w:document>"
        ),
    }
    if styles is not None:
        parts["word/_rels/document.xml.rels"] = rels(("rS", "styles", "styles.xml"))
        parts["word/styles.xml"] = f'<w:styles xmlns:w="{WORD}">{styles}</w:styles>'
    return package(parts)


def para(text: str, style: str | None = None) -> str:
    """Return a paragraph of one run, in *style* when one is named."""
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


def table(*rows: tuple[str, ...]) -> str:
    """Return a table of one paragraph a cell."""
    cells = ("".join(f"<w:tc>{para(cell)}</w:tc>" for cell in row) for row in rows)
    return "<w:tbl>" + "".join(f"<w:tr>{row}</w:tr>" for row in cells) + "</w:tbl>"


def style(style_id: str, name: str, extra: str = "") -> str:
    """Return a paragraph style."""
    return (
        f'<w:style w:type="paragraph" w:styleId="{style_id}">'
        f'<w:name w:val="{name}"/>{extra}</w:style>'
    )


HEADINGS = style("Heading1", "heading 1") + style("Heading2", "heading 2")


def pptx(
    slides: list[str],
    notes: dict[int, str] | None = None,
    diagrams: dict[int, str] | None = None,
) -> bytes:
    """Return a presentation of *slides*, each the shapes of one slide.

    *notes* and *diagrams* hold the shapes of the notes and the points of
    a SmartArt diagram, by slide number. A diagram is the relationship
    ``rD`` of its slide.
    """
    notes, diagrams = notes or {}, diagrams or {}
    ids = "".join(
        f'<p:sldId id="{255 + n}" r:id="rS{n}"/>' for n in range(1, len(slides) + 1)
    )
    parts: dict[str, str | bytes] = {
        "_rels/.rels": main_rels("ppt/presentation.xml"),
        "ppt/presentation.xml": (
            f"<p:presentation {NAMESPACES}><p:sldIdLst>{ids}</p:sldIdLst>"
            "</p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": rels(
            *(
                (f"rS{n}", "slide", f"slides/slide{n}.xml")
                for n in range(1, len(slides) + 1)
            )
        ),
    }
    for number, shapes in enumerate(slides, 1):
        parts[f"ppt/slides/slide{number}.xml"] = _slide(shapes)
        links = []
        if number in notes:
            links.append(("rN", "notesSlide", f"../notesSlides/notesSlide{number}.xml"))
            parts[f"ppt/notesSlides/notesSlide{number}.xml"] = _slide(
                notes[number], "notes"
            )
        if number in diagrams:
            links.append(("rD", "diagramData", f"../diagrams/data{number}.xml"))
            parts[f"ppt/diagrams/data{number}.xml"] = (
                f"<dgm:dataModel {NAMESPACES}><dgm:ptLst>{diagrams[number]}"
                "</dgm:ptLst></dgm:dataModel>"
            )
        if links:
            parts[f"ppt/slides/_rels/slide{number}.xml.rels"] = rels(*links)
    return package(parts)


def _slide(shapes: str, root: str = "sld") -> str:
    tree = f"<p:cSld><p:spTree>{shapes}</p:spTree></p:cSld>"
    return f"<p:{root} {NAMESPACES}>{tree}</p:{root}>"


def shape(*paragraphs: str, placeholder: str | None = None) -> str:
    """Return a shape of one run a paragraph, a placeholder when one is named."""
    if placeholder is None:
        props = "<p:nvPr/>"
    elif placeholder == "body":
        props = '<p:nvPr><p:ph idx="1"/></p:nvPr>'
    else:
        props = f'<p:nvPr><p:ph type="{placeholder}"/></p:nvPr>'
    text = "".join(f"<a:p><a:r><a:t>{p}</a:t></a:r></a:p>" for p in paragraphs)
    return f"<p:sp><p:nvSpPr>{props}</p:nvSpPr><p:txBody>{text}</p:txBody></p:sp>"


def slide_table(*rows: tuple[str, ...]) -> str:
    """Return a frame that holds a table of one paragraph a cell."""
    body = "".join(
        "<a:tr>"
        + "".join(
            f"<a:tc><a:txBody><a:p><a:r><a:t>{cell}</a:t></a:r></a:p></a:txBody></a:tc>"
            for cell in row
        )
        + "</a:tr>"
        for row in rows
    )
    return (
        "<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
        f"{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
    )


def xlsx(
    sheets: list[tuple[str, str]],
    shared: list[str] | None = None,
    kinds: dict[str, str] | None = None,
) -> bytes:
    """Return a workbook of (name, rows) sheets, rows the XML of its rows.

    *kinds* gives the relationship type of a sheet by name, ``worksheet``
    when it names none.
    """
    kinds = kinds or {}
    entries = "".join(
        f'<sheet name="{name}" sheetId="{n}" r:id="rW{n}"/>'
        for n, (name, _rows) in enumerate(sheets, 1)
    )
    links = [
        (f"rW{n}", kinds.get(name, "worksheet"), f"worksheets/sheet{n}.xml")
        for n, (name, _rows) in enumerate(sheets, 1)
    ]
    parts: dict[str, str | bytes] = {
        "_rels/.rels": main_rels("xl/workbook.xml"),
        "xl/workbook.xml": (
            f'<workbook xmlns="{SHEETS}" xmlns:r="{RELS}"><sheets>{entries}'
            "</sheets></workbook>"
        ),
    }
    if shared is not None:
        links.append(("rT", "sharedStrings", "sharedStrings.xml"))
        items = "".join(f"<si>{item}</si>" for item in shared)
        parts["xl/sharedStrings.xml"] = f'<sst xmlns="{SHEETS}">{items}</sst>'
    parts["xl/_rels/workbook.xml.rels"] = rels(*links)
    for n, (_name, rows) in enumerate(sheets, 1):
        parts[f"xl/worksheets/sheet{n}.xml"] = (
            f'<worksheet xmlns="{SHEETS}"><sheetData>{rows}</sheetData></worksheet>'
        )
    return package(parts)


def row(number: int, *cells: str) -> str:
    """Return a row whose cells are inline strings from column A."""
    columns = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return (
        f'<row r="{number}">'
        + "".join(
            f'<c r="{columns[i]}{number}" t="inlineStr"><is><t>{cell}</t></is></c>'
            for i, cell in enumerate(cells)
        )
        + "</row>"
    )
