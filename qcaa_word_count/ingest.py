"""Ingest: .docx -> Document.

Walks the document body element in order so that tables and paragraphs
keep their original positions. This is what makes the preview render
the document in the same order Word shows it, rather than dumping all
paragraphs first and all tables last.
"""
from __future__ import annotations

import os

import docx
from docx.oxml.ns import qn
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph

from .helpers import (
    cell_text,
    heading_level_from_style,
    make_spans_for_text,
    paragraph_is_list_item,
    paragraph_text,
    paragraph_text_boxes,
)
from .model import Block, BlockType, Document, Table


def ingest(path: str) -> Document:
    doc = docx.Document(path)
    document = Document(filename=os.path.basename(path))

    body = doc.element.body

    block_index = 0
    table_index = 0

    # Walk the body recursively. Word wraps body content in containers
    # that are not themselves paragraphs or tables — content controls
    # (w:sdt/w:sdtContent) around a TOC or a school template's
    # placeholders, and w:customXml. Iterating the body's direct
    # children skipped everything inside them, so a paragraph held by a
    # content control was neither counted nor shown.
    def walk(element) -> None:
        nonlocal block_index, table_index
        for child in element.iterchildren():
            if child.tag == qn("w:p"):
                block_index = _ingest_paragraph(
                    Paragraph(child, doc._body), document, block_index)
            elif child.tag == qn("w:tbl"):
                raw_table = DocxTable(child, doc._body)
                table = _ingest_table(raw_table, table_index, block_index)
                document.tables.append(table)
                table_index += 1
            elif child.tag in (qn("w:sdt"), qn("w:sdtContent"),
                               qn("w:customXml")):
                walk(child)

    walk(body)
    _count_drawings(doc, document)
    _scan_unread_content(doc, document)
    return document


def _scan_unread_content(doc, document: Document) -> None:
    """Record content that is present in the file but not counted.

    Silent omission is the worst failure mode for a word counter, so
    headers/footers, embedded (altChunk) content and ink are reported in
    the review page instead of disappearing.
    """
    def _scan(kind: str) -> int:
        total = 0
        try:
            for section in doc.sections:
                container = getattr(section, kind)
                # A linked header is the previous section's part; counting
                # it again would double-report the same words.
                if container.is_linked_to_previous:
                    continue
                total += _container_word_count(container)
        except Exception:  # noqa: BLE001 - damaged header must not kill run
            pass
        return total

    header_words = _scan("header")
    footer_words = _scan("footer")
    # First-page and odd/even headers are separate parts only when the
    # document actually enables them; scanning them unconditionally would
    # report text Word does not render.
    try:
        if any(s.different_first_page_header_footer for s in doc.sections):
            header_words += _scan("first_page_header")
            footer_words += _scan("first_page_footer")
        if doc.settings.odd_and_even_pages_header_footer:
            header_words += _scan("even_page_header")
            footer_words += _scan("even_page_footer")
    except Exception:  # noqa: BLE001
        pass
    if header_words:
        document.notices.append(
            f"{header_words} word(s) in headers were ignored "
            f"(QCAA counts the response body, not page furniture).")
    if footer_words:
        document.notices.append(
            f"{footer_words} word(s) in footers were ignored "
            f"(page numbers and running heads do not count).")

    body = doc.element.body
    alt_chunks = sum(1 for node in body.iter()
                     if node.tag == qn("w:altChunk"))
    if alt_chunks:
        document.notices.append(
            f"{alt_chunks} embedded (altChunk) block(s) were not read — "
            f"pasted HTML/RTF content has no text in this file format.")
    inks = sum(1 for node in body.iter()
               if isinstance(node.tag, str) and node.tag.endswith("}ink"))
    if inks:
        document.notices.append(
            f"{inks} ink annotation(s) were ignored (no textual content).")

    if document.drawings_with_text:
        # Drawing text (a:t) is extractable but deliberately not counted:
        # it is usually axis labels/raw data, and OCR/layout inference is
        # out of scope. Report it so nothing disappears silently.
        document.notices.append(
            f"{document.drawings_with_text} drawing(s) contain text that was "
            f"not extracted (figure/diagram text is not counted; treat these "
            f"as visual elements).")


def _container_word_count(container) -> int:
    """Words in a header/footer, paragraphs *and* tables.

    School templates often lay a school name and a page number out as a
    one-cell table; counting only paragraphs under-reported what was
    being ignored.
    """
    total = 0
    for paragraph in container.paragraphs:
        total += len(paragraph.text.split())
    for table in container.tables:
        for row in table.rows:
            for cell in row.cells:
                total += len(cell.text.split())
    return total


def _ingest_paragraph(para, document: Document, block_index: int) -> int:
    text, math_count = paragraph_text(para)
    if text.strip() or math_count:
        style_name = (para.style.name or "") if para.style else ""
        level = heading_level_from_style(style_name)
        if level:
            block_type = BlockType.HEADING
        elif paragraph_is_list_item(para):
            block_type = BlockType.LIST_ITEM
        else:
            block_type = BlockType.PARAGRAPH

        block = Block(
            block_type=block_type,
            block_index=block_index,
            style_name=style_name,
        )
        block.raw_text = text
        block.spans = make_spans_for_text(text, block_index=block_index)
        block.math_object_count = math_count
        document.blocks.append(block)
        block_index += 1

    for tb_text, tb_math in paragraph_text_boxes(para):
        if not tb_text.strip() and not tb_math:
            continue
        block = Block(
            block_type=BlockType.TEXT_BOX,
            block_index=block_index,
        )
        block.raw_text = tb_text
        block.spans = make_spans_for_text(tb_text, block_index=block_index)
        block.math_object_count = tb_math
        document.blocks.append(block)
        document.text_boxes.append(block)
        block_index += 1

    return block_index


def _ingest_table(raw_table, t_idx: int, position: int) -> Table:
    table = Table(table_index=t_idx, block_index=position)

    # Seen across the whole table, not per row: a vertically merged cell
    # hands back the origin <w:tc> on every spanned row, so per-row
    # deduplication counted "Merged Header" once per row.
    #
    # Identity, not id(): ``id()`` reuses addresses once the lxml proxy
    # for an earlier cell has been garbage collected, which also
    # *collapsed* unrelated cells.
    seen_tc: list = []

    # Table cell blocks get a synthetic index outside the body range.
    # The multiplier must exceed the largest possible row*100 + column
    # count, or row 10 of one table collides with row 0 of the next —
    # both got span id "101000:0", so clicking one word recoloured and
    # re-decided the other. 1000 rows x 1000 columns per table is far
    # beyond any real report.
    cell_index_base = 100_000 + t_idx * 1_000_000
    for r_idx, raw_row in enumerate(raw_table.rows):
        row_blocks = []
        for c_idx, raw_cell in enumerate(raw_row.cells):
            tc = raw_cell._tc
            synthetic_index = cell_index_base + r_idx * 1000 + c_idx

            if any(tc is seen for seen in seen_tc):
                cell_block = Block(
                    block_type=BlockType.TABLE_CELL,
                    block_index=synthetic_index,
                )
                cell_block.raw_text = ""
                cell_block.spans = []
                cell_block.math_object_count = 0
                row_blocks.append(cell_block)
                continue
            seen_tc.append(tc)

            text, math_count = cell_text(raw_cell)
            cell_block = Block(
                block_type=BlockType.TABLE_CELL,
                block_index=synthetic_index,
            )
            cell_block.raw_text = text
            cell_block.spans = make_spans_for_text(text, block_index=synthetic_index)
            cell_block.math_object_count = math_count
            row_blocks.append(cell_block)
        table.rows.append(row_blocks)

    table.header_row_index = _detect_header_row(raw_table)
    return table


def _detect_header_row(raw_table) -> int:
    try:
        for r_idx, row in enumerate(raw_table.rows):
            trPr = row._tr.find(qn("w:trPr"))
            if trPr is not None:
                if trPr.find(qn("w:tblHeader")) is not None:
                    return r_idx
    except Exception:
        pass
    return 0


def _count_drawings(doc, document: Document) -> None:
    for node in doc.element.body.iter():
        if node.tag == qn("w:drawing"):
            document.drawings += 1
            for inner in node.iter():
                if inner.tag == qn("a:t") and (inner.text or "").strip():
                    document.drawings_with_text += 1
                    break