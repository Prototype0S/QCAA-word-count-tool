"""Extract a stated word count from the title page, if present."""
from __future__ import annotations

import re

from .model import Document, Region

# "1180", "1,180", "1 180" (a spaced thousands separator is common on
# cover pages and used to be read as just "1").
_COUNT_NUMBER = r"(?:\d{1,3}(?:[,\u00a0 ]\d{3})+|\d[\d,]*)"

_STATED_COUNT_PATTERNS = [
    # The separator is optional: a cover laid out as a table often reads
    # "Word Count" | "1180" with no colon anywhere. A parenthetical is
    # allowed too — "Word count (excluding references): 1180".
    re.compile(
        rf"word\s*count\s*(?:\([^)]*\))?\s*[:\-\u2013\u2014]?\s*({_COUNT_NUMBER})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"word\s*length\s*(?:\([^)]*\))?\s*[:\-\u2013\u2014]?\s*({_COUNT_NUMBER})",
        re.IGNORECASE,
    ),
    # Loose fallback: "1,180 words". Only trusted on short lines, so a
    # note like "Answer all questions (1200 words total)" cannot be
    # mistaken for the author's stated count.
    re.compile(rf"\b({_COUNT_NUMBER})\s*words?\b", re.IGNORECASE),
]

# A stated-count line is short. Anything longer is prose that mentions a
# word limit.
_MAX_LOOSE_WORDS = 8


def looks_like_stated_line(text: str) -> bool:
    """True if the line states a word count, whatever style it uses."""
    return any(p.search(text) for p in _STATED_COUNT_PATTERNS)


def _value(match: re.Match) -> int | None:
    digits = match.group(1)
    if not digits:
        return None
    try:
        return int(re.sub(r"[,\u00a0 ]", "", digits))
    except ValueError:
        return None


def _match(text: str) -> int | None:
    loose_value: int | None = None
    for idx, pattern in enumerate(_STATED_COUNT_PATTERNS):
        m = pattern.search(text)
        if not m:
            continue
        value = _value(m)
        if value is None:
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
    Heading-styled lines count too: many covers style "Word Count: 1180"
    as a heading, and skipping headings hid the number.
    """
    for block in document.blocks:
        if block.region != Region.TITLE_PAGE:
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
