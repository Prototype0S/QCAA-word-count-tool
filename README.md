# QCAA Word Count Tool - made with Claude and DeepSeek AI
**Note that this was made with Claude and DeepSeek AI, I don't know how to state that because I'm new with using GitHub.**


A script that estimates a QCAA-compliant word count for a `.docx` file, following
the QCAA rules on what counts and what doesn't (headings, quotations, tables,
footnotes, citations, appendixes, etc.) rather than just reporting Word's raw
word count.

Word's own count treats every visible word the same way. QCAA's rules don't —
raw data tables, bibliographies, citations, and standalone numbers are meant
to be excluded, while headings, quotations, and abbreviations are meant to be
included. This script automates the parts of that distinction that a computer
*can* reliably make, and asks you a quick question for the parts that
genuinely need a human judgement call.

I've made sure to try to make it super user friendly, using rich text to add colours to make things a bit more fun!
> **Power users**: see [advanced.md](./advanced.md) for terminal usage,
> flag reference, and workflows.
> **AI contributors**: read [AI_SPEC.md](./AI_SPEC.md) first — it is the
> behaviour contract. The desktop/Rust plan lives in [RUST_PORT.md](./RUST_PORT.md).

## What it automates

- Counts all body text: paragraphs, headings/subheadings, table text and
  quotations (these are just normal text, nothing special needed)
- Strips out standalone numbers/symbols (`42`, `3.14`, `%`) and dates
  (`3/4/2026`) while keeping abbreviations, units and chemical formulas
  (`kg`, `KOH`, `LPG`, `37kg`, `20 m²`)
- Excludes web links and email addresses (`https://…`, `test@example.com`)
- Reads footnotes/endnotes directly from the file and asks whether each
  one is bibliography-only
- Detects text inserted via Word's built-in Citation tool (or
  EndNote/Zotero), **and** typed-out citations like `(Smith, 2020)` or
  `Smith (2020)` — listing each unique one so you can undo a false positive
- Finds headings that look like Contents/Abstract/Bibliography/
  References/Appendix and excludes everything under them
- Lets you decide, table by table, whether it's raw/processed data only
- Breaks the final count down heading by heading, so you can see which
  sections are eating the most words
- Correctly handles merged table cells (a common source of accidental
  over- or under-counting in naive word-count scripts)

## It is based on the rules made by QCAA
The rules implemented here are the QCAA word-length rules for written responses:
what counts toward the word length of a response and what does not. Headings,
quotations, information tables, commentary footnotes, abbreviations, units and
chemical formulae count; title pages, references, raw-data tables, captions,
numbers, symbols, equations, in-text citations and supplementary appendixes do
not. Text inside a figure or diagram is treated as a visual element: editable
drawing text is reported in the "Not counted" panel rather than guessed at
(see the limitations below).

This is a word-length tool. It does not measure or estimate anything else about
a response.

## What still needs your own judgement

- Citations in a format the pattern-matcher doesn't recognise (it looks for
  `(Author, Year)` / `Author (Year)` shapes — numbered styles like `[1]`
  aren't currently covered) **I do not have plans currently to add support for styles OTHER THAN APA 7**
- Text drawn inside images/charts (there is no extractable text in a
  scanned image). Text in editable drawing shapes is reported in the
  "Not counted" panel but is deliberately not counted as response text.
- A figure/diagram is treated as a visual element. If it carries
  information your marker counts, add that information as body text or
  override the surrounding decision.
- Headers and footers of every kind (default, first-page, odd/even) are
  ignored and reported, never counted.
- Struct-based exclusion (Contents/References/etc.) is strongest when the
  section titles use Word's **Heading 1/2/3...** paragraph styles. The
  tool also falls back to short typed headings, trailing reference
  detection and a title-page rescue, but a document pasted from Google
  Docs without heading styles is still the least reliable case — apply
  real heading styles first.

## Installation

Requires Python 3.10+. I've used it on Thonny and VsCode, try it on one of those, but any Python 3.10+ install with pip should work (developed and tested on 3.15).

```bash
pip install -r requirements.txt
```

(or just `pip install python-docx`)

## Usage

```bash
python qcaa_word_count.py "path/to/your/file.docx"
```

Or run it with no argument and it will either open a file picker (if a
graphical environment is available, best on Thonny and VsCode) or ask you to paste a path.

The script then opens a colour-coded preview of your document in your
browser. **Every decision is made there**, not in the terminal: pick a word
or press one of the Count / Exclude buttons and the tool recalculates and
saves your choices immediately.

- tables — count the table's words, exclude it, or count the header row only
  (numbers, symbols and equations inside a counted table still don't count)
- captions, text boxes and appendixes — count or exclude each one
  (captions are *suggested* excluded: QCAA treats visual elements as
  excluded, but count them if your marker wants captions included)
- footnotes/endnotes — bibliographic or commentary
- citations — any the detector flagged that should actually count
- sections — references, contents, abstract, title page, appendix
- individual words — Ctrl+click any coloured word

If one word has a decision you did not expect, ask the tool why:

```bash
python qcaa_word_count.py --why 5v
```

That prints every rule the classifier tried, in order, and marks the one
that fired. The review page also lists anything in the file it did not
count (header/footer text, embedded content), so nothing goes missing
silently.

When you are finished, press **Done** in the page (or Ctrl+C in the
terminal). The terminal then prints the report: the estimated word count, a
breakdown of what was excluded and why, and a per-heading breakdown of the
final count.

Prefer answering prompts in the terminal instead? Add `--no-serve`.

## Example results
<img width="1207" height="640" alt="image" src="https://github.com/user-attachments/assets/744134f9-e625-4f7f-a836-7414ad16b647" />


## Disclaimer

This is an estimation tool, not an official QCAA word-count certification.
Some exclusion/inclusion calls in the QCAA rules are genuinely subjective
(e.g. whether a table counts as "raw/processed data" or "other information").
Always sanity-check the final number, especially around tables, footnotes,
and any citation style the pattern-matcher might not recognise.
**I do not plan on adding the additional features shown in the *example* section just yet.**
**This was also made with Claude AI and DeepSeek AI**
## Contributing

Issues and pull requests welcome — in particular around detecting
additional citation styles, text box / nested table support, and extracting
text from figures and diagrams.
Please ask any question or leave any comments in the **Discussions** section, I will do my best to answer them!
