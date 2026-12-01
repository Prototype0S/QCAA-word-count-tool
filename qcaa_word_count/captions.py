"""Caption detection.

The QCAA rule: captions and visual elements of written genres are
excluded. But a prose sentence that merely names a figure ("Figure 3
shows...") is not a caption; it's body text.

The right rule is: a caption is a *short standalone block* that leads
with a figure/table label. It's not a caption if the label is
followed by a verb that turns the sentence into a continuation.
"""
from __future__ import annotations

import re

from .model import Block, BlockType, Decision, DecisionRecord, Document, Region

# A caption MUST start with a label. This is the strongest signal.
# "Table 2-3" / "Figure 4.1" are one label; the separator after it must
# be a colon or a dash with spacing, not the hyphen inside the number.
CAPTION_LABEL_RE = re.compile(
    r"^\s*(?:figure|fig\.?|table|tbl\.?|chart|graph|diagram|image|"
    r"photo|map|exhibit|plate)\s*[\dIVXivx]+(?:[.\-\u2013][\d]+)?[a-z]?\b",
    re.IGNORECASE,
)

SOURCE_RE = re.compile(
    r"^\s*source\s*[:.\u2013\u2014\-]\s*\S",
    re.IGNORECASE,
)

_BYLINE_LEAD_RE = re.compile(
    r"^\s*(?:by|words by|written by|illustration by|illustrated by|"
    r"photo by|images? by)\s+(\S+)",
    re.IGNORECASE,
)

# A by-line is one line: "By Edward Carroll". The old pattern matched any
# sentence starting with "By ", so "By 2020, the project was complete."
# and "By comparing the two designs…" were excluded as by-lines.
_BYLINE_STOP_RE = re.compile(r"^(?:19|20)\d{2}\b|^\d|^[a-z]+ing\b",
                             re.IGNORECASE)
_MAX_BYLINE_WORDS = 8

# Continuation verbs that turn "Figure 3 shows..." into prose.
# These only count when they appear *immediately after* the label,
# before any colon or em-dash that would separate label from body.
_CONTINUATION_VERBS = (
    "shows", "illustrates", "indicates", "demonstrates", "depicts",
    "compares", "summarises", "summarizes", "presents", "outlines",
    "explains", "details", "sets out",
)


def _is_byline(text: str) -> bool:
    """True for "By Edward Carroll", false for prose starting with "By".

    A by-line is short and the word after "by" is a name: capitalised,
    not a year, not a gerund ("By comparing the two designs…").
    """
    if len(text.split()) > _MAX_BYLINE_WORDS:
        return False
    match = _BYLINE_LEAD_RE.match(text)
    if not match:
        return False
    first = match.group(1)
    if _BYLINE_STOP_RE.match(first):
        return False
    return bool(first[:1].isupper() or first[:1] in "\"'(")


def looks_like_caption(block: Block) -> tuple[bool, str]:
    """Return (is_caption, kind).

    kind is 'caption', 'source', 'by-line', or ''.
    """
    text = block.text.strip()
    if not text:
        return False, ""

    # Word's own "Caption" style is definitive
    if block.style_name and block.style_name.lower().startswith("caption"):
        return True, "caption"

    # Source and by-line are separate
    if SOURCE_RE.match(text):
        return True, "source"
    if _is_byline(text):
        return True, "by-line"

    # Must lead with a caption label
    label_match = CAPTION_LABEL_RE.match(text)
    if not label_match:
        return False, ""

    rest = text[label_match.end():]

    # A real separator is a colon or a dash with whitespace after it
    # ("Figure 3: ..." / "Figure 3 – ..."). A bare hyphen is the one
    # inside a label ("Table 2-3"), so it does not count as a separator.
    sep_match = re.match(r"\s*(?::|[\u2013\u2014])\s*\S", rest)
    if sep_match:
        # A caption is one line, not a paragraph — a 40-word block that
        # merely starts with "Table 2:" is prose.
        if len(text.split()) > 25:
            return False, ""
        return True, "caption"

    # No separator — check for prose continuation ("Table 2 contains the
    # results of the experiment.", "Table 2-3 shows the results.").
    rest_words = rest.lower().split()[:3]
    if any(w.rstrip(",.;:") in _CONTINUATION_VERBS for w in rest_words):
        return False, ""

    # A lowercase word straight after the label, in a sentence that ends
    # like a sentence, is prose rather than a title-like caption.
    first_word = rest.strip().split(" ")[0] if rest.strip() else ""
    if first_word[:1].islower() and text.rstrip().endswith((".", "!", "?")):
        return False, ""

    # No separator, no continuation verb — but it must still be short to
    # count as a caption (a caption is one line, not a paragraph)
    if len(text.split()) > 25:
        return False, ""

    return True, "caption"


def detect_captions(document: Document) -> None:
    """Mark probable captions with an UNDECIDED region record.

    The interactive resolver then prompts the user to accept or reject
    each one. Nothing is auto-excluded here.
    """
    for block in document.blocks:
        if block.region_record.decision == Decision.EXCLUDE:
            continue
        if block.region in (Region.TITLE_PAGE, Region.CONTENTS,
                            Region.ABSTRACT, Region.REFERENCES):
            continue
        if block.block_type in (BlockType.HEADING, BlockType.TEXT_BOX):
            continue

        is_cap, kind = looks_like_caption(block)
        if is_cap:
            block.is_visual = True
            block.region_record = DecisionRecord(
                decision=Decision.UNDECIDED,
                rule_id=f"R-{kind.upper().replace('-', '_')}",
                confidence=0.6,
                reason=f"Possible {kind}: QCAA treats visual elements as excluded",
                source="auto",
            )