"""HTML preview builder.

The template lives in preview_template.html alongside this module.
Python does simple {{placeholder}} substitution with str.replace —
no str.format, no brace escaping.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from pathlib import Path

from .. import __version__
from ..helpers import (
    classify_span, heading_level_from_style, is_equation_heavy_block, tokenize,
)
from ..model import (
    Block, BlockType, Decision, Document, Region, Span, SpanType,
)
from .ansi import interleaved_items
from .stats import compute_statistics


# ---------------------------------------------------------------------------
# Template loading
# ---------------------------------------------------------------------------

def _load_template() -> str:
    path = Path(__file__).with_name("preview_template.html")
    return path.read_text(encoding="utf-8")


_TEMPLATE_CACHE: str | None = None


def _template() -> str:
    global _TEMPLATE_CACHE
    if _TEMPLATE_CACHE is None:
        _TEMPLATE_CACHE = _load_template()
    return _TEMPLATE_CACHE


def _fill(template: str, values: dict[str, str]) -> str:
    """Substitute ``{{key}}`` placeholders in a single pass.

    Replacing key-by-key rescaned the text after each insertion, so a
    placeholder that appeared *inside the student's document* (a heading
    or body word "{{summary_json}}") was substituted with the raw value
    after it had already been escaped — which injected HTML and made the
    word disappear from the page.
    """
    pattern = re.compile(r"\{\{(\w+)\}\}")

    def replace(match: re.Match) -> str:
        key = match.group(1)
        return values.get(key, match.group(0))

    return pattern.sub(replace, template)


# ---------------------------------------------------------------------------
# Span IDs
#
# Every toggleable span needs a stable, unique identifier so the browser
# can toggle *this* instance of "the" rather than every "the" on the page.
#
# The ID is (block_index, char_start), which is exactly the identity of
# the span within the document. That means the ID is also what we can
# safely round-trip through qcaa_overrides.json for --apply-overrides —
# the same span gets the same ID on every render.
# ---------------------------------------------------------------------------

def _span_id(span: Span) -> str:
    return f"{span.source.block_index}:{span.source.char_start}"


# ---------------------------------------------------------------------------
# Span rendering
# ---------------------------------------------------------------------------

def _span_html(span: Span, *, equation_heavy: bool = False,
               citation_text: str | None = None) -> str:
    text = html.escape(span.text)
    dec = span.decision_record.decision
    rule = span.decision_record.rule_id or ""
    reason = span.decision_record.reason or ""
    conf = span.decision_record.confidence
    dec_attr = html.escape(dec.value if hasattr(dec, "value") else str(dec))
    rule_attr = html.escape(rule)
    reason_attr = html.escape(reason)
    text_attr = html.escape(span.text)
    origin_attr = "1" if dec == Decision.COUNT else "0"
    conf_attr = f"{conf:.2f}" if conf is not None else ""
    sid = _span_id(span)
    # Word-level classification, independent of the table/section answer
    # currently applied. A table decided "exclude whole" gives every span
    # the T-EXCLUDE-ALL rule, which would leave the page unable to tell a
    # word from a number when the user later clicks "Count words". The
    # kind attribute keeps that information available to the browser.
    kind = classify_span(span.text, equation_heavy=equation_heavy)[0].value
    meta = (
        f' data-span-id="{sid}"'
        f' data-decision="{dec_attr}"'
        f' data-rule="{rule_attr}"'
        f' data-kind="{kind}"'
        f' data-reason="{reason_attr}"'
        f' data-text="{text_attr}"'
        f' data-original-counted="{origin_attr}"'
        f' data-confidence="{conf_attr}"'
    )
    # Which in-text citation this word belongs to (if any), so the page
    # can recolour the citation in place when the user says it counts.
    if citation_text:
        meta += f' data-citation="{html.escape(citation_text)}"'

    if dec == Decision.COUNT:
        if span.span_type == SpanType.UNIT:
            return f'<span class="unit span-toggle"{meta}>{text}</span>'
        return f'<span class="count span-toggle"{meta}>{text}</span>'
    if dec == Decision.EXCLUDE:
        if rule == "I-CITATION":
            return f'<span class="citation span-toggle"{meta}>{text}</span>'
        if rule.startswith("R-"):
            # Words excluded because of their section (title page,
            # references, appendix...). Still clickable, but kept out of
            # the review lists so they don't drown the real decisions.
            return (
                f'<span class="region-ex span-toggle" data-region="1"'
                f'{meta}>{text}</span>'
            )
        return f'<span class="exclude span-toggle"{meta}>{text}</span>'
    if dec in (Decision.FLAG, Decision.UNDECIDED):
        return f'<span class="flag span-toggle"{meta}>{text}</span>'
    return text


def _block_chip(block: Block) -> str:
    """Count/Exclude buttons for a single-item decision (caption, text box,
    appendix paragraph)."""
    if block.region == Region.APPENDIX:
        label = "Appendix"
    elif block.block_type == BlockType.TEXT_BOX:
        label = "Text box"
    else:
        label = "Caption"
    state = ("counted" if block.region_record.decision == Decision.COUNT
             else "excluded")
    return (
        f'<div class="block-chip">'
        f'<span class="chip-label">{label}</span>'
        f'<span class="chip-state" data-chip-state>{state}</span>'
        f'<button type="button" class="chip-btn" '
        f'data-block-choice="count">Count</button>'
        f'<button type="button" class="chip-btn" '
        f'data-block-choice="exclude">Exclude</button>'
        f'</div>'
    )


def _citation_ranges(document: Document) -> dict[int, list[tuple[int, int, str]]]:
    """block_index -> [(char_start, char_end, citation_text)].

    Used only for rendering: each word inside a detected citation is
    tagged with the citation it belongs to, so the page can recolour the
    citation in place when the user says "this counts".
    """
    texts = [c.text for c in (document.citations or []) if c.text]
    if not texts:
        return {}
    out: dict[int, list[tuple[int, int, str]]] = {}
    blocks = list(document.blocks)
    for table in document.tables:
        blocks.extend(table.iter_cells())
    for block in blocks:
        ranges = []
        for ctext in texts:
            for m in re.finditer(re.escape(ctext), block.text, re.IGNORECASE):
                ranges.append((m.start(), m.end(), ctext))
        if ranges:
            out[block.block_index] = ranges
    return out


def _citation_for_span(span: Span, ranges) -> str | None:
    if not ranges:
        return None
    start, end = span.source.char_start, span.source.char_end
    for c_start, c_end, ctext in ranges:
        if start >= c_start and end <= c_end:
            return ctext
    return None


def _block_html(block: Block, citation_ranges=None) -> str:
    if block.block_type == BlockType.HEADING:
        level = heading_level_from_style(block.style_name) or 1
        return (f'<p class="heading h{min(level, 3)}">'
                f'{html.escape(block.text.strip())}</p>')

    if not block.spans:
        inner = html.escape(block.text.strip())
    else:
        parts = []
        last = 0
        text = block.text
        equation_heavy = is_equation_heavy_block(block)
        for span in block.spans:
            s, e = span.source.char_start, span.source.char_end
            if s > last:
                parts.append(html.escape(text[last:s]))
            cite = None
            if span.decision_record.rule_id == "I-CITATION":
                cite = _citation_for_span(span, citation_ranges)
            parts.append(_span_html(span, equation_heavy=equation_heavy,
                                    citation_text=cite))
            last = e
        if last < len(text):
            parts.append(html.escape(text[last:]))
        inner = "".join(parts)

    chip = ""
    if (block.is_visual or block.block_type == BlockType.TEXT_BOX
            or block.region == Region.APPENDIX):
        chip = _block_chip(block)

    return (
        f'<div class="block-row" data-block-index="{block.block_index}" '
        f'data-block-decision="{block.region_record.decision.value}" '
        f'data-words="{_countable_words(block)}" '
        f'data-region="{block.region.value}">'
        f'{chip}'
        f'<p class="block-text">{inner}</p>'
        f'</div>'
    )


def _table_evidence_html(table) -> str:
    """The ratios behind a table's suggestion, e.g. "prose 60% · numbers 10%".

    "AMBIGUOUS" on its own told the student nothing about why.
    """
    evidence = getattr(table, "evidence", None)
    if not evidence:
        return ""
    prose = float(evidence.get("prose", 0.0)) * 100
    numeric = float(evidence.get("numeric", 0.0)) * 100
    operators = float(evidence.get("operators", 0.0)) * 100
    text = (f'prose {prose:.0f}% · numbers {numeric:.0f}% · '
            f'operators {operators:.0f}%')
    if not (prose or numeric or operators):
        return ""
    return (
        f'<span class="table-evidence" '
        f'title="Share of cells that read as prose, cells that are '
        f'numeric, and cells containing calculation operators.">'
        f'{html.escape(text)}</span>'
    )


def _table_html(table, citation_ranges_by_block=None) -> str:
    rows = []
    for r_idx, row in enumerate(table.rows):
        cells = []
        for cell in row:
            if not cell.spans:
                cells.append("<td></td>")
                continue
            parts = []
            last = 0
            text = cell.text
            equation_heavy = is_equation_heavy_block(cell)
            ranges = (citation_ranges_by_block or {}).get(cell.block_index)
            for span in cell.spans:
                s, e = span.source.char_start, span.source.char_end
                if s > last:
                    parts.append(html.escape(text[last:s]))
                cite = None
                if span.decision_record.rule_id == "I-CITATION":
                    cite = _citation_for_span(span, ranges)
                parts.append(_span_html(
                    span, equation_heavy=equation_heavy, citation_text=cite,
                ))
                last = e
            if last < len(text):
                parts.append(html.escape(text[last:]))
            tag = "th" if r_idx == table.header_row_index else "td"
            cells.append(f"<{tag}>{''.join(parts)}</{tag}>")
        header_attr = ' data-header="1"' if r_idx == table.header_row_index else ""
        rows.append(
            f'<tr data-row-index="{r_idx}"{header_attr}>'
            + "".join(cells) + "</tr>"
        )
    answer = table.answer.value if table.answer else "unresolved"
    answer_badge = {
        "count_all": "badge-good",
        "exclude_all": "badge-bad",
        "headers_only": "badge-warn",
        "unresolved": "badge-warn",
    }.get(answer, "badge-warn")
    answer_label = {
        "count_all": "counted (words only)",
        "exclude_all": "excluded whole",
        "headers_only": "headers only",
        "unresolved": "unresolved",
    }.get(answer, answer)

    table_counts = answer in ("count_all", "headers_only")
    origin_attr = "1" if table_counts else "0"
    caption_class = "count" if table_counts else "exclude"

    tooltip_decision = "count" if table_counts else "exclude"
    tooltip_reason = (
        "Whole table counted (per-table decision)" if table_counts
        else "Whole table excluded (per-table decision)"
    )

    # The answer label appears exactly once, in the badge. The toggle
    # text stays generic ("Table N") so it doesn't repeat the state.
    caption = (
        f'<caption class="caption">'
        f'<span class="table-toggle {caption_class}" '
        f'data-table-toggle="1" '
        f'data-table-index="{table.table_index}" '
        f'data-original-counted="{origin_attr}" '
        f'data-decision="{tooltip_decision}" '
        f'data-rule="T-USER-TOGGLE" '
        f'data-reason="{html.escape(tooltip_reason)}" '
        f'data-confidence="1.00">'
        f'Table {table.table_index + 1} '
        f'<span style="font-size:.75rem;opacity:.7">'
        f'(Ctrl+click to toggle)</span>'
        f'</span>'
        f'<span class="badge {answer_badge}"> {answer_label}</span>'
        f'{_table_evidence_html(table)}'
        f'<span class="table-choices">'
        f'<button type="button" class="chip-btn" '
        f'data-table-index="{table.table_index}" '
        f'data-table-choice="count_all" '
        f'title="Count every word in the table. Numbers, symbols and '
        f'equations are still excluded (QCAA rules).">Count words</button>'
        f'<button type="button" class="chip-btn" '
        f'data-table-index="{table.table_index}" '
        f'data-table-choice="exclude_all" '
        f'title="Count nothing in this table.">Exclude whole</button>'
        f'<button type="button" class="chip-btn" '
        f'data-table-index="{table.table_index}" '
        f'data-table-choice="headers_only" '
        f'title="Count the header row\'s words only; every data row is '
        f'excluded.">Headers only</button>'
        f'</span>'
        f'</caption>'
    )

    return (
        f'<table data-table-index="{table.table_index}" '
        f'data-header-row="{table.header_row_index}">'
        f'{caption}'
        f'{"".join(rows)}'
        f'</table>'
    )
# ---------------------------------------------------------------------------
# Statistics block
# ---------------------------------------------------------------------------

def _build_statistics_html(stats: dict, result: dict) -> str:
    sections = stats["sections"]
    total_counted = result["total"] or 1

    cards = [
        ("Word count", str(result["total"]), "counted words"),
        ("Sections", str(len(sections)), "headings + their content"),
        ("Unique words", str(stats["unique_words"]),
         f'{stats["richness_pct"]:.1f}% vocabulary richness'),
        ("Longest paragraph", str(stats["longest_paragraph_words"]),
         "words in the longest counted paragraph"),
    ]
    cards_html = "".join(
        f'<div class="stat-card">'
        f'<div class="label">{html.escape(label)}</div>'
        f'<div class="value">{html.escape(value)}</div>'
        f'<div class="sub">{html.escape(sub)}</div>'
        f'</div>'
        for label, value, sub in cards
    )

    palette = [
        "#0969da", "#1a7f37", "#8250df", "#9a6700", "#cf222e",
        "#0d9488", "#d97706", "#7c3aed", "#db2777", "#0284c7",
    ]
    bar_segments = []
    for i, section in enumerate(sections):
        pct = (section["words"] / total_counted) * 100
        if pct <= 0:
            continue
        colour = palette[i % len(palette)]
        bar_segments.append(
            f'<div style="background:{colour};width:{pct:.2f}%" '
            f'title="{html.escape(section["heading"])}: '
            f'{section["words"]} words">'
            f'{section["words"] if pct >= 6 else ""}</div>'
        )
    bar_html = (
        f'<div class="section-bar">{"".join(bar_segments)}</div>'
        if bar_segments else ""
    )

    section_items = []
    for i, section in enumerate(sections):
        pct = (section["words"] / total_counted) * 100
        colour = palette[i % len(palette)]
        tables_note = (
            f' <span style="color:var(--grey);font-size:.8rem;">'
            f'· {section["tables"]} table(s)</span>'
            if section["tables"] else ""
        )
        section_items.append(
            f'<li>'
            f'<span class="name">'
            f'<span style="display:inline-block;width:10px;height:10px;'
            f'background:{colour};border-radius:2px;margin-right:.4rem;'
            f'vertical-align:middle;"></span>'
            f'{html.escape(section["heading"])}{tables_note}'
            f'</span>'
            f'<span class="count">{section["words"]}'
            f'<span class="pct">{pct:.1f}%</span></span>'
            f'</li>'
        )
    section_list = (
        f'<ul class="section-list">{"".join(section_items)}</ul>'
        if section_items else "<p><em>No countable sections.</em></p>"
    )

    longest = stats.get("longest_paragraph_preview") or "(none)"
    return (
        f'<div class="stat-cards">{cards_html}</div>'
        f'{bar_html}'
        f'<h3 style="font-size:1rem;margin:1rem 0 .5rem 0;">'
        f'Words per section</h3>'
        f'{section_list}'
        f'<p style="color:var(--grey);font-size:.8rem;margin-top:1rem;">'
        f'Longest paragraph preview: <em>{html.escape(longest)}</em></p>'
    )


# ---------------------------------------------------------------------------
# Summary text
# ---------------------------------------------------------------------------

def _build_summary_text(document: Document, result: dict,
                        stats: dict | None = None) -> str:
    lines = [
        f"QCAA word count: {result['total']}",
        f"File: {document.filename}",
    ]
    if result.get("tables"):
        lines.append(f"Tables processed: {len(result['tables'])}")
    cit = result.get("citations", {})
    if cit.get("auto") or cit.get("manual"):
        lines.append(
            f"Citations excluded: {cit.get('auto', 0) + cit.get('manual', 0)}"
        )

    if stats is None:
        stats = compute_statistics(document, result)
    sections = stats.get("sections", [])
    if sections:
        total_counted = result["total"] or 1
        lines.append("")
        lines.append("Words per section:")
        longest = min(max(len(s["heading"]) for s in sections), 40)
        for s in sections:
            heading = s["heading"]
            if len(heading) > longest:
                heading = heading[: longest - 1] + "…"
            pct = (s["words"] / total_counted) * 100
            tables_note = f"  ({s['tables']} table(s))" if s["tables"] else ""
            lines.append(
                f"  {heading:<{longest}}  {s['words']:>5}  ({pct:>5.1f}%){tables_note}"
            )

    if result["buckets"]:
        lines.append("")
        lines.append("Excluded:")
        for key in sorted(result["buckets"]):
            lines.append(f"  {key}: {result['buckets'][key]} word(s)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Confidence aggregation
# ---------------------------------------------------------------------------

def _confidence_summary(document: Document) -> tuple[int, int, int]:
    """Return (average_pct, low_conf_count, total_decisions).

    A decision with confidence < 0.70 is considered "low" — those are
    the ones the tool is guessing about and the user may want to review
    with Ctrl+click.
    """
    confidences = []
    for block in document.blocks:
        for span in block.spans:
            c = span.decision_record.confidence
            if c is not None:
                confidences.append(c)
    for table in document.tables:
        for cell in table.iter_cells():
            for span in cell.spans:
                c = span.decision_record.confidence
                if c is not None:
                    confidences.append(c)
    if not confidences:
        return 100, 0, 0
    avg_pct = round(sum(confidences) / len(confidences) * 100)
    low_count = sum(1 for c in confidences if c < 0.70)
    return avg_pct, low_count, len(confidences)

def build_analysis_fragments(document: Document, result: dict) -> dict[str, str]:
    """Every panel whose numbers depend on the current decisions.

    The page is built once; after that the browser asks the server for
    these fragments on every change, so the statistics can never drift
    away from the headline total.
    """
    stats = compute_statistics(document, result)
    return {
        "banner": _banner_html(result),
        "stats_rows": _stats_rows_html(document, result),
        "statistics": _build_statistics_html(stats, result),
        "tables": _tables_breakdown_html(result),
        "sections": _sections_html(document),
        "footnotes": _footnotes_html(document),
        "citations": _citations_html(document),
        "notices": _notices_html(document),
        "summary": _build_summary_text(document, result, stats),
    }


def _notices_html(document: Document) -> str:
    """Content found in the .docx but not counted, with the reason."""
    notices = list(getattr(document, "notices", []) or [])
    if not notices:
        return ""
    items = "".join(f"<li>{html.escape(n)}</li>" for n in notices)
    return (
        "<div class='panel'><h2>Not counted "
        "<span class='badge badge-warn'>in the file</span></h2>"
        "<p class='panel-help'>These parts of the document contain text "
        "that this count ignores.</p>"
        f"<ul class='decision-list'>{items}</ul></div>"
    )


def _reading_minutes(result: dict) -> int:
    """Reading time at 200 words per minute.

    Half-up rounding, matching the page's Math.round: Python's round()
    is banker's rounding, so 500 words gave 2 minutes here and 3 in the
    browser.
    """
    return max(1, int(result["total"] / 200 + 0.5))


def _banner_html(result: dict) -> str:
    stated = result.get("stated_count")
    if not stated or stated == result["total"]:
        return ""
    delta = result["total"] - stated
    return (
        f'<div class="mismatch-banner">'
        f'⚠ Title page says "Word Count: {stated}" &middot; '
        f'Tool calculates <strong>{result["total"]}</strong> '
        f'(differs by {abs(delta)})'
        f'</div>'
    )


def _stats_rows_html(document: Document, result: dict) -> str:
    avg_conf, low_conf, _ = _confidence_summary(document)
    reading_minutes = _reading_minutes(result)

    rows = [
        f'<dt>Reading time</dt><dd>about {reading_minutes} '
        f'minute{"s" if reading_minutes != 1 else ""}</dd>'
    ]
    # Confidence state: high ≥85, mid ≥70, low <70
    if avg_conf >= 85:
        conf_class = "high"
    elif avg_conf >= 70:
        conf_class = "mid"
    else:
        conf_class = "low"

    rows.append(
        f'<dt>Tool confidence</dt>'
        f'<dd>'
        f'<span class="confidence-meter conf-{conf_class}" '
        f'title="Average over all span decisions">'
        f'<span class="confidence-fill" style="width:{avg_conf}%"></span>'
        f'</span> '
        f'<span class="confidence-pct conf-{conf_class}">{avg_conf}%</span>'
        + (
            f' <span style="color:var(--grey);font-size:.8rem;">'
            f'({low_conf} low-confidence)</span>'
            if low_conf else ''
        )
        + f'</dd>'
    )
    for key, count in sorted(result["buckets"].items()):
        rows.append(
            f'<dt>{html.escape(key)}</dt><dd>{count} word(s)</dd>'
        )
    if result.get("math_objects"):
        rows.append(
            f'<dt>Math objects</dt><dd>{result["math_objects"]} (excluded)</dd>'
        )
    if document.drawings:
        rows.append(
            f'<dt>Drawings</dt><dd>{document.drawings} '
            f'({document.drawings_with_text} contain text)</dd>'
        )
    if document.text_boxes:
        rows.append(
            f'<dt>Text boxes</dt><dd>{len(document.text_boxes)}</dd>'
        )
    return "".join(rows)


def _tables_breakdown_html(result: dict) -> str:
    if not result.get("tables"):
        return ""
    rows = []
    for t in result["tables"]:
        chosen_class = (
            "table-chosen-count" if t["answer"] == "count_all"
            else "table-chosen-exclude"
        )
        answer_label = {
            "count_all": "counted (words only)",
            "exclude_all": "excluded whole",
            "headers_only": "headers only",
            "unresolved": "unresolved",
        }.get(t["answer"], t["answer"])
        evidence = t.get("evidence") or {}
        why = ""
        if evidence:
            why = (f' <span class="table-evidence">prose '
                   f'{evidence.get("prose", 0) * 100:.0f}% · numbers '
                   f'{evidence.get("numeric", 0) * 100:.0f}% · operators '
                   f'{evidence.get("operators", 0) * 100:.0f}%</span>')
        rows.append(
            f'<tr><td>Table {t["index"]}</td>'
            f'<td>{html.escape(t["suggestion"])}{why}</td>'
            f'<td class="{chosen_class}">{html.escape(answer_label)}</td>'
            f'<td>{t["counted"]}</td>'
            f'<td>{t["excluded"]}</td></tr>'
        )
    return (
        "<div class='panel'><h2>Tables "
        "<span class='badge badge-info'>per-table breakdown</span></h2>"
        "<table><tr><th>#</th><th>Suggestion</th><th>Chosen</th>"
        "<th>Counted</th><th>Excluded</th></tr>"
        + "".join(rows) + "</table></div>"
    )


def _table_override_payload(document: Document) -> dict:
    """Serialize table-level toggle state for the 'Save overrides' JSON."""
    out = {}
    for table in document.tables:
        if table.answer is None:
            continue
        out[str(table.table_index)] = table.answer.value
    return out

# ---------------------------------------------------------------------------
# Decision panels: sections, footnotes, citations
#
# These are the parts of the document that used to need a terminal prompt.
# Each row is a Count/Exclude control; the page posts the whole state back
# to the local server, which recomputes and saves.
# ---------------------------------------------------------------------------

_REGION_LABELS = {
    Region.TITLE_PAGE: "Title page",
    Region.CONTENTS: "Contents",
    Region.ABSTRACT: "Abstract",
    Region.REFERENCES: "References",
    Region.APPENDIX: "Appendix",
}


def _countable_words(block) -> int:
    """Words in a block that would count if its region were counted.

    Spans in an excluded region carry an R-REGION exclude record, so
    "how many words is this section" cannot be read from the decisions;
    it comes from each span's own classification (numbers, symbols and
    citations still do not count).
    """
    count = 0
    for span in block.spans:
        dec = span.decision_record
        if dec.decision.value == "count":
            count += 1
        elif (dec.rule_id == "R-REGION"
              and span.span_type.value in ("word", "unit", "abbreviation")):
            count += 1
    return count


def _sections_html(document: Document) -> str:
    runs: list[dict] = []
    prev_region = None
    prev_decision = None

    for block in document.blocks:
        if block.region not in _REGION_LABELS:
            prev_region = None
            continue
        decision = block.region_record.decision.value
        # Consecutive blocks in the same region/decision are one run.
        # Requiring contiguous block_index split a section whenever a
        # table (which has its own insertion index) sat between blocks.
        if prev_region == block.region and prev_decision == decision:
            run = runs[-1]
            run["blocks"].append(block.block_index)
            run["words"] += _countable_words(block)
        else:
            runs.append({
                "region": block.region,
                "decision": decision,
                "blocks": [block.block_index],
                "words": _countable_words(block),
            })
        prev_region = block.region
        prev_decision = decision

    if not runs:
        return ""

    rows = []
    for run in runs:
        label = _REGION_LABELS[run["region"]]
        state = "counted" if run["decision"] == "count" else "excluded"
        blocks_attr = ",".join(str(i) for i in run["blocks"])
        rows.append(
            f'<li class="decision-row" data-region-blocks="{blocks_attr}" '
            f'data-words="{run["words"]}" '
            f'data-original-decision="{run["decision"]}">'
            f'<span class="decision-name">{html.escape(label)}'
            f'<span class="muted"> — {len(run["blocks"])} block(s), '
            f'{run["words"]} word(s)</span></span>'
            f'<span class="decision-state" data-state="{state}">{state}</span>'
            f'<button type="button" class="chip-btn" '
            f'data-region-choice="count">Count</button>'
            f'<button type="button" class="chip-btn" '
            f'data-region-choice="exclude">Exclude</button>'
            f'</li>'
        )

    return (
        '<div class="panel decision-panel" id="sections-panel">'
        '<h2>Sections <span class="badge badge-info">count or exclude</span></h2>'
        '<p class="panel-help">Title pages, contents, abstracts and reference '
        'lists are excluded by default. Count one if your task requires it.'
        '</p>'
        f'<ul class="decision-list">{"".join(rows)}</ul>'
        '</div>'
    )


def _footnote_words(fn) -> int:
    counted = 0
    for tok in tokenize(fn.text):
        _, rec = classify_span(tok)
        if rec.decision == Decision.COUNT:
            counted += 1
    return counted


def _footnotes_html(document: Document) -> str:
    if not document.footnotes:
        return ""

    rows = []
    for fn in document.footnotes:
        counted = _footnote_words(fn)
        is_counted = fn.answer == "count"
        state = "counted" if is_counted else "excluded"
        suggestion = fn.suggestion
        label = "Endnote" if fn.kind == "endnote" else "Footnote"
        rows.append(
            f'<li class="decision-row" data-footnote-id="{html.escape(fn.uid)}" '
            f'data-original-decision="{state}" data-words="{counted}">'
            f'<span class="decision-name">{label} {html.escape(fn.footnote_id)}'
            f'<span class="muted"> — {fn.kind}, suggested {suggestion}, '
            f'{counted} countable word(s)</span></span>'
            f'<span class="decision-state" data-state="{state}">{state}</span>'
            f'<button type="button" class="chip-btn" '
            f'data-footnote-choice="count">Count</button>'
            f'<button type="button" class="chip-btn" '
            f'data-footnote-choice="exclude">Exclude</button>'
            f'<span class="decision-quote">{html.escape(fn.text[:200])}</span>'
            f'</li>'
        )

    return (
        '<div class="panel decision-panel" id="footnotes-panel">'
        '<h2>Footnotes and endnotes '
        '<span class="badge badge-info">bibliographic or commentary</span></h2>'
        '<p class="panel-help">A footnote counts unless it is purely a '
        'bibliographic reference.</p>'
        f'<ul class="decision-list">{"".join(rows)}</ul>'
        '</div>'
    )


def _citations_html(document: Document) -> str:
    if not document.citations:
        return ""

    rows = []
    for citation in document.citations:
        words = len(tokenize(citation.text))
        source = "auto-detected" if citation.source == "auto" else "added manually"
        rows.append(
            f'<li class="decision-row" data-citation="{html.escape(citation.text)}" '
            f'data-words="{words}">'
            f'<span class="decision-name">{html.escape(citation.text)}'
            f'<span class="muted"> — {words} word(s), {source}, '
            f'excluded</span></span>'
            f'<span class="decision-state" data-state="excluded">excluded</span>'
            f'<button type="button" class="chip-btn" '
            f'data-citation-choice="count">This counts</button>'
            f'</li>'
        )

    return (
        '<div class="panel decision-panel" id="citations-panel">'
        '<h2>In-text citations '
        '<span class="badge badge-info">APA 7</span></h2>'
        '<p class="panel-help">Citations do not count. If the detector caught '
        'something that is not a citation (a figure label, a year in prose), '
        'click "This counts".</p>'
        f'<ul class="decision-list">{"".join(rows)}</ul>'
        '</div>'
    )


# ---------------------------------------------------------------------------
# Top-level builders
# ---------------------------------------------------------------------------

def build_html_preview(document: Document, result: dict,
                       server_url: str | None = None,
                       server_token: str | None = None) -> str:
    body = []
    cite_map = _citation_ranges(document)
    for kind, obj in interleaved_items(document):
        if kind == "block":
            body.append(_block_html(
                obj, cite_map.get(obj.block_index),
            ))
        else:
            body.append(_table_html(obj, cite_map))
    body_html = "\n".join(body) or "<p><em>(No content)</em></p>"

    # Confidence summary (shown in the FINAL WORD COUNT panel)
    avg_conf, low_conf, _ = _confidence_summary(document)
    reading_minutes = _reading_minutes(result)
    fragments = build_analysis_fragments(document, result)
    summary_json = json.dumps(fragments["summary"]).replace("</", "<\\/")

    return _fill(_template(), {
        "filename": html.escape(document.filename or ""),
        "version": html.escape(__version__),
        "total": str(result["total"]),
        "banner_html": fragments["banner"],
        "stats_rows": fragments["stats_rows"],
        "statistics_html": fragments["statistics"],
        "body_html": body_html,
        "additional_panels": fragments["tables"],
        "notices_html": fragments["notices"],
        "sections_html": fragments["sections"],
        "footnotes_html": fragments["footnotes"],
        "citations_html": fragments["citations"],
        "server_url": json.dumps(server_url or ""),
        "server_token": json.dumps(server_token or ""),
        "summary_json": summary_json,
        "original_total": str(result["total"]),
        "reading_minutes": str(reading_minutes),
        "avg_confidence": str(avg_conf),
        "table_answers": json.dumps(_table_override_payload(document)),
    })


def write_html_preview(document: Document, result: dict,
                       output_path: str | None = None,
                       open_browser: bool = True,
                       server_url: str | None = None) -> str:
    html_text = build_html_preview(document, result, server_url=server_url)
    if output_path is None:
        base = os.path.splitext(document.filename or "preview")[0]
        output_path = f"{base}_qcaa_preview.html"
    try:
        Path(output_path).write_text(html_text, encoding="utf-8")
    except OSError as exc:
        # A read-only/locked folder must not throw away a finished count.
        print(f"warning: could not write {output_path}: {exc}",
              file=sys.stderr)
        return ""
    if open_browser:
        _open_in_browser(Path(output_path))
    return output_path


def _open_in_browser(path: Path) -> bool:
    """Open a local file in the default browser.

    The path must go through Path.as_uri(): hand-building "file://" plus
    os.path.abspath() gives "file://C:\\Users\\..." which is not a valid
    URI -- the drive letter is parsed as the host, the separators are
    backslashes, and any space in the path is unencoded. Some handlers
    salvage it and some reject it silently, so the same call can open or
    do nothing depending on the interpreter.

    os.startfile() is the fallback: it hands the file to the shell, which
    uses the normal .html association and ignores webbrowser's
    registry-derived handler list entirely.
    """
    try:
        import webbrowser
        if webbrowser.open(path.resolve().as_uri()):
            return True
    except Exception as exc:  # noqa: BLE001 - never let previewing fail
        print(f"warning: browser launch failed: {exc}", file=sys.stderr)

    try:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return True
    except (OSError, AttributeError) as exc:
        print(f"warning: could not open {path}: {exc}", file=sys.stderr)
        return False