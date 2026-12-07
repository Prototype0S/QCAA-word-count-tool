"""Decision-log export (JSON and CSV).

The audit log must cover every span the count looked at, not just body
paragraphs: table-cell spans and footnote tokens are part of the total
and therefore part of the justification.
"""
from __future__ import annotations

import csv
import io
import json

from ..helpers import classify_span, make_spans_for_text
from ..model import Document, Footnote


def _span_payload(span) -> dict:
    return {
        "text": span.text,
        "type": span.span_type.value,
        "decision": span.decision_record.decision.value,
        "rule": span.decision_record.rule_id,
        "reason": span.decision_record.reason,
        "tags": sorted(span.tags),
    }


def _footnote_spans(fn: Footnote) -> list[dict]:
    """Token decisions for one footnote, mirroring ``count_words``."""
    out = []
    for span in make_spans_for_text(fn.text, block_index=-1):
        span_type, rec = classify_span(span.text)
        if fn.answer == "count":
            decision, rule, reason = (
                rec.decision.value, rec.rule_id, rec.reason,
            )
        elif fn.answer == "exclude":
            decision, rule, reason = (
                "exclude", "F-BIBLIOGRAPHIC",
                "Bibliographic footnote excluded by QCAA rules",
            )
        else:
            decision, rule, reason = (
                "undecided", None, "Footnote decision was not resolved",
            )
        out.append({
            "text": span.text,
            "type": span_type.value,
            "decision": decision,
            "rule": rule,
            "reason": reason,
            "tags": sorted(span.tags),
        })
    return out


def export_decisions(document: Document, result: dict, format: str = "json") -> str:
    payload = {
        "filename": document.filename,
        "total": result["total"],
        "buckets": result["buckets"],
        "blocks": [
            {
                "index": b.block_index,
                "type": b.block_type.value,
                "region": b.region.value,
                "region_decision": b.region_record.decision.value,
                "region_rule": b.region_record.rule_id,
                "text": b.text,
                "spans": [_span_payload(s) for s in b.spans],
            }
            for b in document.blocks
        ],
        "tables": [
            {
                "index": t.table_index + 1,
                "suggestion": t.suggestion.value,
                "answer": t.answer.value if t.answer else None,
                "header_row": t.header_row_index,
                "cells": [
                    {
                        "row": r_idx,
                        "col": c_idx,
                        "block_index": cell.block_index,
                        "text": cell.text,
                        "spans": [_span_payload(s) for s in cell.spans],
                    }
                    for r_idx, row in enumerate(t.rows)
                    for c_idx, cell in enumerate(row)
                ],
            }
            for t in document.tables
        ],
        "citations": [
            {"text": c.text, "occurrences": c.occurrences,
             "source": c.source, "pattern": c.pattern_name}
            for c in document.citations
        ],
        "footnotes": [
            {"uid": f.uid, "id": f.footnote_id, "kind": f.kind, "text": f.text,
             "suggestion": f.suggestion, "answer": f.answer,
             "spans": _footnote_spans(f)}
            for f in document.footnotes
        ],
    }
    if format == "json":
        return json.dumps(payload, indent=2, ensure_ascii=False)
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["block_index", "span_text", "span_type",
                    "decision", "rule", "reason", "location"])

        def row(block_index, span, location):
            w.writerow([
                block_index, span.text, span.span_type.value,
                span.decision_record.decision.value,
                span.decision_record.rule_id,
                span.decision_record.reason or "",
                location,
            ])

        for b in document.blocks:
            for s in b.spans:
                row(b.block_index, s, "block")
        for t in document.tables:
            for r_idx, table_row in enumerate(t.rows):
                for c_idx, cell in enumerate(table_row):
                    location = (f"table {t.table_index + 1} "
                                f"r{r_idx}c{c_idx}")
                    for s in cell.spans:
                        row(cell.block_index, s, location)
        for fn in document.footnotes:
            location = f"{fn.kind} {fn.footnote_id}"
            for saved in _footnote_spans(fn):
                w.writerow([
                    -1, saved["text"], saved["type"], saved["decision"],
                    saved["rule"], saved["reason"] or "", location,
                ])
        return buf.getvalue()
    return ""
