# Rust port and desktop app — plan, architecture and product notes

Companion to `AI_SPEC.md`. That file defines **what** the tool must do; this one
covers **how to rebuild it as a desktop application** and what "polished" means
for this product specifically.

Scope reminder: word length only (see `AI_SPEC.md` §1).

---

## 1. Two routes, one recommendation

| | A. Rust core + Tauri | B. Tauri shell + Python sidecar |
|---|---|---|
| Effort | 3–5 weeks | 3–5 days for v1 |
| Risk | rule regressions during translation | near zero, rules untouched |
| Result | single ~15 MB binary, no Python | ~60 MB installer, bundled Python runtime |
| Upkeep | one toolchain | two toolchains to keep building |
| Reuses | nothing at runtime | all 5.9k LOC of tested rules |

**Recommendation: build the GUI first, port the core second.** Ship route B,
shape it behind a stable IPC contract (section 5), then replace the process
behind that contract with a Rust core and prove parity with the harness in
section 11. Students get the polished app in days; the port stops being a
blocker and becomes a performance/cleanup exercise.

Do not port and redesign the UI in the same push. Two moving targets make
regressions impossible to attribute.

---

## 2. Target architecture

```
┌──────────────────────────────────────────────────────────┐
│ Tauri 2 shell                                            │
│  ├─ WebView: Svelte 5 + TS (Vite)                        │
│  │    Library · Audit · History · Settings               │
│  └─ Rust: commands (IPC)                                 │
│       ├─ core        audit(docx_path) -> AuditReport     │
│       ├─ store       SQLite: files, runs, decisions      │
│       └─ platform    dialog, drag-drop, fs, opener,      │
│                      updater, single-instance            │
└──────────────────────────────────────────────────────────┘
```

- One process, no localhost HTTP server, no browser tab. The current tool's
  `server.py` exists only because a browser page cannot talk to Python; a
  WebView with Tauri commands removes that layer entirely.
- The `.docx` never leaves the machine. Say so in the UI (it is a selling
  point for a school tool).
- Decisions stay in a per-document JSON next to the `.docx` (compatible with
  the current `<name>_qcaa_decisions.json`) **and** are indexed in SQLite for
  the history screen. Keep the file as the source of truth so a student can
  move both files to another machine or hand them to a teacher.

## 3. Crates and libraries

| Concern | Choice | Note |
|---|---|---|
| App shell | `tauri` 2 + `tauri-build` | native menus, updater, single-instance |
| `.docx` parsing | `zip` + `quick-xml` | the format is a zip of XML; a direct reader gives control over `w:sdt`, `w:altChunk`, `w:txbxContent`, `w:tbl` that `docx-rs` hides |
| Regex | `regex` | port the existing patterns nearly verbatim, one crate |
| Unicode | `unicode-normalization` | NFKC for full-width/ligature normalisation |
| Persistence | `rusqlite` (bundled) | history, indexes, saved runs |
| Serde | `serde`, `serde_json` | decisions file + IPC payloads |
| Frontend | Svelte 5 + TypeScript + Vite | small bundle, no virtual DOM cost |
| Styling | plain CSS with design tokens | the existing 84 KB template's palette and chips are the design source |
| Errors | `thiserror` in core, `anyhow` at the edge | user-facing strings stay plain English |
| Tests | `insta` snapshot tests + a parity binary | see section 11 |

Avoid: an embedded browser engine (Tauri uses the OS WebView), an async runtime
in the core (parsing is CPU-bound and synchronous), and a Node toolchain beyond
Vite.

## 4. Module mapping

| Python | Rust | Notes |
|---|---|---|
| `model.py` | `core/src/model.rs` | `serde` on every decision type |
| `ingest.py` | `core/src/ingest/` | `body?` walker, `sdt`, `customXml`, text boxes, drawings, notices |
| `helpers.py` | `core/src/classify/` | split into `tokens.rs`, `units.rs`, `formula.rs`, `equation.rs`, `classify.rs`; keep the same ordered cascade |
| `regions.py` | `core/src/regions.rs` | title-page window, sections, trailing references |
| `captions.py` | `core/src/captions.rs` | regex + block shape |
| `citations.py` | `core/src/citations.rs` | APA patterns; consider `regex::RegexSet` |
| `footnotes.py` | `core/src/notes.rs` | read `word/footnotes.xml`, `word/endnotes.xml` straight from the zip |
| `tables.py` | `core/src/tables.rs` | classification + answer application |
| `count.py` | `core/src/count.rs` | returns `CountResult` including buckets and `unresolved` |
| `state.py` | `core/src/state.rs` | hash + occurrence matching; bump the save version |
| `output/html.py` | **not ported** | the review UI becomes native components |
| `output/report.py`, `ansi.py` | `core/src/report.rs` | keep a `--plain` output for scripting |

Type sketch:

```rust
#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Decision { Count, Exclude, Flag, Undecided }

#[derive(Serialize, Deserialize, Clone)]
pub struct DecisionRecord {
    pub decision: Decision,
    pub rule_id: String,
    pub confidence: Option<f32>,
    pub reason: Option<String>,
    pub source: Source,          // Auto | Manual | Default
    pub auto: Option<Box<AutoState>>, // what the tool first thought
}

pub struct CountResult {
    pub total: u32,
    pub buckets: BTreeMap<String, u32>,
    pub tables: Vec<TableSummary>,
    pub unresolved_spans: u32,
    pub unresolved_footnotes: u32,
}
```

Keep field names identical to the JSON the Python tool writes, so existing
`*_qcaa_decisions.json` files keep loading.

## 5. IPC contract (the seam that makes the port safe)

Design these commands once, in route B, and keep them identical in route A:

```rust
audit(path: String) -> AuditReport        // parse + auto-decide, no prompts
apply(payload: Decisions) -> CountResult   // recompute from a full decision set
explain(token: String) -> Vec<RuleStep>    // backs "why is this word excluded?"
save(path: String) -> SavedState
load(path: String) -> SavedState
export(path: String, format: Format) -> ExportedFile
history() -> Vec<RunSummary>
```

`apply` taking the **complete** decision set (not deltas) is deliberate: it is
what the current page does, it makes the UI stateless, and it lets the same
payload drive undo/redo.

## 6. Screens

### 6.1 Library (home)
- Big drop target: "Drop a `.docx` here, or **Choose a file**".
- Recent documents as cards: filename, last audited, last count, a small
  sparkline of run-to-run totals, "Open" / "Forget".
- Empty state that teaches: one line on what the tool does, one on what it
  never does (it is not a layout or print tool), and a "See how the rules
  work" link.
- Drag anywhere in the app opens the audit; show a full-window dashed overlay
  with the filename under the cursor.

### 6.2 Audit workspace
Three panes, the current preview's information density but native:
- **Left: outline.** Detected sections with word counts; click to scroll.
  Badges for "references", "appendix", "title page", "captions".
- **Centre: document.** The response, colour-coded per decision, with the same
  click-to-toggle behaviour. Keep the colour language from the existing page
  (green counted, red excluded, yellow needs review).
- **Right: decisions.** Tabs: Sections · Tables · Captions · Footnotes ·
  Citations · Notices. Each item shows the suggestion, its confidence, the
  rule id, and one-click Count/Exclude. This replaces five terminal prompts
  and the browser page at once.

Top bar: document name, big total, delta against the title-page stated count,
"Reset to suggestions", "Export", "Done".

### 6.3 Explain popover
Right-click any word: which rule fired, and the ordered list of rules that did
not — the same output as `--why`. This is the tool's trust anchor; keep it.

### 6.4 History
One row per run: date, total, decision count, document hash. Open a run to see
the same workspace read-only, or diff two runs (which decisions changed and
what the delta was). The current `diff.py` already has the matching logic.

### 6.5 Settings
Theme (system/light/dark), colour-blind safe palette, "always open last
document", export defaults, decision-file location, telemetry **off** by
default.

## 7. Functional ideas worth building

**Counting and trust**
- Show Word's count beside the QCAA count with a one-line explanation of the
  gap ("23 numbers, 2 data tables, 1 reference list").
- Per-rule totals: "excluded because number: 41 · citation: 12 · references:
  460" — expandable, each with the first five examples.
- "What changed since last run" banner when re-auditing an edited file.
- Confidence filter: show only decisions below 0.7 so a student reviews the
  uncertain 10% instead of the whole document.
- Undo/redo for decisions (the state is a plain value; trivially stackable).

**Workflow**
- Batch audit: drop ten responses, get a table of totals, export CSV. Teachers
  will want this immediately.
- Save/load named decision profiles for a subject ("Business: count captions").
- Keyboard: `⌘/Ctrl+O` open, `J/K` next/previous flagged item, `C` count,
  `E` exclude, `⌘/Ctrl+Z` undo, `⌘/Ctrl+E` export.
- Search across counted words with a count for the term (useful for
  "unnecessary repetition" feedback, not just length).

**Output**
- Export: PDF summary, Markdown report, CSV of every decision, and the JSON
  audit log the tool already writes.
- A "marker's copy" export: the document plus a legend of what was excluded.
- Clipboard: "453 words (QCAA), 512 in Word".

**Desktop integration**
- Open-with / file association for `.docx`, single-instance forwarding.
- Recent files in the app menu, window state persistence.
- Auto-update with a signed manifest; offline-first, no network calls except
  the update check.

## 8. Polish checklist

- Empty, loading and error states for every pane; a parse failure names the
  file and the reason ("this looks like a `.doc` — save as `.docx`").
- Skeletons for the audit view (parsing a large report should never look hung);
  progressive render by section.
- Drag overlay, hover states, focus rings, and a real focus order.
- Toasts for saved/exported/copied, with an undo action where meaningful.
- Reduced-motion support; no animation on the counting numbers by default.
- Colour-blind safe palette (the current red/green pair is the weak point);
  never encode meaning in colour alone — keep the icons and labels.
- Window min size, sensible default (1200×800), remembers size/position.
- First-run tour: three screens max — drop a file, review the yellow items,
  export. The current `tutorial.py` content is the source.
- Installer: MSI + NSIS on Windows, `.dmg` with notarisation on macOS, and an
  AppImage on Linux. Codesign or students' antivirus will block it.
- No telemetry, no account, no network on open. State this in the UI.

## 9. Performance targets

| Operation | Target |
|---|---|
| Parse + classify a 5k-word report | < 150 ms |
| Recompute after one decision | < 20 ms (no re-parse; reapply from cached blocks) |
| Memory for a 50,000-word report | < 200 MB |
| Cold start (release build) | < 1.5 s |
| Installer size | < 20 MB (route A), < 70 MB (route B) |

The recompute path is the one users feel: keystrokes of latency on a click is
fine, a re-parse is not.

## 10. Roadmap

| Phase | Deliverable | Acceptance |
|---|---|---|
| 0 | Parity harness against the Python tool | 100% identical totals on the stress fixture + 20 real reports |
| 1 | Tauri shell + drop/pick + audit view (route B) | A student can audit, review and export without a terminal |
| 2 | Library + history + decisions persistence | Re-opening a file restores every decision |
| 3 | Rust core behind the same IPC | Parity harness green; Python removed from the installer |
| 4 | Polish, accessibility, packaging, updater | Signed installers on Win/macOS; no telemetry |
| 5 | Batch mode + export formats | Ten files, one table, one CSV |

## 11. Test strategy for the port

- **Parity harness (build this first).** A Rust binary and the Python module
  both emit, per document: total, every bucket, every table/footnote/citation
  decision, and `unresolved` counts. Diff the JSON. Run it over
  `qcqa_stress_test.docx` plus a corpus of real reports. Any divergence is a
  porting bug, and you will find them in minutes instead of after a term of
  wrong counts.
- **Port the 128 existing tests verbatim** where they are pure rule tests;
  they are the specification.
- **Snapshot tests** (`insta`) for the classifier's ordered steps, so
  `explain` and `classify` cannot drift apart the way they nearly did in
  Python.
- **Golden files** for the decisions JSON: version 3 in, version 4 out, both
  readable.

## 12. Risks

- **Regex dialects differ.** Python `re` and Rust `regex` agree on the common
  subset but not on lookarounds (the APA patterns use `(?!...)`). Rewrite those
  as explicit checks, not clever patterns.
- **`python-docx` hides work you must reproduce**: run-splitting, `w:sdt`
  wrappers, vertically merged cells (`w:vMerge`), text boxes (`w:txbxContent`),
  `w:altChunk`. Ingest is the riskiest module to port — port it first, with
  fixtures, before touching the classifier.
- **Unicode normalisation**: keep NFKC applied only where the Python code
  applies it, or subscripted formulae and `℃` will change category.
- **Decision files in the wild.** Students already have v3 JSON next to their
  documents. Support loading v1–v3 and never rewrite a file you cannot parse.
- **Scope creep.** The tool measures word length only. Anything that needs
  layout or rendering is out of scope; do not approximate it with a guess.
