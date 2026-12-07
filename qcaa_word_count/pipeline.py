"""The main pipeline: ingest → decisions → interactive → count → output."""
from __future__ import annotations

import copy
import functools
import os
import time

from .captions import detect_captions
from .citations import apply_citation_exclusions, collect_citations
from .count import count_words
from .diff import print_diff
from .footnotes import apply_footnote_suggestions, read_footnotes_from_docx
from .helpers import apply_span_decisions_for_block
from .ingest import ingest
from .interactive import resolve_all
from .model import Decision, DecisionRecord, Document, Region, TableAnswer
from .output import (
    bold, cyan, export_decisions, green, grey, print_ansi_preview,
    print_report, red, write_html_preview, yellow,
)
from .regions import (
    apply_regional_decisions, assign_table_regions, detect_regions,
)
from .state import default_save_path, load_decisions, save_decisions
from .stated import extract_stated_count
from .tables import apply_table_answer, classify_table


def _apply_span_decisions(document: Document) -> None:
    for block in document.blocks:
        apply_span_decisions_for_block(block)


def _apply_user_overrides(document: Document, overrides: dict) -> dict:
    """Apply decisions made in the interactive HTML preview.

    Accepts these override kinds (all optional):

      spans      {span_id: "count"|"exclude"}          individual words
      tables     {table_index: "count_all"|"exclude_all"|"headers_only"}
      blocks     {block_index: "count"|"exclude"}       captions, appendixes,
                                                        text boxes, whole regions
      footnotes  {footnote_id: "count"|"exclude"}
      citations_counted ["(Smith, 2020)", ...]          citations the user says
                                                        are NOT citations

    Also accepts the legacy shapes: {"overrides": {...}}, a flat
    {span_id: decision} dict, and {"spans": ..., "tables": ...} only.

    Returns counts of what was applied, for the caller to log.
    """
    stats = {"spans": 0, "tables": 0, "blocks": 0, "footnotes": 0,
             "citations": 0, "skipped": 0}
    if not overrides:
        return stats

    # Unwrap the legacy {"overrides": {...}} envelope.
    if "overrides" in overrides and not ("spans" in overrides or "tables" in overrides):
        overrides = overrides["overrides"]

    if ("spans" in overrides or "tables" in overrides or "blocks" in overrides
            or "footnotes" in overrides or "citations_counted" in overrides):
        span_overrides = overrides.get("spans") or {}
        table_overrides = overrides.get("tables") or {}
    else:
        span_overrides = overrides
        table_overrides = {}
    block_overrides = overrides.get("blocks") or {}
    footnote_overrides = overrides.get("footnotes") or {}
    citations_counted = overrides.get("citations_counted") or []

    # ---- Citations the user says should count -------------------------
    # Removing a citation is not enough: apply_citation_exclusions is
    # additive, so the spans it previously excluded must be reclassified
    # first, then the remaining citations re-applied.
    if citations_counted:
        wanted = {str(t).strip().lower() for t in citations_counted}
        before = len(document.citations)
        document.citations = [
            c for c in document.citations
            if c.text.strip().lower() not in wanted
        ]
        stats["citations"] = before - len(document.citations)
        _apply_span_decisions(document)
        for table in document.tables:
            if table.answer is not None:
                apply_table_answer(
                    table, table.answer, reason="Reapplied saved decision",
                    source=table.answer_record.source,
                )
        apply_citation_exclusions(document)

    # ---- Table overrides ---------------------------------------------
    # Apply these BEFORE span overrides: a table answer reclassifies every
    # cell span, so a per-word toggle inside the table would otherwise be
    # wiped. The preview treats a span override as the winner, and the
    # server must agree with it.
    for key, answer in table_overrides.items():
        if answer not in ("count_all", "exclude_all", "headers_only"):
            stats["skipped"] += 1
            continue
        try:
            table_idx = int(key)
        except (ValueError, TypeError):
            stats["skipped"] += 1
            continue
        table = next((t for t in document.tables if t.table_index == table_idx),
                     None)
        if table is None:
            stats["skipped"] += 1
            continue

        apply_table_answer(
            table, TableAnswer(answer),
            reason="User choice from HTML preview",
        )
        table.answer = TableAnswer(answer)
        stats["tables"] += 1

    # ---- Index every span by (block_index, char_start) ---------------
    spans_by_id: dict[str, object] = {}
    for block in document.blocks:
        for span in block.spans:
            sid = f"{span.source.block_index}:{span.source.char_start}"
            spans_by_id[sid] = span
    for table in document.tables:
        for cell in table.iter_cells():
            for span in cell.spans:
                sid = f"{span.source.block_index}:{span.source.char_start}"
                spans_by_id[sid] = span

    # ---- Span overrides ----------------------------------------------
    for key, want in span_overrides.items():
        if want not in ("count", "exclude"):
            stats["skipped"] += 1
            continue
        span = spans_by_id.get(key)
        if span is None and ":" not in key:
            for block in document.blocks:
                if block.region_record.decision == Decision.EXCLUDE:
                    continue
                for s in block.spans:
                    if s.text == key:
                        span = s
                        break
                if span is not None:
                    break
        if span is None:
            stats["skipped"] += 1
            continue
        span.decision_record = DecisionRecord(
            decision=Decision.COUNT if want == "count" else Decision.EXCLUDE,
            rule_id="I-USER-OVERRIDE",
            confidence=1.0,
            reason="User toggle from HTML preview",
            source="manual",
        )
        stats["spans"] += 1

    # ---- Block overrides (captions, appendixes, text boxes, regions) --
    if block_overrides:
        by_index = {b.block_index: b for b in document.blocks}
        for key, want in block_overrides.items():
            if want not in ("count", "exclude"):
                stats["skipped"] += 1
                continue
            try:
                block = by_index.get(int(key))
            except (ValueError, TypeError):
                block = None
            if block is None:
                stats["skipped"] += 1
                continue
            # Whole-region overrides arrive as one key per block; record
            # the first one that applies so the reason stays honest.
            if want == "count":
                block.region_record = DecisionRecord(
                    decision=Decision.COUNT,
                    rule_id="I-USER-BLOCK-OVERRIDE",
                    confidence=1.0,
                    reason="User counted this section in the HTML preview",
                    source="manual",
                )
                apply_span_decisions_for_block(block)
            else:
                block.region_record = DecisionRecord(
                    decision=Decision.EXCLUDE,
                    rule_id="I-USER-BLOCK-OVERRIDE",
                    confidence=1.0,
                    reason="User excluded this section in the HTML preview",
                    source="manual",
                )
            stats["blocks"] += 1

    # ---- Footnote overrides ------------------------------------------
    if footnote_overrides:
        by_uid = {fn.uid: fn for fn in document.footnotes}
        for key, want in footnote_overrides.items():
            if want not in ("count", "exclude"):
                stats["skipped"] += 1
                continue
            fn = by_uid.get(str(key))
            if fn is None:
                # Older override files keyed footnotes by the bare id.
                legacy = [f for f in document.footnotes
                          if f.footnote_id == str(key)]
                if len(legacy) == 1:
                    fn = legacy[0]
            if fn is None:
                stats["skipped"] += 1
                continue
            fn.answer = want  # type: ignore[assignment]
            fn.answer_record = DecisionRecord(
                decision=(Decision.COUNT if want == "count"
                          else Decision.EXCLUDE),
                rule_id="F-USER",
                confidence=1.0,
                reason="User choice from HTML preview",
                source="manual",
            )
            stats["footnotes"] += 1

    # ---- Citation exclusions must be re-applied ---------------------
    # count_all re-classifies cell spans, which can silently overwrite
    # I-CITATION decisions. The apply pass is safe to run multiple times
    # (it preserves I-USER-OVERRIDE and MANUAL spans), so we run it
    # unconditionally to catch any citations we just clobbered.
    if stats["tables"] or stats["blocks"]:
        apply_citation_exclusions(document)

    return stats


def _log_override_stats(stats: dict) -> None:
    parts = []
    for key, label in (("spans", "word"), ("tables", "table"),
                       ("blocks", "section"), ("footnotes", "footnote"),
                       ("citations", "citation")):
        n = stats.get(key) or 0
        if n:
            parts.append(f"{n} {label}{'s' if n != 1 else ''}")
    if parts:
        print(grey(f"  Applied your preview decisions: {', '.join(parts)}"))
    skipped = stats.get("skipped") or 0
    if skipped:
        print(grey(f"  ({skipped} decision(s) skipped — "
                   f"no longer present in the document)"))


def _default_html_path(docx_path: str) -> str:
    """Preview path when the user didn't pass --html-path: next to the .docx."""
    return f"{os.path.splitext(docx_path)[0]}_qcaa_preview.html"


_SAVE_WARNING_SHOWN = False
_DOCX_WARNING_SHOWN = False


def _save_or_warn(document: Document, path: str, total: int,
                  save: bool = True) -> bool:
    """Save decisions, but never let a write failure end the session.

    Writing next to the .docx fails on Windows when the file is open in
    another program, is read-only, is still being synced by OneDrive, or
    is blocked by antivirus. That used to raise ``PermissionError`` and
    throw away a finished review; the count is already correct, so warn
    once and carry on.
    """
    global _SAVE_WARNING_SHOWN
    if not save:
        return True
    save_path = default_save_path(path)
    last_error: OSError | None = None
    for attempt in range(2):
        try:
            save_decisions(document, path, total=total)
            _SAVE_WARNING_SHOWN = False
            return True
        except OSError as e:
            last_error = e
            if attempt == 0:
                time.sleep(0.4)   # a brief lock (sync/AV) often clears
    if not _SAVE_WARNING_SHOWN:
        _SAVE_WARNING_SHOWN = True
        print()
        print(yellow(f"  ⚠ Couldn't save your decisions to {save_path}"))
        print(grey(f"    {last_error}"))
        print(grey("    The count above is still correct — the choices just "
                   "won't be remembered\n    next time you open this "
                   "document."))
        print(grey("    Usually one of: the file is open in another program, "
                   "it's marked\n    read-only (right-click > Properties > "
                   "uncheck Read-only), OneDrive is\n    still syncing the "
                   "folder, or antivirus is blocking the write."))
        print(grey("    Saving next to the document is the only place the "
                   "tool writes; run with\n    --no-save if you don't need "
                   "the decisions remembered."))
        print()
    return False


def _prepare(path: str) -> Document:
    document = ingest(path)
    for table in document.tables:
        table.suggestion, table.suggestion_confidence = classify_table(table)
    detect_regions(document)
    assign_table_regions(document)
    apply_regional_decisions(document)
    _apply_span_decisions(document)
    detect_captions(document)
    document.footnotes = read_footnotes_from_docx(path)
    apply_footnote_suggestions(document)
    document.citations = collect_citations(document)
    apply_citation_exclusions(document)
    return document


@functools.lru_cache(maxsize=4)
def _prepare_cached(path: str, mtime_ns: int, size: int) -> Document:
    """Pristine parse for the preview's recompute path.

    Every click used to re-parse and re-classify the whole .docx. The
    cached document is never handed out directly: callers get a deepcopy
    so decision application cannot mutate the cache. The file's mtime and
    size are part of the key, so an edited document is re-parsed.
    """
    return _prepare(path)


def _prepare_copy(path: str) -> Document:
    stat = os.stat(path)
    return copy.deepcopy(_prepare_cached(
        os.path.abspath(path), stat.st_mtime_ns, stat.st_size,
    ))


def _print_summary_line(document: Document) -> None:
    math_total = sum(b.math_object_count for b in document.blocks)
    line = f"  {len(document.blocks)} paragraph(s), {len(document.tables)} table(s)"
    print(green(line))
    if math_total:
        print(grey(f"  {math_total} math object(s)"))
    if document.drawings:
        print(grey(f"  {document.drawings} drawing(s) "
                   f"({document.drawings_with_text} contain text)"))


def _print_region_debug(document: Document) -> None:
    if not os.environ.get("QCAA_DEBUG_REGIONS"):
        return
    print()
    print("Region assignments:")
    for i, b in enumerate(document.blocks):
        preview = b.text.strip()[:70].replace("\n", " ")
        print(f"  {i:>3}  {b.region.value:<12}  {preview}")
    print()


def run(path: str, *, mode: str = "interactive",
        auto_accept: bool = False,
        open_browser: bool = True,
        save: bool = True,
        load: bool = True,
        reset: bool = False,
        show_diff: bool = False,
        export_format: str | None = None,
        export_path: str | None = None,
        html_path: str | None = None,
        overrides: dict | None = None,
        serve: bool = True) -> int:
    """Run the tool. `mode` is one of:
        review, include-all, summary, preview, check

    With ``serve=True`` (the default) the ambiguous decisions are made in
    the HTML preview: a local server keeps the page and this process in
    sync, and every change is written straight to the decisions file.
    Odd decisions still fall back to the terminal prompts when
    ``--no-serve`` is used or the server cannot start.
    """
    if not os.path.isfile(path):
        print(red(f"Couldn't find a file at: {path}"))
        return 2
    if not path.lower().endswith(".docx"):
        print(red(f"'{path}' doesn't look like a .docx file."))
        print(grey("  If it's an older .doc file, open it in Word and use "
                   "File > Save As > Word Document (.docx)."))
        return 2

    save_path = default_save_path(path)

    if reset and os.path.exists(save_path):
        try:
            os.remove(save_path)
            print(grey(f"Removed saved decisions: {save_path}"))
        except OSError as e:
            print(yellow(f"Couldn't remove {save_path}: {e}"))

    print()
    print(f"{bold('Loading:')} {cyan(path)}")
    try:
        document = _prepare(path)
    except Exception as exc:  # noqa: BLE001 - reported, not swallowed
        # A non-zip "docx" (Word's ~$ lock file, a renamed .doc, a
        # half-downloaded file) used to surface as a 60-line traceback
        # and exit 1.
        print(red(f"Couldn't read that .docx: {exc}"))
        print(grey("  If Word is open, close the document (or pick the file "
                   "without the ~$ prefix) and try again."))
        return 2

    if load:
        stats = _load_saved_decisions(document, save_path, load, path)
        _warn_if_docx_changed(stats)
        if stats["loaded"]:
            restored = stats["restored"]
            mismatched = stats["mismatched"]
            if restored:
                msg = f"  Restored {restored} saved decision(s)"
                if mismatched:
                    msg += f", {mismatched} block(s) changed"
                print(grey(msg))

    _print_summary_line(document)
    if getattr(document, "_title_page_promoted", False):
        print(yellow("  No cover-page signature found — the opening lines were "
                     "treated as body text."))
        print(grey("  If that was a real cover page, exclude those blocks in "
                   "the Sections panel."))
    _print_region_debug(document)
    for notice in getattr(document, "notices", []) or []:
        print(grey(f"  ! {notice}"))

    # ---- Resolve decisions -----------------------------------------
    # In browser mode the document still needs a complete set of
    # decisions before it can be rendered; suggestions are applied and
    # every one of them stays overridable in the page.
    # --summary is the fast best-estimate: the same suggested defaults as
    # --review's starting state, without opening anything. --include-all
    # is the explicit count-everything mode. --preview-only shows the
    # suggested state and never commits it.
    browser_decisions = serve and mode in ("review", "preview", "check")
    if mode == "summary":
        resolve_all(document, suggestions_only=True)
    elif mode == "include-all":
        print()
        print(f"{bold('Mode:')} {green('Include everything (auto-accept all)')}")
        print()
        resolve_all(document, auto_accept=True)
    elif mode == "preview":
        resolve_all(document, suggestions_only=True)
    elif browser_decisions:
        resolve_all(document, suggestions_only=True)
    else:
        resolve_all(document, auto_accept=False)

    if overrides:
        _log_override_stats(_apply_user_overrides(document, overrides))

    # A table answer (suggested, auto-accepted or user-chosen) reclassifies
    # every cell span, which can wipe an I-CITATION decision applied during
    # _prepare. Re-apply exclusions unconditionally: it is idempotent and
    # preserves manual per-word overrides.
    apply_citation_exclusions(document)

    # ---- Early-exit: summary mode ----------------------------------
    if mode == "summary":
        result = count_words(document)
        _snapshot_sections(document, result)
        if save:
            _save_or_warn(document, path, result["total"], save)
        print(grey("  (Fast mode: suggested defaults applied — same as "
                   "--review. Use --review to adjust or --include-all to "
                   "count everything.)"))
        print()
        print(f"{document.filename}\t{result['total']}")
        return 0

    # ---- Early-exit: preview mode, no browser session --------------
    if mode == "preview" and not browser_decisions:
        result = count_words(document)
        _snapshot_sections(document, result)
        html_file = write_html_preview(
            document, result,
            output_path=html_path or _default_html_path(path),
            open_browser=open_browser,
        )
        print()
        if html_file:
            print(f"{bold('HTML preview written to:')} {cyan(html_file)}")
        else:
            print(yellow("  Couldn't write the HTML preview."))
        print(grey("  (Preview only: suggested defaults applied, no decisions "
                   "saved. Use --review to commit.)"))
        return 0

    # ---- Normal modes -----------------------------------------------
    result = count_words(document)
    stated = extract_stated_count(document)
    result["stated_count"] = stated

    _snapshot_sections(document, result)

    if show_diff or mode == "check":
        sections = getattr(document, "_sections_snapshot", [])
        print_diff(save_path, sections, result["total"])

    if stated and stated != result["total"]:
        delta = result["total"] - stated
        pct = abs(delta) / stated * 100 if stated else 0
        print()
        print(yellow(
            f"  ⚠ Title page says \"Word Count: {stated}\"\n"
            f"    Tool calculates {result['total']} "
            f"(differs by {delta:+d})"
        ))
        if pct > 20:
            print()
            print(yellow(
                f"  That's a {pct:.0f}% difference. That usually means a "
                f"whole region,\n"
                f"  table, or caption was excluded when it shouldn't be "
                f"(or vice versa).\n"
                f"  Run with --review to check the ambiguous decisions."
            ))

    total_blocks = len(document.blocks)
    excluded_blocks = sum(
        1 for b in document.blocks
        if b.region_record.decision == Decision.EXCLUDE
    )
    if total_blocks and excluded_blocks / total_blocks > 0.20:
        pct_blocks = excluded_blocks / total_blocks * 100
        print()
        print(yellow(
            f"  ⚠ {excluded_blocks} of {total_blocks} blocks "
            f"({pct_blocks:.0f}%) were excluded by region.\n"
            f"    If that looks wrong, check the 'Regions detected' "
            f"section of the report\n"
            f"    or run with --review."
        ))

    unresolved = result.get("unresolved_spans", 0)
    if unresolved:
        print()
        print(yellow(
            f"  ⚠ {unresolved} token(s) had no decision, so they are not "
            f"in the total.\n"
            f"    Run with --review and answer the outstanding sections, "
            f"tables, captions\n"
            f"    and footnotes; the review page lists every one of them."
        ))

    # --preview-only never writes decisions, even with --serve: it exists
    # to show what the tool would do before the user commits.
    commit = save and mode != "preview"
    if commit and load:
        # With --no-load the document holds no manual decisions yet, so
        # this write replaced the saved review with an empty one a few
        # hundred milliseconds into the run. The post-session save below
        # still writes, so a fresh session is unaffected.
        _save_or_warn(document, path, result["total"], save)

    # The ANSI preview and full report belong to the committed modes;
    # preview-only is just the browser view.
    if mode != "preview":
        print()
        print_ansi_preview(document)
        print()

    html_file = html_path or _default_html_path(path)
    if browser_decisions:
        document, result = _run_browser_session(
            path=path, mode=mode, document=document, result=result,
            html_file=html_file, open_browser=open_browser,
            save=commit, load=load,
        )
    else:
        written = write_html_preview(
            document, result,
            output_path=html_file,
            open_browser=open_browser,
        )
        if written:
            print(f"{bold('HTML preview written to:')} {cyan(html_file)}")
            if not open_browser:
                print(grey("  (Browser opening skipped — --no-open was used.)"))

    if mode == "preview":
        print()
        print(f"{bold('Preview only:')} {bold(str(result['total']))} word(s) "
              f"under the suggested defaults.")
        print(grey("  No decisions were saved. Run --review to commit your "
                   "choices."))
        return 0

    print()
    print_report(document, result)

    if export_format:
        out = export_decisions(document, result, format=export_format)
        if export_path is None:
            base = os.path.splitext(path)[0]
            export_path = f"{base}_qcaa_audit.{export_format}"
        try:
            with open(export_path, "w", encoding="utf-8") as f:
                f.write(out)
        except OSError as e:
            print()
            print(yellow(f"Couldn't write the decision log: {e}"))
        else:
            print()
            print(f"{bold('Decision log written to:')} {cyan(export_path)}")
    return 0


def recompute_with_overrides(path: str, mode: str, overrides: dict,
                             *, save: bool = True,
                             load: bool = True) -> tuple[Document, dict]:
    """Rebuild the document from the .docx and apply a full override set.

    Stateless on purpose: the preview sends its complete state on every
    change, so applying it to a freshly parsed document always produces
    the same answer, whatever order the user clicked in.
    """
    document = _prepare_copy(path)
    _warn_if_docx_changed(
        _load_saved_decisions(document, default_save_path(path), load, path))
    if mode in ("review", "check", "preview"):
        resolve_all(document, suggestions_only=True)
    else:
        resolve_all(document, auto_accept=True)

    _apply_user_overrides(document, overrides or {})
    # A restored block decision can promote a reference list to counted
    # text; the citations inside it must still be excluded.
    apply_citation_exclusions(document)

    result = count_words(document)
    result["stated_count"] = extract_stated_count(document)
    _snapshot_sections(document, result)
    if save:
        _save_or_warn(document, path, result["total"], save)
    return document, result


def _load_saved_decisions(document: Document, save_path: str,
                          load: bool, docx_path: str | None = None) -> dict:
    """Load saved decisions, then re-apply citation exclusions.

    ``_prepare`` applies citations before the decisions file is read, so
    a restored "count this references section" would leave that
    section's citations counted on the reload path but excluded on the
    live path. Re-applying here keeps the two in step.
    """
    if not load:
        return {"restored": 0, "skipped": 0, "mismatched": 0,
                "loaded": False, "docx_changed": False}
    stats = load_decisions(document, save_path, docx_path=docx_path)
    apply_citation_exclusions(document)
    return stats


def _warn_if_docx_changed(stats: dict) -> None:
    global _DOCX_WARNING_SHOWN
    if not stats.get("docx_changed") or _DOCX_WARNING_SHOWN:
        return
    _DOCX_WARNING_SHOWN = True
    print(yellow("  ⚠ This .docx has changed since the saved decisions were "
                 "written."))
    print(grey("    Saved section and word decisions may now point at "
               "different text;\n    check the preview, or re-run with "
               "--reset to start fresh."))


def _browser_apply_response(path: str, mode: str, payload: dict, *,
                            save: bool, load: bool
                            ) -> tuple[Document, dict, dict]:
    """Recompute from the browser's state.

    Returns the document, its result, and the JSON response for the page.
    The response carries freshly rendered analysis panels: the page swaps
    them in so the statistics, per-section table, table breakdown and the
    title-page mismatch banner always describe the current count instead
    of the state the page was first built with.
    """
    from .output.html import build_analysis_fragments

    document, result = recompute_with_overrides(
        path, mode, payload, save=save, load=load,
    )
    response = {
        "ok": True,
        "total": result["total"],
        "stated_count": result.get("stated_count"),
        "saved": save,
        "save_path": default_save_path(path) if save else "",
        "html": build_analysis_fragments(document, result),
    }
    return document, result, response


def _run_browser_session(*, path: str, mode: str, document: Document,
                         result: dict, html_file: str,
                         open_browser: bool, save: bool,
                         load: bool) -> tuple[Document, dict]:
    """Open the interactive preview and keep it in sync with this process.

    Returns the document and result from the last change the user made,
    or the values passed in if they made none.
    """
    from .output.html import build_html_preview
    from .server import PreviewServer

    latest: dict = {"document": document, "result": result}

    def apply(payload: dict) -> dict:
        doc, res, response = _browser_apply_response(
            path, mode, payload, save=save, load=load,
        )
        latest["document"] = doc
        latest["result"] = res
        return response

    try:
        server = PreviewServer(apply)
        server.start()
    except OSError as e:
        print(yellow(f"  Couldn't start the interactive preview server ({e})."))
        print(grey("  Falling back to the colour-coded preview only; "
                   "re-run with --review to answer prompts in the terminal."))
        written = write_html_preview(document, result, output_path=html_file,
                                     open_browser=open_browser)
        if written:
            print(f"{bold('HTML preview written to:')} {cyan(html_file)}")
        return document, result

    try:
        html_text = build_html_preview(document, result,
                                       server_url=server.url,
                                       server_token=server.token)
        wrote_copy = True
        try:
            with open(html_file, "w", encoding="utf-8") as f:
                f.write(html_text)
        except OSError as e:
            wrote_copy = False
            print(yellow(f"  Couldn't write the static preview copy: {e}"))
        server.set_html(html_text)
        print(f"{bold('Interactive preview:')} {cyan(server.url)}")
        if save:
            print(grey("  Make your decisions in the browser. Every change "
                       "is saved as you go."))
        else:
            print(grey("  Changes update the preview live; nothing is saved "
                       "in this mode."))
        if wrote_copy:
            print(grey(f"  A copy without the live link is at {html_file}"))
        print(grey("  Press Ctrl+C here, or click 'Done' in the page, "
                   "to finish."))
        if open_browser:
            server.open_in_browser()
        else:
            print(grey("  (Browser opening skipped — open the link above "
                       "yourself.)"))
        server.wait()
    finally:
        server.stop()

    return latest["document"], latest["result"]


def _snapshot_sections(document: Document, result: dict) -> None:
    from .output import compute_statistics
    stats = compute_statistics(document, result)
    document._sections_snapshot = stats.get("sections", [])