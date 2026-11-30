"""Extract a stated word count from the title page, if present."""
from __future__ import annotations

import re

from .model import BlockType, Document, Region

_STATED_COUNT_PATTERNS = [
    # The separator is optional: a cover laid out as a table often reads
    # "Word Count" | "1180" with no colon anywhere.
    re.compile(r"word\s*count\s*[:\-\u2013\u2014]?\s*(\d[\d,]*)", re.IGNORECASE),
    re.compile(r"word\s*length\s*[:\-\u2013\u2014]?\s*(\d[\d,]*)", re.IGNORECASE),
    # Loose fallback: "1,180 words". Only trusted on short lines, so a
    # note like "Answer all questions (1200 words total)" cannot be
    # mistaken for the author's stated count.
    re.compile(r"\b(\d[\d,]*)\s*words?\b", re.IGNORECASE),
]

# A stated-count line is short. Anything longer is prose that mentions a
# word limit.
_MAX_LOOSE_WORDS = 8


def _match(text: str) -> int | None:
    loose_value: int | None = None
    for idx, pattern in enumerate(_STATED_COUNT_PATTERNS):
        m = pattern.search(text)
        if not m:
            continue
        try:
            value = int(m.group(1).replace(",", ""))
        except ValueError:
            continue
        if idx < 2:
            return value
        loose_value = value
    if loose_value is not None and len(text.split()) <= _MAX_LOOSE_WORDS:
        return loose_value
    return None


def extract_stated_count(document: Document) -> int | None:
    """Return the number the title page claims, or None.

    Reads title-page *text* and title-page *tables* — cover pages are
    often laid out as a table, and a count there was previously invisible.
    """
    for block in document.blocks:
        if block.region != Region.TITLE_PAGE:
            continue
        if block.block_type == BlockType.HEADING:
            continue
        value = _match(block.text)
        if value is not None:
            return value

    for table in document.tables:
        if table.region != Region.TITLE_PAGE:
            continue
        # Label and value are often in separate cells ("Word Count" |
        # "1180"), so check each row's text as well as each cell.
        for row in table.rows:
            cells = [cell.text for cell in row if cell.text.strip()]
            if len(cells) > 1:
                value = _match(" ".join(cells))
                if value is not None:
                    return value
            for cell in row:
                value = _match(cell.text)
                if value is not None:
                    return value

    return None
