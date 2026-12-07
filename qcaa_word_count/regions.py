"""Structure detection: assign a Region to each block and table."""
from __future__ import annotations

import re

from .helpers import heading_level_from_style
from .model import Block, BlockType, Decision, DecisionRecord, Document, Region
from .stated import looks_like_stated_line

SECTION_TRIGGERS = {
    "contents": "contents",
    "table of contents": "contents",
    "list of figures": "contents",
    "list of tables": "contents",
    "abstract": "abstract",
    "bibliography": "references",
    "reference list": "references",
    "references": "references",
    "list of references": "references",
    "works cited": "references",
    "appendix": "appendix",
    "appendices": "appendix",
    "annex": "appendix",
    "annexure": "appendix",
    "attachment": "appendix",
}

# "Appendix A: Raw Data", "Annex 2", "Attachment B" — the exact-match
# triggers above only cover the bare heading word, so a lettered
# appendix was invisible to region detection and its content counted.
_APPENDIX_HEADING_RE = re.compile(
    r"^(?:appendix|appendices|annex|annexes|annexure|annexures|"
    r"attachment|attachments)\b",
    re.IGNORECASE,
)

# Headings that start the body even when they are the first heading in
# the document (see the title-page window below).
_BODY_START_HEADINGS = frozenset({
    "introduction", "aim", "aims", "hypothesis", "rationale", "background",
    "method", "methods", "methodology", "procedure", "materials",
    "results", "analysis", "analysis of data", "discussion", "evaluation",
    "conclusion", "conclusions", "summary", "recommendations",
    "literature review", "investigation", "design", "testing",
})


def _is_cover_line(text: str) -> bool:
    """True if ``text`` reads like part of a title page.

    Author, date, subtitle, school — short, no sentence-ending
    punctuation — or a stated word-count line.
    """
    t = text.strip()
    if not t:
        return False
    if looks_like_stated_line(t):
        return True
    return len(t.split()) <= 12 and not t.rstrip().endswith(('.', '!', '?', ':'))


def _next_content_block(blocks, idx: int):
    for j in range(idx + 1, len(blocks)):
        if blocks[j].text.strip():
            return blocks[j]
    return None


# "6. References", "7. Appendix A: Raw Data", "IV. Method" — students
# number their headings, and the number stopped the exact-match trigger
# from firing, so the whole reference list or appendix was counted.
_HEADING_NUMBER_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*|[IVXLC]+|[ivxlc]+)[.)]?\s+"
)


def _normalise_heading(text: str) -> str:
    """Lower-case a heading, dropping numbering, parentheticals and punctuation.

    "References (APA 7)" -> "references";  "6. References" -> "references";
    "Appendix A: Raw Data" -> "appendix a raw data".
    """
    t = re.sub(r"\s*\([^)]*\)", "", text).strip().lower()
    t = _HEADING_NUMBER_RE.sub("", t)
    t = t.rstrip(":.-–— ")
    return re.sub(r"\s+", " ", t)


def _region_for_heading(text: str) -> Region | None:
    key = _normalise_heading(text)
    if not key:
        return None
    if key in SECTION_TRIGGERS:
        return Region(SECTION_TRIGGERS[key])
    if _APPENDIX_HEADING_RE.match(key):
        return Region.APPENDIX
    return None


def detect_regions(document: Document) -> None:
    """Assign a Region to each block.

    The opening window is TITLE_PAGE until the first prose block. Three
    safeguards prevent a title-page line from being promoted to BODY:

      1. A block containing a stated word count ("Word count: 797")
         is always TITLE_PAGE.
      2. A short block (<= 12 words) with no sentence-ending punctuation
         (author name, subtitle, date) is always TITLE_PAGE.
      3. The one-block lookahead (used to catch short opening prose) only
         fires when neither of the above match.

    Without (1) and (2), a title page like::

        Hour Maker
        A Business Pitch
        Edward Carroll
        Word count: 797

    had its last line promoted to BODY because the *next* block was
    prose. That both miscounted ~2 words and hid the stated count from
    extract_stated_count (which only scans TITLE_PAGE).
    """
    current_region = Region.BODY
    current_level: int | None = None
    in_title_page = True

    prose_flags = [_looks_like_body_prose(b.text) for b in document.blocks]

    # A title styled as a Heading used to close the cover window at once,
    # leaving the author / teacher / "Word Count" lines to be counted as
    # body (and hiding the stated count, which is read from TITLE_PAGE).
    # Treat the *first* content heading as the document title when the
    # document also has a heading that starts the body ("Introduction",
    # "Rationale", "References"...). Without such a heading the first one
    # is the body's own heading, as before.
    first_content = next(
        (i for i, b in enumerate(document.blocks) if b.text.strip()), None,
    )
    has_body_heading = any(
        i != first_content
        and b.block_type == BlockType.HEADING
        and (_region_for_heading(b.text) is not None
             or _normalise_heading(b.text) in _BODY_START_HEADINGS)
        for i, b in enumerate(document.blocks)
    )

    for idx, block in enumerate(document.blocks):
        text = block.text.strip()

        # --- Opening title-page window ---------------------------------
        if in_title_page:
            # A stated count is always a cover line, whatever style it
            # uses — "Word Count: 1180" is often styled as a heading.
            if looks_like_stated_line(text):
                block.region = Region.TITLE_PAGE
                continue
            if block.block_type == BlockType.HEADING:
                key = _normalise_heading(text)
                starts_body = (
                    _region_for_heading(text) is not None
                    or key in _BODY_START_HEADINGS
                )
                # The next block must still look like a cover line. A real
                # cover continues with an author / date / word-count line;
                # a numbered body heading ("3. Building the Solution") is
                # followed by prose, and promoting it to the title page
                # silently dropped those words.
                next_block = _next_content_block(document.blocks, idx)
                if (not starts_body and idx == first_content
                        and has_body_heading
                        and next_block is not None
                        and _is_cover_line(next_block.text)):
                    # Document title: part of the cover, keep the window open.
                    block.region = Region.TITLE_PAGE
                    continue
                in_title_page = False
            elif prose_flags[idx]:
                in_title_page = False
                block.region = Region.BODY
                current_region = Region.BODY
                continue
            else:
                # (1) Stated word-count line is always title page.
                if looks_like_stated_line(text):
                    block.region = Region.TITLE_PAGE
                    continue

                # (2) Short block without sentence-ending punctuation
                #     is a title-page line (author, subtitle, date).
                words = len(text.split())
                ends_with_sentence_punct = text.rstrip().endswith(
                    ('.', '!', '?', ':')
                )
                if words <= 12 and not ends_with_sentence_punct:
                    block.region = Region.TITLE_PAGE
                    continue

                # (3) Lookahead: block followed by prose is probably
                #     the opening sentence of the body.
                next_is_prose = (
                    idx + 1 < len(document.blocks)
                    and document.blocks[idx + 1].block_type != BlockType.HEADING
                    and prose_flags[idx + 1]
                )
                if next_is_prose and any(c.isalpha() for c in text):
                    in_title_page = False
                    block.region = Region.BODY
                    current_region = Region.BODY
                    continue
                block.region = Region.TITLE_PAGE
                continue

        # --- Section heading handling ----------------------------------
        if block.block_type == BlockType.HEADING:
            level = heading_level_from_style(block.style_name) or 1
            heading_region = _region_for_heading(text)
            if heading_region is not None:
                # A recognised heading *inside* an appendix at a deeper
                # level is an appendix subsection ("Appendix A" H1, then
                # "References" H2). Resetting to REFERENCES there
                # stranded the rest of the appendix: those blocks were
                # excluded and no longer offered in the appendix prompt.
                if (current_region == Region.APPENDIX
                        and current_level is not None
                        and level > current_level):
                    block.region = Region.APPENDIX
                else:
                    current_region = heading_region
                    current_level = level
            elif current_region not in (Region.BODY, Region.TITLE_PAGE):
                if current_level is not None and level <= current_level:
                    current_region = Region.BODY
                    current_level = None
            block.region = current_region
        else:
            # A section title typed as bold body text ("Contents",
            # "References") is a section start too. Only an exact,
            # very short match counts, so a sentence that merely
            # mentions references stays body text.
            short = len(text.split()) <= 5
            key = _normalise_heading(text)
            typed_region = _region_for_heading(text) if short else None
            if typed_region is not None:
                current_region = typed_region
                current_level = 1
            elif (short and key in _BODY_START_HEADINGS
                    and current_region not in (Region.BODY, Region.TITLE_PAGE)):
                # "Introduction" as bold text closes a contents/
                # references/appendix section just as a heading would.
                current_region = Region.BODY
                current_level = None
            block.region = current_region

    _rescue_untitled_document(document)
    _detect_trailing_references(document)


def _rescue_untitled_document(document: Document) -> None:
    """Safety valve: never let the title-page window swallow everything.

    The opening window closes on the first prose block (two sentences, or
    one sentence of 15+ words) or the first Heading-style paragraph. A
    document whose body opens with short paragraphs and uses no Heading
    styles — common when text is pasted from Google Docs — trips none of
    those, so every block stayed TITLE_PAGE and the tool reported a
    0-word response.

    If *all* non-empty blocks are TITLE_PAGE and there is no stated
    word-count line (which is the signature of a real cover page), treat
    the content as body. A genuine cover page normally states a word
    count, and one that doesn't is far rarer than a short body opening.
    """
    nonempty = [b for b in document.blocks if b.text.strip()]
    if not nonempty:
        return
    if any(b.region != Region.TITLE_PAGE for b in nonempty):
        return
    if any(looks_like_stated_line(b.text) for b in nonempty):
        return
    # Record that a real cover page may have been promoted, so the
    # pipeline can say so instead of silently counting a cover.
    setattr(document, "_title_page_promoted", True)
    for block in nonempty:
        block.region = Region.BODY


def assign_table_regions(document: Document) -> None:
    """Assign each table the region of the most recent preceding block.

    Must be called *after* ``detect_regions`` and *after* block regions
    have been finalised. Replaces the earlier block-index comparison in
    count.py, which relied on the accidental ordering of synthetic
    table-cell indices.
    """
    items: list[tuple[int, int, str, object]] = []
    for b in document.blocks:
        items.append((b.block_index, 1, "block", b))
    for t in document.tables:
        items.append((t.block_index, 0, "table", t))
    items.sort(key=lambda x: (x[0], x[1]))

    current_region = Region.BODY
    # A cover laid out as a table before any paragraph: nothing precedes
    # it, so seeding BODY made its cells countable and hid the stated
    # count. A table that states a word count is a cover table.
    if items and items[0][2] == "table":
        first_table = items[0][3]
        if any(looks_like_stated_line(cell.text)
               for row in first_table.rows for cell in row):
            current_region = Region.TITLE_PAGE

    for _, _, kind, obj in items:
        if kind == "block":
            current_region = obj.region  # type: ignore[union-attr]
        else:
            obj.region = current_region  # type: ignore[union-attr]


_SENTENCE_END_RE = re.compile(r"[.!?](?:\s|$)")


def _looks_like_body_prose(text: str) -> bool:
    """A block is prose if it has two or more sentence endings, or one
    sentence ending and at least 15 words. Used to end the title-page
    window early when a document uses bold body paragraphs as pseudo-
    headings.
    """
    t = text.strip()
    if not t:
        return False
    if looks_like_stated_line(t):
        return False   # "Word count: 1500" is a title-page line
    sentences = len(_SENTENCE_END_RE.findall(t))
    words = len(t.split())
    if sentences >= 2:
        return True
    if sentences >= 1 and words >= 15:
        return True
    return False


_APA_AUTHOR_START_RE = re.compile(
    r"^\s*[A-Z][A-Za-z'’\-]+(?:\s*,\s*[A-Z]\.?)+\s*\(\s*(?:19|20)\d{2}[a-z]?\s*\)",
)

_REFERENCE_AUTHOR_YEAR_RE = re.compile(
    r"^\s*[A-Z][A-Za-z'’\-]+"
    r"(?:\s*,\s*[A-Z]\.?)?"
    r"(?:\s*,?\s*(?:&|and)\s+[A-Z][A-Za-z'’\-]+"
    r"(?:\s*,\s*[A-Z]\.?)?)?"
    # Organisation names interleave lowercase connectors, e.g.
    # "Australian Bureau of Statistics (2026)."
    r"(?:\s+(?:[A-Z][A-Za-z'’\-]+|of|the|and|for|in|on|at|to|de|van|von)){0,6}"
    r"\s*\(\s*(?:19|20)\d{2}[a-z]?\s*\)\s*\."
)

_URL_LIKE_RE = re.compile(
    r"(?:https?://|www\.|<https?://|doi\.org/|doi:\s*10\.)"
    r"|\.(?:org|com|edu|gov|net|ac\.uk|edu\.au)\b",
    re.IGNORECASE,
)

_URL_START_RE = re.compile(r"https?://|www\.", re.IGNORECASE)

# Sentence ends for reference detection: a full stop only counts when it
# is followed by a capitalised sentence or the end of the block. Messy
# entries like "Australian Bureau of Statistics. . (2026)." contain stray
# periods that would otherwise inflate the count and demote a reference
# to prose.
_REF_SENTENCE_RE = re.compile(r"[.!?](?=\s+[A-Z]|\s*$)")

_REFERENCE_HINT_RE = re.compile(
    r"\b(?:Retrieved|Accessed|Available\s+(?:at|from)|Published|"
    r"Press|Journal|Vol\.?|Vols?\.?|Ed\.?|Eds?\.?|Trans\.?|"
    r"doi|ISBN|ISSN|Reprinted|Revised)\b"
    r"|https?://|www\.|doi\.org/",
    re.IGNORECASE,
)


def _looks_like_reference(text: str) -> bool:
    """Decide whether a block is a reference-list entry.

    Principle: when in doubt, treat as a reference. A missed reference
    entry costs 30-80 words; a wrongly-excluded prose paragraph costs
    maybe 20. Bias toward exclusion.
    """
    text = text.strip()
    if not text:
        return False

    # --- URL present -------------------------------------------------
    if _URL_LIKE_RE.search(text):
        url_starts = len(_URL_START_RE.findall(text))
        sentences = len(_REF_SENTENCE_RE.findall(text))
        if url_starts >= 2:
            return True
        # A reference entry with a URL is a line or two, not a paragraph
        # of running prose that happens to cite a link.
        if sentences <= 3:
            return True
        return False

    # --- No URL: rely on author/year patterns ------------------------
    if _APA_AUTHOR_START_RE.match(text):
        return True
    if _REFERENCE_AUTHOR_YEAR_RE.match(text):
        return True

    has_year = bool(re.search(r"\(\s*(?:19|20)\d{2}[a-z]?\s*\)", text))
    has_hint = bool(_REFERENCE_HINT_RE.search(text))
    if has_year and has_hint:
        if len(_SENTENCE_END_RE.findall(text)) > 4:
            return False
        return True

    return False


def _is_strong_reference(text: str) -> bool:
    """Is this block unmistakably a reference-list entry?

    The trailing-reference walk tolerates "looks a bit like a reference"
    for *some* blocks in a run, but a run made only of weak matches (body
    paragraphs that happen to quote a URL) must not be excluded.
    """
    text = text.strip()
    if not text:
        return False
    if _APA_AUTHOR_START_RE.match(text) or _REFERENCE_AUTHOR_YEAR_RE.match(text):
        return True
    if re.search(
        r"retrieved|accessed|available\s+(?:at|from)|doi|isbn|issn|"
        r"reprinted|revised",
        text, re.IGNORECASE,
    ):
        return True
    # "Page title. Site. https://…" — a short link line, not prose. A
    # sentence that happens to quote a link ("I printed the gear from
    # https://…") is longer and starts like prose.
    if not _URL_LIKE_RE.search(text):
        return False
    if len(text.split()) > 8:
        return False
    return not re.match(r"(?:I|We|My|Our|It|This|That|They)\b", text)


def _is_strong_single_reference(text: str) -> bool:
    """A single trailing block that is unmistakably a reference entry.

    The multi-entry walk tolerates weaker matches (a short URL line);
    a one-entry list must look like an APA entry or carry a retrieval/
    identifier hint, otherwise a prose sentence would be swallowed.
    """
    text = text.strip()
    if not text:
        return False
    if _APA_AUTHOR_START_RE.match(text) or _REFERENCE_AUTHOR_YEAR_RE.match(text):
        return True
    return bool(re.search(
        r"retrieved|accessed|available\s+(?:at|from)|doi|isbn|issn|"
        r"reprinted|revised",
        text, re.IGNORECASE,
    ))


def _detect_trailing_references(document: Document) -> None:
    """Mark consecutive reference-like blocks at the end of the body.

    Walks backwards and stops at the first non-reference once it has
    started, so a 40-entry reference list is caught in full. A single
    trailing entry is marked only when it is unmistakably a reference
    (an APA author-year entry or a retrieval/identifier line).
    """
    body_blocks = [b for b in document.blocks if b.region == Region.BODY]
    if not body_blocks:
        return

    marked: list[Block] = []
    for block in reversed(body_blocks):
        text = block.text.strip()
        if not text:
            continue
        if block.block_type == BlockType.HEADING:
            if marked:
                break
            continue
        if _looks_like_reference(text):
            marked.append(block)
        elif marked:
            break

    if not marked:
        return
    if len(marked) == 1:
        if not _is_strong_single_reference(marked[0].text):
            return
    # Two body paragraphs that merely mention a link are not a reference
    # list. At least one entry must look like a real citation.
    elif not any(_is_strong_reference(b.text) for b in marked):
        return

    for block in marked:
        block.region = Region.REFERENCES


def apply_regional_decisions(document: Document) -> None:
    """Assign a decision record to each block based on its region.

    Preserves manual overrides on re-runs.
    """
    for block in document.blocks:
        if block.region_record.source == "manual":
            continue

        if block.region in (Region.TITLE_PAGE, Region.CONTENTS,
                            Region.ABSTRACT, Region.REFERENCES):
            block.region_record = DecisionRecord(
                decision=Decision.EXCLUDE,
                rule_id=f"R-{block.region.value.upper()}",
                confidence=0.9,
                reason=f"Region '{block.region.value}' is excluded by QCAA rules",
                source="auto",
            )
        elif block.region == Region.APPENDIX:
            block.region_record = DecisionRecord(
                decision=Decision.FLAG,
                rule_id="R-APPENDIX",
                confidence=0.6,
                reason="Appendixes excluded only if supplementary-only",
                source="auto",
            )
        elif block.block_type == BlockType.TEXT_BOX:
            block.region_record = DecisionRecord(
                decision=Decision.FLAG,
                rule_id="R-TEXTBOX",
                confidence=0.5,
                reason="Text box content — confirm whether it's prose or visual",
                source="auto",
            )
        else:
            block.region_record = DecisionRecord(
                decision=Decision.COUNT,
                rule_id="R-BODY",
                confidence=1.0,
                reason="Body content counts",
                source="auto",
            )