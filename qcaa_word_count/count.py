"""Walk the decision map and produce a total."""
from __future__ import annotations

from collections import defaultdict

from .helpers import classify_span, make_spans_for_text
from .model import Decision, Document, Region, Table


def _table_is_excluded(document: Document, table: Table) -> bool:
    """True if the table lives in a region QCAA excludes wholesale.

    Uses ``table.region`` (assigned by ``regions.assign_table_regions``)
    instead of the old block-index comparison, which relied on the
    synthetic 100_000+ indices given to table cells.

    Appendixes are special: the region itself isn't excluded, but the
    resolver may have decided to exclude it. Every appendix block is
    asked, not just the first: a user who counted part of an appendix
    (a heading block, say) used to have every table under it excluded
    because the first block happened to be an excluded one.
    """
    if table.region in (Region.TITLE_PAGE, Region.CONTENTS,
                        Region.ABSTRACT, Region.REFERENCES):
        return True
    if table.region == Region.APPENDIX:
        decisions = {
            block.region_record.decision
            for block in document.blocks
            if block.region == Region.APPENDIX
        }
        return bool(decisions) and decisions == {Decision.EXCLUDE}
    return False


def count_words(document: Document) -> dict:
    buckets: dict[str, int] = defaultdict(int)
    bucket_samples: dict[str, list[str]] = defaultdict(list)
    total = 0
    table_summary = []
    citation_summary = {"auto": 0, "auto_words": 0, "manual": 0, "manual_words": 0}
    footnote_summary = {"counted": 0, "counted_words": 0,
                        "excluded": 0, "excluded_words": 0}
    total_math_objects = 0
    unresolved_footnotes = 0
    # Words that no rule decided and no answer covered. They must never
    # be silently dropped: an unresolved block used to contribute 0 to
    # the total with nothing but a bucket entry, which looked like an
    # undercount.
    unresolved_spans = 0

    for block in document.blocks:
        total_math_objects += block.math_object_count
        dec = block.region_record.decision

        if dec == Decision.EXCLUDE:
            # Respect manual span overrides inside otherwise-excluded
            # blocks. If every span is auto-excluded, take the fast path
            # (whole block to a bucket). If any span was toggled to
            # count in the HTML preview, fall through and process
            # span-by-span so the toggled ones are honoured.
            has_manual_count = any(
                s.decision_record.source == "manual"
                and s.decision_record.decision == Decision.COUNT
                for s in block.spans
            )
            if not has_manual_count:
                rule = block.region_record.rule_id or "R-REGION"
                buckets[f"excluded:{rule}"] += len(block.spans)
                continue

        if dec in (Decision.FLAG, Decision.UNDECIDED):
            buckets[f"flagged:{block.region.value}"] += len(block.spans)
            unresolved_spans += len(block.spans)
            continue

        for span in block.spans:
            if span.decision_record.decision == Decision.COUNT:
                total += 1
            else:
                key = f"excluded:{span.decision_record.rule_id or 'unknown'}"
                buckets[key] += 1
                if len(bucket_samples[key]) < 5:
                    bucket_samples[key].append(span.text)
                if span.decision_record.rule_id == "I-CITATION":
                    if "citation:manual" in span.tags:
                        citation_summary["manual_words"] += 1
                    else:
                        citation_summary["auto_words"] += 1

    for table in document.tables:
        if _table_is_excluded(document, table):
            n_cells = sum(len(c.spans) for c in table.iter_cells())
            table_summary.append({
                "index": table.table_index + 1,
                "suggestion": table.suggestion.value,
                "answer": "excluded (region)",
                "counted": 0,
                "excluded": n_cells,
            })
            buckets["table:excluded (in excluded region)"] += n_cells
            continue

        counted = excluded = 0
        for cell in table.iter_cells():
            total_math_objects += cell.math_object_count
            for span in cell.spans:
                span_dec = span.decision_record.decision
                if span_dec == Decision.COUNT:
                    total += 1
                    counted += 1
                elif span_dec in (Decision.FLAG, Decision.UNDECIDED):
                    unresolved_spans += 1
                else:
                    excluded += 1
        answer_label = table.answer.value if table.answer else "unresolved"
        table_summary.append({
            "index": table.table_index + 1,
            "suggestion": table.suggestion.value,
            "confidence": round(table.suggestion_confidence, 3),
            "evidence": dict(getattr(table, "evidence", {}) or {}),
            "answer": answer_label,
            "counted": counted,
            "excluded": excluded,
        })
        if excluded:
            buckets[f"table:{answer_label}"] += excluded

    for fn in document.footnotes:
        # Same tokenisation as body text: one span per whitespace-
        # delimited token. Using a second, different tokenizer here made
        # a footnote's word count disagree with the same sentence in the
        # body (punctuation-only tokens were dropped by one and not the
        # other).
        spans = make_spans_for_text(fn.text, block_index=-1)
        if fn.answer == "count":
            counted = 0
            for span in spans:
                _, rec = classify_span(span.text)
                if rec.decision == Decision.COUNT:
                    counted += 1
                else:
                    key = f"excluded:footnote-{rec.rule_id or 'unknown'}"
                    buckets[key] += 1
                    if len(bucket_samples[key]) < 5:
                        bucket_samples[key].append(span.text)
            total += counted
            footnote_summary["counted"] += 1
            footnote_summary["counted_words"] += counted
        elif fn.answer == "exclude":
            # Report countable words, not raw tokens: a bibliographic note
            # full of years/pages would otherwise claim far more "words"
            # than the same note would add if it were counted.
            countable = sum(
                1 for span in spans
                if classify_span(span.text)[1].decision == Decision.COUNT
            )
            buckets["footnotes (bibliographic)"] += countable
            footnote_summary["excluded"] += 1
            footnote_summary["excluded_words"] += countable
        else:
            unresolved_footnotes += 1
            unresolved_spans += len(spans)
            buckets["footnotes (unresolved — not counted)"] += len(spans)

    citation_summary["auto"] = sum(1 for c in document.citations if c.source == "auto")
    citation_summary["manual"] = sum(1 for c in document.citations if c.source == "manual")

    return {
        "total": total,
        "buckets": dict(buckets),
        "bucket_samples": dict(bucket_samples),
        "tables": table_summary,
        "citations": citation_summary,
        "footnotes": footnote_summary,
        "math_objects": total_math_objects,
        "unresolved_footnotes": unresolved_footnotes,
        "unresolved_spans": unresolved_spans,
        "stated_count": None,
    }