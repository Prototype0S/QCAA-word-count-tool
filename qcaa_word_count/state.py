"""Save and load decisions across runs.

SAVE FORMAT (version 3; versions 1 and 2 still load)
----------------------------------------------------
    {
      "version": 3,
      "filename": "<basename of the .docx>",
      "docx_mtime": <float>,
      "total_at_save": <int>,
      "blocks": [
        {
          "text_hash": "<sha1[:16]>",
          "region": "<Region.value>",
          "occurrence": <int>,
          "decision": "count" | "exclude",
          "rule_id": "...",
          "reason": "..."
        }, ...
      ],
      "tables": [...],      # keyed by table hash + occurrence
      "footnotes": [...],   # keyed by Footnote.uid ("footnote:1")
      "spans": {...},       # per-word overrides, "block_index:char_start"
      "citations_manual": [...],
      "sections": [...]
    }

Block identity is (text_hash, region, occurrence) where `occurrence`
disambiguates identical blocks in the same region (e.g. two "Figure 1"
captions in the body). Old saves (version 1, no region/occurrence)
still load, with a one-off message.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from collections import defaultdict
from pathlib import Path
from typing import Optional

from .helpers import apply_span_decisions_for_block
from .model import (
    Block, Citation, Decision, DecisionRecord, Document, Region, Table,
    TableAnswer,
)
from .tables import apply_table_answer

SAVE_VERSION = 3


def _hash_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _table_hash(table: Table) -> str:
    chunks = []
    for row in table.rows:
        for cell in row:
            chunks.append(cell.text)
    return _hash_text("||".join(chunks))


def _footnote_hash(fn) -> str:
    return _hash_text(fn.text)


def default_save_path(docx_path: str) -> str:
    base = os.path.splitext(docx_path)[0]
    return f"{base}_qcaa_decisions.json"


def save_decisions(document: Document, docx_path: str,
                   save_path: Optional[str] = None,
                   total: Optional[int] = None) -> str:
    if save_path is None:
        save_path = default_save_path(docx_path)

    # Build (text_hash, region) -> occurrence index over *every* block,
    # not just the overridden ones. Save and load must count the same
    # population, otherwise overriding the second of two identical
    # paragraphs restored onto the first.
    occurrence_of: dict[int, int] = {}
    seen_count: dict[tuple[str, str], int] = defaultdict(int)
    for b in document.blocks:
        key = (_hash_text(b.text), b.region.value)
        occurrence_of[id(b)] = seen_count[key]
        seen_count[key] += 1

    blocks = []
    for b in document.blocks:
        if b.region_record.source != "manual":
            continue
        blocks.append({
            "text_hash": _hash_text(b.text),
            "region": b.region.value,
            "occurrence": occurrence_of[id(b)],
            "decision": b.region_record.decision.value,
            "rule_id": b.region_record.rule_id,
            "reason": b.region_record.reason,
        })

    tables = []
    table_seen: dict[str, int] = defaultdict(int)
    for t in document.tables:
        h = _table_hash(t)
        occurrence = table_seen[h]
        table_seen[h] += 1
        # Only a human answer (or a decision loaded from a previous save)
        # is persisted. A tool suggestion or an include-everything default
        # must be recomputed, not frozen into the next review.
        if t.answer is None or t.answer_record.source != "manual":
            continue
        tables.append({
            "text_hash": h,
            "occurrence": occurrence,
            "answer": t.answer.value,
            "source": t.answer_record.source,
        })

    footnotes = []
    for fn in document.footnotes:
        # Same rule as tables: a suggestion or blanket default is not a
        # saved user decision.
        if fn.answer is None or fn.answer_record.source != "manual":
            continue
        footnotes.append({
            "uid": fn.uid,
            "footnote_id": fn.footnote_id,
            "kind": fn.kind,
            "text_hash": _footnote_hash(fn),
            "answer": fn.answer,
            "source": fn.answer_record.source,
        })

    citations_manual = [
        {"text": c.text, "occurrences": c.occurrences}
        for c in document.citations if c.source == "manual"
    ]

    # Individual word toggles from the browser. Tables restore their own
    # spans from the table answer, so only explicit per-word overrides
    # are stored here.
    spans = {}
    for block in document.blocks:
        for span in block.spans:
            rec = span.decision_record
            if rec.source != "manual" or rec.rule_id != "I-USER-OVERRIDE":
                continue
            spans[f"{span.source.block_index}:{span.source.char_start}"] = (
                rec.decision.value
            )
    for table in document.tables:
        for cell in table.iter_cells():
            for span in cell.spans:
                rec = span.decision_record
                if rec.source != "manual" or rec.rule_id != "I-USER-OVERRIDE":
                    continue
                spans[f"{span.source.block_index}:{span.source.char_start}"] = (
                    rec.decision.value
                )

    payload = {
        "version": SAVE_VERSION,
        "filename": document.filename,
        "docx_mtime": _safe_mtime(docx_path),
        "total_at_save": total if total is not None else 0,
        "blocks": blocks,
        "tables": tables,
        "footnotes": footnotes,
        "citations_manual": citations_manual,
        "spans": spans,
        "sections": getattr(document, "_sections_snapshot", []),
    }

    atomic_write_text(save_path, json.dumps(payload, indent=2,
                                            ensure_ascii=False))
    return save_path


_SAVE_LOCK = threading.Lock()


def atomic_write_text(path: str, text: str) -> None:
    """Write via a unique temp file + replace.

    An interrupted save must not truncate the decisions file (a
    half-written JSON file loads as "no saved decisions", losing the
    whole review). The temp name is unique per write: two tabs, or the
    page's sendBeacon on unload, can save at the same time, and a fixed
    ``.tmp`` name let one writer replace the file while the other was
    still writing to it.
    """
    target = Path(path)
    with _SAVE_LOCK:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=target.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.remove(tmp_name)
            except OSError:
                pass
            raise


def load_decisions(document: Document, load_path: str,
                   docx_path: str | None = None) -> dict:
    stats = {"restored": 0, "skipped": 0, "mismatched": 0,
             "loaded": False, "docx_changed": False}

    try:
        payload = json.loads(Path(load_path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return stats
    if not isinstance(payload, dict):
        return stats

    version = payload.get("version")
    if version not in (1, 2, 3):
        return stats

    stats["loaded"] = True

    # The decisions file records the .docx modification time. If the
    # document has been edited since, block hashes and per-word offsets
    # may no longer line up, so say so instead of applying stale choices
    # silently.
    saved_mtime = payload.get("docx_mtime") or 0.0
    if docx_path and os.path.isfile(docx_path):
        current = _safe_mtime(docx_path)
        if saved_mtime and abs(current - saved_mtime) > 1.0:
            stats["docx_changed"] = True

    if version == 1:
        _load_v1_blocks(document, payload, stats)
    else:
        _load_v2_blocks(document, payload, stats)

    _load_tables(document, payload, stats)
    _load_footnotes(document, payload, stats)

    for saved in payload.get("citations_manual", []):
        document.citations.append(Citation(
            text=saved["text"],
            occurrences=saved.get("occurrences", 0),
            source="manual",
        ))

    # Span-level overrides go last: restoring a block or table answer
    # reclassifies spans, which would otherwise wipe them.
    _load_spans(document, payload, stats)

    return stats


def _load_spans(document: Document, payload: dict, stats: dict) -> None:
    """Restore per-word toggles from the browser preview."""
    saved = payload.get("spans") or {}
    if not isinstance(saved, dict) or not saved:
        return

    by_id: dict[str, object] = {}
    for block in document.blocks:
        for span in block.spans:
            by_id[f"{span.source.block_index}:{span.source.char_start}"] = span
    for table in document.tables:
        for cell in table.iter_cells():
            for span in cell.spans:
                by_id[f"{span.source.block_index}:{span.source.char_start}"] = span

    for key, want in saved.items():
        span = by_id.get(key)
        if span is None or want not in ("count", "exclude"):
            stats["skipped"] += 1
            continue
        span.decision_record = DecisionRecord(
            decision=Decision.COUNT if want == "count" else Decision.EXCLUDE,
            rule_id="I-USER-OVERRIDE",
            confidence=1.0,
            reason="Restored per-word toggle from the HTML preview",
            source="manual",
        )
        stats["restored"] += 1


def _apply_block_decision(block: Block, decision: Decision,
                          rule_id: str, reason: str) -> None:
    block.region_record = DecisionRecord(
        decision=decision,
        rule_id=rule_id or "MANUAL",
        confidence=1.0,
        reason=reason or "Restored from saved decisions",
        source="manual",
    )
    # Re-classify spans so the count reflects the restored decision.
    # Without this, a restored "count this References block" would
    # still have its spans marked R-REGION (excluded).
    apply_span_decisions_for_block(block)


def _load_v1_blocks(document: Document, payload: dict, stats: dict) -> None:
    """Legacy: hash-only matching. Same collision behaviour as before."""
    blocks_by_hash: dict[str, Block] = {}
    for b in document.blocks:
        h = _hash_text(b.text)
        if h not in blocks_by_hash:
            blocks_by_hash[h] = b

    for saved in _saved_list(payload, "blocks"):
        if not isinstance(saved, dict):
            stats["skipped"] += 1
            continue
        h = saved.get("text_hash")
        if not h or h not in blocks_by_hash:
            stats["skipped"] += 1
            continue
        if _is_legacy_auto_block(saved):
            stats["skipped"] += 1
            continue
        block = blocks_by_hash.pop(h)
        try:
            decision = Decision(saved["decision"])
        except (KeyError, ValueError):
            stats["skipped"] += 1
            continue
        _apply_block_decision(
            block, decision, saved.get("rule_id"), saved.get("reason"),
        )
        stats["restored"] += 1


# Reasons written by older include-everything runs. Those decisions were
# stored as "manual" by mistake; they must not suppress a later review's
# own suggestion (an appendix was the common case). Explicit per-item
# "user chose include everything" reasons are deliberately not matched.
_LEGACY_AUTO_REASONS = frozenset({
    "Auto-accepted (--default)",
    "Auto-accepted text box",
})


def _is_legacy_auto_block(saved: dict) -> bool:
    return str(saved.get("reason") or "") in _LEGACY_AUTO_REASONS


def _occurrence(value) -> int | None:
    """A saved occurrence index, or None if the file holds nonsense.

    A hand-edited or truncated file can carry a string, a bool or a
    negative number. "occurrence": "0" used to raise TypeError and kill
    the run; -1 silently restored the decision onto the *last*
    duplicate instead of the intended block.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _saved_list(payload: dict, key: str) -> list:
    value = payload.get(key)
    return value if isinstance(value, list) else []


def _load_v2_blocks(document: Document, payload: dict, stats: dict) -> None:
    """New: match by (text_hash, region, occurrence)."""
    from collections import defaultdict
    blocks_by_key: dict[tuple[str, str], list[Block]] = defaultdict(list)
    for b in document.blocks:
        key = (_hash_text(b.text), b.region.value)
        blocks_by_key[key].append(b)

    for saved in _saved_list(payload, "blocks"):
        if not isinstance(saved, dict):
            stats["skipped"] += 1
            continue
        h = saved.get("text_hash")
        region = saved.get("region")
        if not h or not region:
            stats["skipped"] += 1
            continue
        if _is_legacy_auto_block(saved):
            stats["skipped"] += 1
            continue
        key = (h, region)
        candidates = blocks_by_key.get(key, [])
        occurrence = _occurrence(saved.get("occurrence", 0))
        if occurrence is None or occurrence >= len(candidates):
            stats["skipped"] += 1
            continue
        block = candidates[occurrence]
        try:
            decision = Decision(saved["decision"])
        except (KeyError, ValueError):
            stats["skipped"] += 1
            continue
        _apply_block_decision(
            block, decision, saved.get("rule_id"), saved.get("reason"),
        )
        stats["restored"] += 1


def _load_tables(document: Document, payload: dict, stats: dict) -> None:
    tables_by_hash: dict[str, list[Table]] = defaultdict(list)
    for t in document.tables:
        tables_by_hash[_table_hash(t)].append(t)

    for saved in _saved_list(payload, "tables"):
        if not isinstance(saved, dict):
            stats["skipped"] += 1
            continue
        h = saved.get("text_hash")
        if not h or h not in tables_by_hash:
            stats["skipped"] += 1
            continue
        # Files written before the source field existed are assumed to be
        # human answers; a tool/default source is never authoritative.
        if saved.get("source", "manual") != "manual":
            stats["skipped"] += 1
            continue
        candidates = tables_by_hash[h]
        occurrence = _occurrence(saved.get("occurrence", 0))
        if occurrence is None or occurrence >= len(candidates):
            stats["skipped"] += 1
            continue
        # Index by occurrence so two identical tables each get their own
        # answer instead of both taking the first one.
        table = candidates[occurrence]
        try:
            answer = TableAnswer(saved["answer"])
        except (KeyError, ValueError):
            stats["skipped"] += 1
            continue
        table.answer = answer
        apply_table_answer(
            table, answer,
            reason="Restored from saved decisions",
            source="manual",
        )
        stats["restored"] += 1


def _load_footnotes(document: Document, payload: dict, stats: dict) -> None:
    fns_by_uid = {fn.uid: fn for fn in document.footnotes}
    for saved in _saved_list(payload, "footnotes"):
        if not isinstance(saved, dict):
            stats["skipped"] += 1
            continue
        uid = saved.get("uid")
        if not isinstance(uid, str):
            # Older saves stored only the bare id, which is ambiguous
            # between footnotes and endnotes; assume a footnote.
            kind = saved.get("kind") or "footnote"
            fid = saved.get("footnote_id")
            uid = f"{kind}:{fid}" if isinstance(fid, (int, str)) and fid else None
        if uid not in fns_by_uid:
            stats["skipped"] += 1
            continue
        if saved.get("source", "manual") != "manual":
            stats["skipped"] += 1
            continue
        fn = fns_by_uid[uid]
        if _footnote_hash(fn) != saved.get("text_hash"):
            stats["mismatched"] += 1
            continue
        answer = saved.get("answer")
        if answer not in ("count", "exclude"):
            stats["skipped"] += 1
            continue
        fn.answer = answer
        # Mark it manual so a later save keeps the restored human answer.
        fn.answer_record = DecisionRecord(
            decision=(Decision.COUNT if answer == "count"
                      else Decision.EXCLUDE),
            rule_id="F-RESTORED",
            confidence=1.0,
            reason="Restored from saved decisions",
            source="manual",
        )
        stats["restored"] += 1


def _safe_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0