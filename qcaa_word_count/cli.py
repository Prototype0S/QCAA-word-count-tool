"""Command-line entry point."""
from __future__ import annotations

import argparse
import json

from .output import bold, bold_cyan, cyan, dim, green, grey, red, yellow
from .pipeline import run
from .tutorial import run_tutorial_if_first_time


QCAA_RULES_TEXT = """\
QCAA WORD-LENGTH RULES
----------------------
INCLUDED:
  - words in the text of the response
  - title, headings and subheadings
  - tables/figures/diagrams containing information other than raw
    or processed data (the whole item counts)
  - quotations
  - footnotes/endnotes unless purely bibliographical
  - abbreviations, initialisms, units, chemical formulas

EXCLUDED:
  - title page, contents, abstract
  - visual elements (by-lines, banners, captions, call-outs)
  - raw or processed data in tables, figures, diagrams
  - numbers, symbols, equations, calculations, dates
  - web links and email addresses
  - bibliography / reference list
  - appendixes (only if supplementary-only)
  - page numbers
  - in-text citations

NOTE ON UNITS:
  A unit counts even when glued to its number: "5 kg" is one word
  (the "5" is a number and is excluded) and "5kg" is also one word
  (counted as a measurement). Symbols and equations never count.
"""


def _banner() -> None:
    print()
    print(bold_cyan("╔══════════════════════════════════════════════════════════════════╗"))
    print(bold_cyan("║                    QCAA WORD COUNT TOOL                          ║"))
    print(bold_cyan("╚══════════════════════════════════════════════════════════════════╝"))
    print()
    print("This tool estimates the QCAA word count of a .docx response.")
    print()
    print(bold("How do you want to run it?"))
    print()
    print(f"  {yellow('[1]')} {green('Include everything')}  {dim('(fastest)')}")
    print(f"      Numbers, symbols, equations and citations are still")
    print(f"      excluded. Tables, captions, footnotes and appendixes are")
    print(f"      all counted.")
    print()
    print(f"  {yellow('[2]')} {green('Review each decision')}  {dim('(most accurate)')}")
    print(f"      Opens the colour-coded preview in your browser. Decide")
    print(f"      tables, captions, footnotes, citations and sections there;")
    print(f"      every change is saved as you click.")
    print()
    print(f"  {yellow('[3]')} What are the QCAA rules?")
    print(f"  {yellow('[4]')} {dim('Re-run the tutorial')}")
    print(f"  {yellow('[5]')} Exit.")
    print()


def _startup_choice() -> str | None:
    _banner()
    while True:
        try:
            raw = input(f"{bold('Your choice')} {yellow('[1]')}: ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if not raw or raw == "1":
            return "include-all"
        if raw == "2":
            return "review"
        if raw == "3":
            print()
            print(QCAA_RULES_TEXT)
            print()
            try:
                input(grey("Press Enter to return to the menu..."))
            except (EOFError, KeyboardInterrupt):
                return None
            _banner()
            continue
        if raw == "4":
            run_tutorial_if_first_time(force=True)
            _banner()
            continue
        if raw == "5":
            return None
        print(red("Please type a number between 1 and 5."))


def _ask_path() -> str | None:
    """Paste-a-path fallback when no GUI file picker is available."""
    try:
        raw = input("Paste the path to your .docx file: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return raw.strip('"').strip("'") or None


def _pick_file() -> str | None:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        # Headless / tkinter not installed: README promises a paste prompt.
        return _ask_path()
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        path = filedialog.askopenfilename(
            title="Select your Word document",
            filetypes=[("Word documents", "*.docx"), ("All files", "*.*")],
        )
        root.destroy()
    except Exception:
        # A broken display server is the same as no picker.
        return _ask_path()
    return path or None


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Extracted from ``main`` so the flag contract (in particular the
    ``--open`` / ``--no-open`` default) can be unit-tested without
    running the whole pipeline.
    """
    parser = argparse.ArgumentParser(
        prog="qcaa_word_count.py",
        description="Estimate the QCAA word count of a .docx response.",
    )
    parser.add_argument("file", nargs="?",
                        help=".docx file (omit to use file picker)")

    # Preset modes (mutually exclusive)
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--summary", action="store_true",
                   help="Print only the count, then exit (fastest)")
    g.add_argument("--preview-only", action="store_true",
                   help="Generate the HTML preview without prompting "
                        "or saving decisions")
    g.add_argument("--check", action="store_true",
                   help="Compare this run's count to the last saved run")
    g.add_argument("--review", action="store_true",
                   help="Interactive review (same as menu option 2)")
    g.add_argument("--include-all", action="store_true",
                   help="Accept all suggestions (same as menu option 1)")

    # State
    parser.add_argument("--no-save", action="store_true",
                        help="Don't save decisions after this run")
    parser.add_argument("--no-load", action="store_true",
                        help="Ignore any saved decisions file")
    parser.add_argument("--reset", action="store_true",
                        help="Delete saved decisions, then run normally")

    # Output
    # One destination, two flags: --no-open turns browser opening off and
    # --open turns it back on. The default is to open, because the HTML
    # preview is the main way the tool is meant to be read.
    parser.add_argument("--open", dest="open_browser", action="store_true",
                        default=True,
                        help="Open the HTML preview in your browser (default)")
    parser.add_argument("--no-open", dest="open_browser", action="store_false",
                        help="Write the HTML preview but don't open it")
    parser.add_argument("--serve", dest="serve", action="store_true",
                        default=True,
                        help="Make decisions in the browser and save them "
                             "live (default)")
    parser.add_argument("--no-serve", dest="serve", action="store_false",
                        help="Answer the prompts in the terminal instead")
    parser.add_argument("--html-path", help="Path for the HTML preview")
    parser.add_argument("--report", choices=["json", "csv"],
                        help="Export a full decision log")
    parser.add_argument("--report-path", help="Path for the decision log")
    parser.add_argument("--why", metavar="TOKEN",
                        help="Explain how one token is classified and exit")
    parser.add_argument("--apply-overrides",
                        help="Path to qcaa_overrides.json from the HTML preview")
    # Info / meta
    parser.add_argument("--explain", action="store_true",
                        help="Print the QCAA rules and exit")
    parser.add_argument("--tutorial", action="store_true",
                        help="Re-run the first-run tutorial")
    return parser


def _load_overrides(path: str) -> dict | None:
    """Read a qcaa_overrides.json file produced by the HTML preview.

    Returns the raw payload (``{"spans": {...}, "tables": {...},
    "total": N}``) and lets ``pipeline._apply_user_overrides`` normalise
    the shape, so there is exactly one place that understands the
    format. Older flat/legacy files are passed through unchanged.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(red(f"Couldn't read overrides file: {e}"))
        return None
    if not isinstance(payload, dict):
        print(red("Overrides file must contain a JSON object."))
        return None

    spans = payload.get("spans") or {}
    tables = payload.get("tables") or {}
    blocks = payload.get("blocks") or {}
    footnotes = payload.get("footnotes") or {}
    citations = payload.get("citations_counted") or []
    applied = len(spans) + len(tables) + len(blocks) + len(footnotes) + len(citations)
    if applied:
        print(grey(f"  Applying {applied} override(s) from {path}"))
    elif payload.get("overrides"):
        print(grey(f"  Applying overrides from {path}"))
    else:
        print(yellow(f"  No decisions found in {path}."))
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    overrides = None
    if args.apply_overrides:
        overrides = _load_overrides(args.apply_overrides)
        if overrides is None:
            return 2

    if args.explain:
        print(QCAA_RULES_TEXT)
        return 0

    if args.why:
        from .helpers import explain_line

        print()
        print(explain_line(args.why))
        print()
        return 0

    if args.tutorial:
        run_tutorial_if_first_time(force=True)
        return 0

    # First-run tutorial (only if no preset flag was given)
    preset_given = any([args.summary, args.preview_only, args.check,
                        args.review, args.include_all])
    if not preset_given:
        run_tutorial_if_first_time(force=False)

    if args.file:
        path = args.file
    else:
        path = _pick_file() or ""
        if not path:
            print(red("No file selected."))
            return 1

    # [FIX 1] Exit correctly when the user picks option 5.
    if args.summary:
        mode = "summary"
    elif args.preview_only:
        mode = "preview"
    elif args.check:
        mode = "check"
    elif args.review:
        mode = "review"
    elif args.include_all:
        mode = "include-all"
    else:
        chosen = _startup_choice()
        if chosen is None:
            return 0
        mode = chosen

    # These modes return before the export step, so asking for a report
    # silently produced no file. Refuse instead of ignoring the flag.
    if args.report and mode in ("summary", "preview"):
        parser.error(f"--report has no effect with --{mode}; "
                     f"run --check, --review or --include-all instead")
    if args.report_path and not args.report:
        parser.error("--report-path needs --report json (or csv)")

    return run(
        path,
        mode=mode,
        auto_accept=False,
        open_browser=args.open_browser,
        save=not args.no_save,
        load=not args.no_load,
        reset=args.reset,
        show_diff=args.check,
        export_format=args.report,
        export_path=args.report_path,
        html_path=args.html_path,
        overrides=overrides,
        serve=args.serve,
    )