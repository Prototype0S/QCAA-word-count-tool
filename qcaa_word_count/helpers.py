"""Text extraction, tokenization, and the unified span classifier.

The span classifier (classify_span) is the single source of truth for
QCAA span-level rules. Both the body path and the table path call it,
so behaviour can never drift between them.
"""
from __future__ import annotations

import re
import unicodedata

from .model import Block, Decision, DecisionRecord, SpanType

# ---------------------------------------------------------------------------
# Word XML extraction
# ---------------------------------------------------------------------------

def _is_inside_math(node) -> bool:
    from docx.oxml.ns import qn
    for ancestor in node.iterancestors():
        if ancestor.tag in (qn("m:oMath"), qn("m:oMathPara")):
            return True
    return False


def _is_inside_text_box(node) -> bool:
    """True if ``node`` lives inside a ``w:txbxContent`` subtree.

    Text boxes are extracted separately by ``paragraph_text_boxes`` and
    become their own ``TEXT_BOX`` blocks. Without this check their text
    is also picked up by the host paragraph's normal text walk, so the
    same words would be counted twice.
    """
    from docx.oxml.ns import qn
    for ancestor in node.iterancestors():
        if ancestor.tag == qn("w:txbxContent"):
            return True
    return False


def _extract_text_from_element(
    element, *, skip_text_boxes: bool = True,
) -> tuple[str, int]:
    """Join the ``w:t`` chunks of an element the way Word renders them.

    Adjacent runs are concatenated with **no** inserted space. Word splits
    a single word across runs constantly (partial bolding, spell-check,
    tracked changes), so "Grade" can live in ``w:t`` chunks "G" and
    "rade". Inviting a space between abutting chunks split such words into
    two words. Real spaces are always present in the run text itself.

    A space is only invented where a *dropped* element (a math object or a
    drawing) sat between two chunks, since those occupy visual space and
    are intentionally not emitted as text.
    """
    from docx.oxml.ns import qn
    parts: list[str] = []
    math_count = 0
    seen_math_roots: set[int] = set()
    dropped_element = False

    for node in element.iter():
        tag = node.tag
        # Text boxes are their own blocks; don't also count them as part
        # of the paragraph (or cell) that hosts them.
        if skip_text_boxes and _is_inside_text_box(node):
            continue
        if tag in (qn("m:oMath"), qn("m:oMathPara")):
            node_id = id(node)
            if node_id not in seen_math_roots:
                seen_math_roots.add(node_id)
                math_count += 1
            dropped_element = True
            continue
        if _is_inside_math(node):
            continue
        if tag == qn("w:t"):
            text = node.text or ""
            if text:
                if (dropped_element and parts
                        and not parts[-1][-1:].isspace()
                        and not text[:1].isspace()):
                    parts.append(" ")
                dropped_element = False
            parts.append(text)
        elif tag == qn("w:tab"):
            parts.append("\t")
            dropped_element = False
        elif tag in (qn("w:br"), qn("w:cr")):
            parts.append("\n")
            dropped_element = False
        elif tag == qn("w:drawing"):
            dropped_element = True

    return "".join(parts), math_count


def paragraph_text(para) -> tuple[str, int]:
    return _extract_text_from_element(para._element)


# Word writes a text box inside <mc:AlternateContent>: a modern copy under
# <mc:Choice> (wps:txbx) and a legacy copy under <mc:Fallback>
# (v:textbox). Both contain the same w:txbxContent, so walking the
# paragraph found every text box twice and counted its words twice.
_MC_FALLBACK = (
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
)


def _is_inside_fallback(node) -> bool:
    return any(parent.tag == _MC_FALLBACK for parent in node.iterancestors())


def paragraph_text_boxes(para) -> list[tuple[str, int]]:
    from docx.oxml.ns import qn
    results: list[tuple[str, int]] = []
    for node in para._element.iter():
        if node.tag == qn("w:txbxContent") and not _is_inside_fallback(node):
            text, math_count = _extract_text_from_element(
                node, skip_text_boxes=False,
            )
            if text.strip() or math_count:
                results.append((text, math_count))
    return results


def paragraph_is_list_item(para) -> bool:
    from docx.oxml.ns import qn
    try:
        pPr = para._element.find(qn("w:pPr"))
        if pPr is None:
            return False
        return pPr.find(qn("w:numPr")) is not None
    except Exception:
        return False


def cell_text(cell) -> tuple[str, int]:
    """Text of a table cell, including text boxes and nested tables.

    Text boxes in a *paragraph* become their own blocks, but a text box
    inside a table cell used to be dropped entirely: the cell's own text
    walk skips ``w:txbxContent`` and nothing else looked at it.

    A table nested inside a cell is not ingested as its own ``Table``
    (that would break the body ordering), so its words are folded into
    the parent cell here. Without this the inner table's text vanished.
    """
    parts: list[str] = []
    total_math = 0
    for part_text, part_math in _cell_parts(cell, depth=0):
        parts.append(part_text)
        total_math += part_math
    return "\n".join(p for p in parts if p), total_math


def _cell_parts(cell, *, depth: int) -> list[tuple[str, int]]:
    """Paragraph and nested-table text for one cell, in document order."""
    if depth > 6:  # a table nested in itself; stop rather than recurse
        return []
    results: list[tuple[str, int]] = []
    try:
        items = list(cell.iter_inner_content())
    except AttributeError:  # python-docx < 1.1
        items = list(cell.paragraphs)

    for item in items:
        if hasattr(item, "rows"):
            # A nested table (Tables have ``rows``; Paragraphs do not —
            # testing for ``paragraphs`` matched a Table too, because a
            # Table's ``_element`` walk returns all of its cell text at
            # once, gluing "Inner one" to "Inner two").
            seen: list = []
            for row in item.rows:
                for nested in row.cells:
                    tc = nested._tc
                    if any(tc is prior for prior in seen):
                        continue
                    seen.append(tc)
                    for text, math_count in _cell_parts(nested, depth=depth + 1):
                        if text.strip() or math_count:
                            results.append((text, math_count))
            continue

        text, math_count = paragraph_text(item)
        results.append((text, math_count))
        for box_text, box_math in paragraph_text_boxes(item):
            results.append((box_text, box_math))
    return results


def heading_level_from_style(style_name: str | None) -> int | None:
    m = re.match(r"Heading (\d+)", style_name or "")
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Tokenization
# ---------------------------------------------------------------------------

def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"\S+", text) if any(c.isalnum() for c in t)]


def make_spans_for_text(text: str, block_index: int):
    from .model import SourceLocation, Span
    spans = []
    cursor = 0
    for token in re.findall(r"\S+", text):
        start = text.find(token, cursor)
        end = start + len(token)
        cursor = end
        spans.append(Span(
            text=token,
            source=SourceLocation(
                block_index=block_index,
                char_start=start,
                char_end=end,
            ),
        ))
    return spans


# ---------------------------------------------------------------------------
# Character sets
# ---------------------------------------------------------------------------

EQUATION_CHARS = set("=×÷^*≤≥≈√∫Σ∑∴∵±∓∂∇∝∞")
SUPERSCRIPT_DIGITS = set("⁰¹²³⁴⁵⁶⁷⁸⁹")
SUBSCRIPT_DIGITS = set("₀₁₂₃₄₅₆₇₈₉")
GREEK_LETTERS = set("αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")
MATH_SYMBOLS = EQUATION_CHARS | {"→", "←", "⇒", "⇔", "∈", "∉", "∪", "∩", "°", "′", "″"}

# "½" and friends are numbers, not words: "a ½ cup" is a quantity, and the
# token counted as one when it was written as a single codepoint.
FRACTION_CHARS = set("½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅐⅛⅜⅝⅞⅑⅒")


# ---------------------------------------------------------------------------
# Temperature units
#
# "°C" / "°F" are two codepoints: degree sign + letter. Word sometimes
# stores them as the single-codepoint compatibility forms "℃" (U+2103)
# and "℉" (U+2109) instead — e.g. when text is pasted from a PDF or
# typed on macOS. Both forms must count.
#
# We normalise at comparison time (not in the tokenizer) because the
# span text is what the preview renders, and users should see the
# original glyphs.
# ---------------------------------------------------------------------------

_TEMPERATURE_UNITS = frozenset({
    "°C", "°F",           # two-codepoint form (common)
    "℃", "℉",            # single-codepoint compatibility form
})
# A bare "C"/"F" used to be treated as a temperature unit, so "Section C"
# and a variable C in a formula were reported as "temperature unit
# (counted)". Only a degree-marked unit counts as a temperature now; the
# bare letters still count, as ordinary words.


def _is_temperature_unit(tok: str) -> bool:
    return tok in _TEMPERATURE_UNITS


# ---------------------------------------------------------------------------
# URLs
#
# A URL is one token (no spaces) containing "://", "www.", or a known
# top-level domain. It's not a word and not an equation — it's a symbol
# in a body paragraph (QCAA: "symbols are excluded"). In a References
# region it's excluded by region. Either way, 0 words.
# ---------------------------------------------------------------------------

_URL_RE = re.compile(
    r"^(?:"
    r"https?://\S+"
    r"|www\.\S+"
    r"|ftp://\S+"
    r"|<https?://[^>]+>"
    r")$",
    re.IGNORECASE,
)

def is_url_token(tok: str) -> bool:
    return bool(_URL_RE.match(tok))


# ---------------------------------------------------------------------------
# Email addresses
#
# "test@example.com" is a web address, not a word: QCAA excludes web links,
# and a student's report loses a word for every address it quotes. It has
# no "://", so the URL rule never saw it.
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}$"
)

_EDGE_PUNCT = ".,;:!?()[]{}\"'<>"


def is_email_token(tok: str) -> bool:
    return bool(_EMAIL_RE.match(tok.strip(_EDGE_PUNCT)))


# ---------------------------------------------------------------------------
# Dates
#
# "3/4/2026" is a number, not a calculation. Both are excluded, but the
# tooltip used to say "equation", which reads as a bug to the student.
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"^\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}$")


def is_date_token(tok: str) -> bool:
    core = tok.strip(_EDGE_PUNCT)
    return bool(_DATE_RE.match(core)) and not core.endswith(".")


def is_superscript_unit_token(tok: str) -> bool:
    """A bare unit carrying a power: "m²", "cm³", "s⁻¹", "m/s²".

    "5m²" is a measurement, but when the number is separated by a space
    ("20 m²") the unit stands alone and the equation rule used to claim
    it, because a superscript digit looks like arithmetic.
    """
    base = tok.rstrip(_SUPERSCRIPT_CHARS)
    if base == tok or not base:
        return False
    # Single-letter bases are only units when they are known unit symbols
    # ("m²", "s²"); "x²" and "v²" are variables. Composite bases are
    # accepted component-by-component ("m/s²").
    return _unit_component_ok(base) or is_compound_unit(base)


# ---------------------------------------------------------------------------
# Chemical formulae
#
# QCAA includes "chemical formulas" in the word count. A formula written
# with real subscripts ("H₂O", "CO₂", "CaCO₃") used to be claimed by
# I-EQUATION, because a subscript digit is an equation signal; the ASCII
# spelling ("H2O") counted. Same word, two answers — so the formula test
# runs before the equation test and covers both spellings.
#
# A trailing ion charge ("Ca²⁺", "SO₄²⁻") is part of the formula, not
# arithmetic, so it is stripped before the element test.
# ---------------------------------------------------------------------------

_SUBSCRIPT_TO_ASCII = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_CHARGE_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]*[⁺⁻+\-]+$")

# Two or more element symbols ("NaCl", "CaCO3"). A single element only
# counts as a formula when it carries a real typographic marker — a
# subscript ("H₂") or an ion charge ("Ca²⁺") — so ordinary
# alphanumeric labels ("C6", "A4") keep their own rule.
_CHEM_MULTI_RE = re.compile(r"^[A-Z][a-z]?\d*(?:[A-Z][a-z]?\d*)+$")
_CHEM_SINGLE_RE = re.compile(r"^[A-Z][a-z]?\d*$")


def is_chemical_formula(tok: str) -> bool:
    if not tok or not tok[0].isupper():
        return False
    has_charge = bool(_CHARGE_RE.search(tok))
    core = _CHARGE_RE.sub("", tok)
    if not core or not core[0].isupper():
        return False
    core_ascii = core.translate(_SUBSCRIPT_TO_ASCII)
    if _CHEM_MULTI_RE.match(core_ascii):
        return True
    if has_charge or any(c in SUBSCRIPT_DIGITS for c in tok):
        return bool(_CHEM_SINGLE_RE.match(core_ascii))
    return False


# ---------------------------------------------------------------------------
# Token classification
# ---------------------------------------------------------------------------

# Capture group 2 = the unit suffix, used to decide whether the
# number+unit token is a real measurement (5kg, 30m) or an ambiguous
# identifier (2020a). Note: the degree symbol is optional and can be
# the single-codepoint "℃"/"℉" form.
_SUPERSCRIPTS = "⁰¹²³⁴⁵⁶⁷⁸⁹"

_NUMBER_UNIT_RE = re.compile(
    r"^-?(\d+(?:\.\d+)?)"
    r"(°?[a-zA-ZµμΩω][a-zA-Z0-9/%\^·⋅Ωω" + _SUPERSCRIPTS + r"⁻⁺]*"
    r"|°"
    r"|[℃℉])$"
)

# Unit suffixes that make a number+unit token a *measurement* (counted).
# Matched case-insensitively: students write "5v" and "5V", "1000uf" and
# "1000uF" in the same document, and the old case-sensitive list counted
# one and dropped the other. The list covers SI units plus the electrical
# and electronic ones (F/µF, H, Ω, Ah, rpm, GHz) that appear in
# electronics and physics reports.
_UNIT_SYMBOLS = (
    "kg|g|mg|µg|μg|t|"
    "m|cm|mm|km|nm|µm|μm|in|ft|yd|mi|"
    "s|ms|µs|μs|ns|h|hr|hrs|min|mins|"
    "l|ml|dl|cl|µl|μl|ul|"
    "mol|mmol|µmol|μmol|"
    "k|n|kn|j|kj|mj|w|kw|mw|gw|wh|kwh|"
    "v|mv|kv|a|ma|µa|ua|na|ah|mah|"
    "pa|kpa|mpa|gpa|hz|khz|mhz|ghz|"
    "f|mf|uf|µf|nf|pf|h|mh|uh|µh|"
    "ω|ohm|ohms|kω|mω|"
    "rpm|rad|sr|cd|lm|lx|bq|gy|sv|kat|bar|atm|psi|"
    "°c|°|°f|℃|℉"
)
_UNIT_ONLY_RE = re.compile(r"^(?:" + _UNIT_SYMBOLS + r")$", re.IGNORECASE)

# Composite units: "m/s", "kg/m³", "J/kg·K", "N·m". Each component is a
# known unit symbol (optionally powered); a single-letter component is
# only accepted from the SI/derived symbol set, so "x²" and "v²" remain
# variables rather than units.
_SUPERSCRIPT_CHARS = _SUPERSCRIPTS + "⁻⁺"
_COMPOUND_UNIT_SPLIT_RE = re.compile(r"[/·⋅]")
# Case-sensitive on purpose: "m²"/"s²" are units, but lowercase "v²",
# "x²" and "r²" are variables. Uppercase V is the volt symbol.
_SINGLE_UNIT_SYMBOLS = frozenset({
    "m", "s", "g", "l", "h",
    "A", "K", "N", "J", "W", "V", "F", "H", "C", "T", "S",
})


def _unit_component_ok(component: str) -> bool:
    component = component.rstrip(_SUPERSCRIPT_CHARS)
    if not component:
        return False
    if len(component) == 1:
        return component in _SINGLE_UNIT_SYMBOLS
    return bool(_UNIT_ONLY_RE.match(component))


def is_compound_unit(tok: str) -> bool:
    parts = _COMPOUND_UNIT_SPLIT_RE.split(tok)
    return len(parts) >= 2 and all(_unit_component_ok(p) for p in parts)

_ORDINAL_RE = re.compile(r"^-?\d+(?:st|nd|rd|th)$", re.IGNORECASE)

# Common "number+letters" tokens that are words/adjectives, not quantities.
_TECH_ADJECTIVES = frozenset({
    "1d", "2d", "3d", "4d",
    "1k", "2k", "3k", "4k", "5k", "8k",
    "5g", "6g",
    "2fa", "3pl", "4pl",
})

_NUMBER_WORD_NUMBER_RE = re.compile(
    r"^\d+-(?:to|in|by|on|at|of|per)-\d+$", re.IGNORECASE
)


def is_numeric_token(tok: str) -> bool:
    has_letter = any(c.isalpha() for c in tok)
    has_digit = any(c.isdigit() or c in FRACTION_CHARS for c in tok)
    return has_digit and not has_letter


def is_number_unit_token(tok: str) -> bool:
    if _ORDINAL_RE.match(tok):
        return False
    if tok.lower() in _TECH_ADJECTIVES:
        return False
    return bool(_NUMBER_UNIT_RE.match(tok))


def _is_measurement(tok: str) -> bool:
    m = _NUMBER_UNIT_RE.match(tok)
    if not m:
        return False
    unit_suffix = m.group(2)
    if unit_suffix in ("℃", "℉", "°"):
        return True
    if f"°{unit_suffix}" in ("°C", "°F"):
        return True
    # "5m²" / "5s⁻¹": the superscript is part of the unit, not of its
    # name, so compare the base symbol against the unit list. Composite
    # units ("5m/s", "5kg/m³", "5N·m") are checked component-wise.
    base = unit_suffix.rstrip(_SUPERSCRIPT_CHARS)
    return bool(_UNIT_ONLY_RE.match(base)) or is_compound_unit(base)


def is_unit_token(tok: str) -> bool:
    # Single letters are not reported as "unit of measurement" here.
    # They still count: "m" (metres) falls through classify_span to
    # I-WORD, so a standalone unit is never lost — only its tooltip
    # label is generic. Making single letters a unit here would have
    # labelled the article "a" and the variable "C" as units.
    if len(tok) < 2:
        return False
    # "in" is an inch only after a number; as a standalone token it is
    # the preposition and appears in nearly every paragraph.
    if tok.lower() == "in":
        return False
    return bool(_UNIT_ONLY_RE.match(tok)) or is_compound_unit(tok)


def is_symbol_token(tok: str) -> bool:
    return not any(c.isalnum() for c in tok)


def is_equation_token(tok: str) -> bool:
    if _NUMBER_WORD_NUMBER_RE.match(tok):
        return False

    # "3D", "2D", "4K", "5G" are prose adjectives, not equations. The
    # exemption in is_number_unit_token was undone by the "\d+[a-z]"
    # fall-through below, so "3d modelling" was excluded as an equation.
    if tok.lower() in _TECH_ADJECTIVES:
        return False

    if any(op in tok for op in MATH_SYMBOLS):
        return True
    if any(c in SUPERSCRIPT_DIGITS for c in tok):
        return True
    if any(c in SUBSCRIPT_DIGITS for c in tok):
        return True
    if any(c in GREEK_LETTERS for c in tok):
        return True
    if re.fullmatch(r"-?\d+(?:\.\d+)?[a-z]", tok):
        return True
    # Comparison operators belong here too: "p<0.05" and "x>3" are
    # statistics/arithmetic, but "<" and ">" were missing from the set and
    # the tokens counted as words.
    if any(op in tok for op in "+-/<>\u2264\u2265"):
        if any(c.isdigit() for c in tok):
            letters = "".join(c for c in tok if c.isalpha())
            return len(letters) < 3
    return False


def _is_single_letter_variable(tok: str) -> bool:
    return len(tok) == 1 and tok.isalpha() and tok.islower()


def _contains_bracket(tok: str) -> bool:
    return any(c in "()[]{}" for c in tok)


def is_equation_heavy_block(block: Block, threshold: float = 0.55) -> bool:
    if not block.spans:
        return False
    mathy = 0
    for span in block.spans:
        tok = span.text
        if (is_equation_token(tok)
                or is_symbol_token(tok)
                or is_numeric_token(tok)):
            mathy += 1
    return (mathy / len(block.spans)) >= threshold


# ---------------------------------------------------------------------------
# The unified span classifier
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Edge punctuation
#
# Tokens carry punctuation from either edge: "°F.", "5kg,", "42.",
# "(Smith,", and — the case that exposed this — "(26°C),". Every "is this
# token X?" check in classify_span wants the punctuation-stripped form,
# but the span text the preview renders must stay original. Strip here,
# once, and use `stripped` everywhere below.
#
# Leading brackets/quotes matter: a temperature inside parentheses is
# still a measurement, not an equation. The old trailing-only strip left
# "(26°C)" unmatched, so the "°" in MATH_SYMBOLS made it I-EQUATION while
# "40°C," counted. Strip both edges so bracket position cannot change a
# token's category.
# ---------------------------------------------------------------------------

_TRAILING_PUNCT = '.,;:!?)]}\'"\u2019\u201d\u00bb\u203a'
_LEADING_PUNCT = "([{'\"" + "\u2018\u201c\u00ab\u2039"


def _strip_trailing_punct(tok: str) -> str:
    stripped = tok.strip(_TRAILING_PUNCT + _LEADING_PUNCT)
    # "°F." -> "°F" ✓
    # "5kg," -> "5kg" ✓
    # "(26°C)," -> "26°C" ✓
    # ".." -> "" (empty; classify_span falls through to symbol check on
    #            the ORIGINAL token, which is correct for pure punct)
    return stripped


# Full-width ASCII (pasted from Chinese/Japanese IMEs or some PDFs) and
# the Latin ligatures. NFKC is applied only when one of these appears:
# normalising everything would also turn "²" and "℃" into "2" and "°C",
# which the measurement rules already handle deliberately.
_NORMALISE_CHARS_RE = re.compile("[\uFF01-\uFF5E\uFB00-\uFB06]")


def _normalise_for_match(tok: str) -> str:
    if _NORMALISE_CHARS_RE.search(tok):
        return unicodedata.normalize("NFKC", tok)
    return tok


def classify_span(
    tok: str,
    *,
    equation_heavy: bool = False,
    reason_prefix: str = "",
    source: str | None = None,
) -> tuple[SpanType, DecisionRecord]:
    """Return (span_type, decision_record) for a single token.

    Order matters. Strong equation indicators first (so 5kg doesn't get
    caught as a number), then symbols, then numbers, then equation-
    heavy heuristics, then units (which count), then words.

    Trailing punctuation (".", ",", ")", etc.) is stripped before
    matching so "°F." is treated the same as "°F", and "5kg," the same
    as "5kg". The span text itself is unchanged.

    ``source`` records who decided: "auto" (the tool) or "manual" (a
    user answer, or a table answer the user gave). It used to be
    inferred from ``reason_prefix``, which made every table-answer span
    look like a user override even when the tool had only applied a
    suggestion. Pass ``source`` explicitly when the caller knows.
    """
    resolved_source = source or ("auto" if not reason_prefix else "manual")

    def _rec(dec: Decision, rule: str, conf: float, why: str) -> DecisionRecord:
        return DecisionRecord(
            decision=dec,
            rule_id=rule,
            confidence=conf,
            reason=f"{reason_prefix}: {why}" if reason_prefix else why,
            source=resolved_source,
        )

    stripped = _strip_trailing_punct(tok)
    # If the token is entirely punctuation, don't use the stripped form
    # (there's nothing left to classify). Fall through to the original.
    match_tok = _normalise_for_match(stripped or tok)

    # URLs are not words, not equations, not symbols. Exclude them
    # explicitly so the tooltip reason is honest.
    if is_url_token(match_tok):
        return SpanType.SYMBOL, _rec(
            Decision.EXCLUDE, "I-URL", 0.95,
            "URLs are excluded (not a word)",
        )

    if is_email_token(tok):
        return SpanType.SYMBOL, _rec(
            Decision.EXCLUDE, "I-EMAIL", 0.95,
            "email addresses are excluded (not a word)",
        )

    if is_date_token(match_tok):
        return SpanType.NUMBER, _rec(
            Decision.EXCLUDE, "I-DATE", 0.9,
            "dates are numbers (excluded)",
        )

    # Temperature units in every form: "°C", "°F", "℃", "℉". The
    # single-codepoint forms can appear standalone ("100 ℃") or glued
    # to the number ("100℃", handled by is_number_unit_token below).
    # The stripped form catches "°F." and "℃.".
    if _is_temperature_unit(match_tok):
        return SpanType.UNIT, _rec(
            Decision.COUNT, "I-UNIT", 0.9,
            "temperature unit (counted)",
        )

    if is_number_unit_token(match_tok):
        if _is_measurement(match_tok):
            return SpanType.UNIT, _rec(
                Decision.COUNT, "I-MEASUREMENT", 0.9,
                "measurement (unit counts per QCAA rules)",
            )
        return SpanType.NUMBER, _rec(
            Decision.EXCLUDE, "I-NUMBER-UNIT", 0.95,
            "number with unrecognised suffix (treated as a number)",
        )

    # A bare unit with a power ("20 m²") is still a unit, not arithmetic.
    if is_superscript_unit_token(match_tok):
        return SpanType.UNIT, _rec(
            Decision.COUNT, "I-UNIT", 0.9,
            "unit of measurement (counted)",
        )

    # Chemical formulae count as words, in both spellings ("H₂O" and
    # "H2O"). Must be tested before the equation rules, which treat a
    # subscript digit as arithmetic.
    if is_chemical_formula(match_tok):
        return SpanType.WORD, _rec(
            Decision.COUNT, "I-CHEMICAL-FORMULA", 0.9,
            "chemical formulae are included by QCAA rules",
        )

    if is_equation_token(match_tok):
        return SpanType.EQUATION, _rec(
            Decision.EXCLUDE, "I-EQUATION", 0.9,
            "equations and calculations are excluded by QCAA rules",
        )

    # For the symbol check, use the ORIGINAL token — if it's all
    # punctuation, we want it classified as a symbol even though the
    # stripped form is empty.
    if is_symbol_token(tok):
        return SpanType.SYMBOL, _rec(
            Decision.EXCLUDE, "I-SYMBOL", 0.95,
            "symbols are excluded by QCAA rules",
        )

    if is_numeric_token(match_tok):
        return SpanType.NUMBER, _rec(
            Decision.EXCLUDE, "I-NUMBER", 0.95,
            "numbers are excluded by QCAA rules",
        )

    if equation_heavy and _is_single_letter_variable(match_tok):
        # "a" is the English article far more often than a variable:
        # "…13, a range of 8" lost the word in every number-heavy
        # paragraph.
        if match_tok.lower() != "a":
            return SpanType.EQUATION, _rec(
                Decision.EXCLUDE, "I-VARIABLE", 0.75,
                "single-letter variable inside equation-heavy text",
            )

    if equation_heavy and _contains_bracket(match_tok):
        inner = match_tok.strip("()[]{}")
        mathy_inner = (
            any(c.isdigit() for c in inner)
            or any(c in MATH_SYMBOLS or c in GREEK_LETTERS for c in inner)
            or (inner.isalpha() and len(inner) == 1)
        )
        if mathy_inner:
            return SpanType.EQUATION, _rec(
                Decision.EXCLUDE, "I-EQUATION-FRAGMENT", 0.75,
                "bracketed token inside equation-heavy text",
            )

    if is_unit_token(match_tok):
        return SpanType.UNIT, _rec(
            Decision.COUNT, "I-UNIT", 0.9,
            "unit of measurement (counted)",
        )

    # Criterion-style label (C6, A1, B2) — an abbreviation, still a word.
    if re.fullmatch(r"[A-Z]{1,3}\d{1,2}", match_tok):
        return SpanType.WORD, _rec(
            Decision.COUNT, "I-LABEL", 1.0,
            "label or abbreviation (counts as a word)",
        )

    return SpanType.WORD, _rec(
        Decision.COUNT, "I-WORD", 1.0, "ordinary word",
    )
# ---------------------------------------------------------------------------
# Block-level span application
# ---------------------------------------------------------------------------

def explain_token(tok: str, *,
                  equation_heavy: bool = False) -> list[tuple[str, bool, str]]:
    """Run the classifier's checks in order and report what matched.

    Backs ``--why TOKEN``. The order below must mirror ``classify_span``;
    ``test_explain_matches_classify`` pins the two together.
    """
    stripped = _strip_trailing_punct(tok)
    match_tok = stripped or tok
    steps: list[tuple[str, bool, str]] = [
        ("URL", is_url_token(match_tok), "URLs are excluded"),
        ("email", is_email_token(tok), "email addresses are excluded"),
        ("date", is_date_token(match_tok), "dates are numbers"),
        ("temperature unit", _is_temperature_unit(match_tok),
         "temperature units count"),
        ("number + unit", is_number_unit_token(match_tok),
         "measurements count, other number+suffix tokens are numbers"),
        ("superscript unit", is_superscript_unit_token(match_tok),
         "units count"),
        ("chemical formula", is_chemical_formula(match_tok),
         "chemical formulae count"),
        ("equation", is_equation_token(match_tok), "equations are excluded"),
        ("symbol", is_symbol_token(tok), "symbols are excluded"),
        ("number", is_numeric_token(match_tok), "numbers are excluded"),
        ("single-letter variable", equation_heavy
         and _is_single_letter_variable(match_tok)
         and match_tok.lower() != "a",
         "only inside equation-heavy text"),
        ("bracketed equation fragment",
         equation_heavy and _contains_bracket(match_tok),
         "only inside equation-heavy text"),
        ("unit", is_unit_token(match_tok), "units count"),
        ("criterion label", bool(re.fullmatch(r"[A-Z]{1,3}\d{1,2}", match_tok)),
         "labels count"),
    ]
    return steps


def explain_line(tok: str) -> str:
    """Human-readable explanation of one token, for ``--why``."""
    span_type, record = classify_span(tok)
    lines = [f"{tok!r} -> {span_type.value} / {record.rule_id} / "
             f"{record.decision.value}  ({record.reason})", ""]
    fired = False
    for name, matched, note in explain_token(tok):
        if matched and not fired:
            lines.append(f"  [MATCH] {name} — {note}")
            fired = True
        else:
            lines.append(f"  [     ] {name}"
                         + (f" — {note}" if matched else ""))
    if not fired:
        lines.append("  [MATCH] ordinary word — counts")
    return "\n".join(lines)


def apply_span_decisions_for_block(block: Block) -> None:
    """Classify every span in ``block`` based on its ``region_record``.

    If the block's region is excluded, all spans are marked excluded.
    Otherwise, each span is classified individually.

    **Preserves manual overrides.** Re-running this after a state load
    will reclassify auto-decided spans but leave any user toggles alone.
    """
    if block.region_record.decision == Decision.EXCLUDE:
        # Classify anyway (and keep the span type) so the page can say
        # how many words a section holds if the student counts it; only
        # the decision is overridden by the region.
        equation_heavy = is_equation_heavy_block(block)
        for span in block.spans:
            if span.decision_record.source == "manual":
                continue
            span.span_type, _ = classify_span(
                span.text, equation_heavy=equation_heavy)
            span.decision_record = DecisionRecord(
                decision=Decision.EXCLUDE,
                rule_id="R-REGION",
                confidence=1.0,
                reason=f"Inherits exclusion from region '{block.region.value}'",
                source="auto",
            )
        return

    equation_heavy = is_equation_heavy_block(block)
    for span in block.spans:
        if span.decision_record.source == "manual":
            continue
        span_type, rec = classify_span(span.text, equation_heavy=equation_heavy)
        span.span_type = span_type
        span.decision_record = rec