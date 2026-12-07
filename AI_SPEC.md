# QCAA Word Count Tool — specification for an AI contributor

Read this before changing code. It is the contract the tool must keep; the
README is for students, this file is for whoever (or whatever) edits it next.

## 1. Purpose and scope

The tool reads a `.docx` response and reports the **word length** that the
Queensland Curriculum and Assessment Authority (QCAA) would count for a
written response, rather than Word's raw word count.

Scope is **word length only**. The tool has no rendering engine, so anything
that depends on layout or print output is out of scope and must not be
inferred or approximated.

Everything else in the tool exists to answer one question per token:
**does this token count toward the word length, yes or no, and why?**

## 2. The rules it must implement

These are the QCAA word-length rules for written responses. They are the
authority for every classifier decision in `qcaa_word_count/helpers.py`.

### Included

| Item | Implementation |
|---|---|
| all words in the text of the response | `I-WORD` |
| title, headings and subheadings | headings are ordinary blocks; `Region.BODY` blocks all count |
| tables, figures, maps and diagrams containing information other than raw or processed data | `TableAnswer.COUNT_ALL` / `HEADERS_ONLY`; figure *text* only (see limitations) |
| quotations | ordinary text; no special handling needed |
| footnotes and endnotes (unless used for bibliographical purposes) | `Footnote.answer` + `F-*` rules |
| abbreviations, initialisms, units of measurement, chemical formulas | `I-LABEL`, `I-UNIT`, `I-MEASUREMENT`, `I-CHEMICAL-FORMULA` |

### Excluded

| Item | Implementation |
|---|---|
| title pages, contents pages, abstract | `Region.TITLE_PAGE` / `CONTENTS` / `ABSTRACT` |
| visual elements associated with the response (by-lines, banners, captions, call-outs) | `captions.py` + `R-CAPTION` / `R-BY_LINE` / `R-SOURCE` |
| raw or processed data in tables, figures and diagrams | `TableAnswer.EXCLUDE_ALL`; `T-DATA-ROW` |
| numbers, symbols, equations and calculations | `I-NUMBER`, `I-SYMBOL`, `I-EQUATION`, `I-DATE` |
| bibliography / reference list | `Region.REFERENCES` |
| appendixes (supplementary material only) | `Region.APPENDIX`, user-decided, default exclude |
| page numbers | never read (headers/footers are skipped and reported) |
| in-text citations | `citations.py`, `I-CITATION` |

Two consequences worth knowing before "fixing" something that looks wrong:

- **Units count, numbers do not.** `5 kg` is one word (the unit); `5kg` is one
  word (a measurement). A bare `42` is zero words.
- **Ambiguity is a feature, not a bug.** Where the rule genuinely needs human
  judgement (is this table information or data? is this footnote
  bibliographical?), the tool records a suggestion and asks. Do not replace a
  decision with a silent default.

## 3. Architecture

```
qcaa_word_count.py          thin entry point -> cli.main()
qcaa_word_count/
  model.py        data model only; no logic
  ingest.py       .docx -> Document (blocks, tables, text boxes, notices)
  helpers.py      tokenizer + the ordered span classifier (THE rule engine)
  regions.py      block regions: title page window, sections, references, appendix
  captions.py     caption / by-line / source-line detection
  citations.py    APA 7 in-text citation detection and exclusion
  footnotes.py    footnote/endnote extraction + bibliographic scoring
  tables.py       table classification + answering a table
  stated.py       reads "Word count: N" from the title page
  interactive.py  terminal prompts + apply_suggestions() (headless defaults)
  count.py        the single walk that produces the total
  pipeline.py     orchestration (_prepare, run, browser session, overrides)
  state.py        *_qcaa_decisions.json save/load (SAVE_VERSION = 3)
  diff.py         run-over-run comparison
  server.py       localhost preview server (token-guarded POST /api/apply)
  output/         ansi, html (+ preview_template.html), report, stats, export
  tutorial.py     first-run explanation
tests/            unittest (no pytest dependency)
```

## 4. Pipeline order (do not reorder)

`pipeline._prepare()`:

1. `ingest()` — parse the document in body order.
2. `tables.classify_table()` for each table — records `evidence` for the UI.
3. `regions.detect_regions()` — assigns a `Region` to every block and then
   runs `_detect_trailing_references()`.
4. `regions.assign_table_regions()` — each table inherits the region of the
   block before it.
5. `regions.apply_regional_decisions()` — region -> `Decision`.
6. `_apply_span_decisions()` — per-block span classification.
7. `captions.detect_captions()` — marks probable captions `UNDECIDED`.
8. `footnotes.read_footnotes_from_docx()` + `apply_footnote_suggestions()`.
9. `citations.collect_citations()` + `apply_citation_exclusions()`.
10. Then a resolver (`interactive.resolve_all` or `apply_suggestions`).
11. Then `count.count_words(document)`.

Classifier order inside `helpers.classify_span` is equally load-bearing:

```
URL -> email -> date -> temperature unit -> number+unit -> superscript unit
-> chemical formula -> equation -> symbol -> number -> [equation-heavy
single-letter variable] -> [equation-heavy bracket fragment] -> unit
-> criterion label -> word
```

`helpers.explain_token` must stay in the same order; `tests/test_accuracy.py::
TestExplainAndNotices.test_explain_matches_classify` pins the two together and
will fail if you add a rule to one and not the other.

## 5. Invariants

- **Every decision is a `DecisionRecord`** with `decision`, `rule_id`,
  `confidence`, `reason`, `source`. The review page, the terminal report and
  `--why` all read from it. Never decide something without recording why.
- **`source` semantics:** `auto` = the tool chose; `manual` = a human
  answered; `default` = "include everything" mode. `as_manual_override()`
  snapshots the auto state into `auto_*` once, so provenance is never lost.
  Passing `reason_prefix` to `classify_span` used to imply `manual`; pass
  `source=` explicitly instead.
- **Manual overrides survive re-classification.** `apply_span_decisions_for_block`
  and `apply_suggestions` skip anything already `source == "manual"`.
- **Unresolved content is reported, never silently zero.** `count_words`
  returns `unresolved_spans` and `unresolved_footnotes`, and `pipeline.run`
  warns. A `FLAG`/`UNDECIDED` block contributes 0 by design — that must be
  visible.
- **Table cell blocks use synthetic `block_index` values** (`100_000 +
  table_index * 1_000_000 + row * 1000 + col`) so a cell can never collide
  with a body paragraph. Do not assume `block_index` is contiguous.
- **One tokenizer.** `helpers.make_spans_for_text` is the only token split;
  `count.py` uses it for footnotes too. Adding a second splitter makes two
  totals disagree for the same sentence.
- **Region decisions are not span decisions.** A block in an excluded region
  can still have individually counted spans (the preview allows it), and
  `count_words` honours that.
- **Saved decisions are data, not truth.** `state.load_decisions` matches by
  content hash + occurrence + region; a changed `.docx` must produce a warning,
  not a silent remap.

## 6. Running it

```bash
python qcaa_word_count.py "file.docx"          # menu: include-all / review
python qcaa_word_count.py "file.docx" --review # browser review session
python qcaa_word_count.py --why 5v             # explain one token
python qcaa_word_count.py "file.docx" --check  # compare with last saved run
```

Tests (stdlib `unittest`, no pytest):

```bash
python -m unittest discover -s tests -q
```

`tests/make_stress_test.py` regenerates `qcaa_stress_test.docx`, the fixture
that exercises every rule at once.

## 7. Known limitations (do not "fix" by guessing)

- **Text inside images is invisible.** Charts, diagrams and scanned figures
  have no extractable text in a `.docx`. The tool counts `w:drawing` nodes,
  reports how many contain text and lists that text in the "Not counted"
  panel; it never counts it. OCR and layout inference are out of scope.
- **In-text citations are APA 7 only.** Numbered and footnote-marker styles
  are not detected; that is a documented decision, not an oversight.
- **Region detection leans on Word heading styles.** A document pasted from
  Google Docs without real heading styles can lose its section structure; the
  tool then falls back to typed short headings and the safety valve
  `_rescue_untitled_document`, and the user is expected to fix it in the
  Sections panel.
- **Ambiguous tables and footnotes are suggestions.** `tables.suggest_table_answer`
  deliberately counts ambiguous tables (an information table dropped silently
  undercounts, which is the worse error for a student).
- **Header/footer text is ignored and reported**, including text in tables
  inside headers/footers.

## 8. Change checklist

1. Add or adjust the rule in `helpers.classify_span` **and** `explain_token`.
2. Add a regression test to `tests/test_accuracy.py` with a real token, not a
   mock.
3. If the rule changes totals, check `count.py` buckets still describe it
   honestly (a wrong bucket label is a bug report waiting to happen).
4. If it changes what the student sees, update `QCAA_RULES_TEXT` in `cli.py`,
   the report in `output/report.py` and the rules panel in the preview.
5. Run the suite; run the stress fixture through `_prepare` + `count_words`.
6. Never introduce a silent default where the rules require a judgement call.
