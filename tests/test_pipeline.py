"""End-to-end tests for the QCAA word count pipeline.

Each test builds a .docx on the fly, runs the production pipeline with
auto_accept=True (no interactive prompts), and asserts a known count.

These are deliberately hand-checkable: each fixture has a comment
explaining the expected count, including the heading (headings count
under QCAA rules).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest

from docx import Document as DocxDocument
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls


def _make_docx(paragraphs: list[str], path: str,
               heading: str = "Introduction") -> None:
    """Build a .docx with an optional body heading.

    The heading matters: the tool relies on Heading styles to tell a
    title page from body text, and a headed document is the normal case.
    Headings themselves count as words, so callers must add 1 for it.
    """
    doc = DocxDocument()
    if heading:
        doc.add_heading(heading, level=1)
    for p in paragraphs:
        doc.add_paragraph(p)
    doc.save(path)


def _add_text_box(paragraph, text: str) -> None:
    """Insert a Word text box (VML shape) holding ``text`` into a paragraph."""
    run = paragraph.add_run()
    xml = (
        f'<w:pict {nsdecls("w")}>'
        '<v:shape xmlns:v="urn:schemas-microsoft-com:vml">'
        f'<v:textbox><w:txbxContent><w:p><w:r><w:t>{text}</w:t></w:r></w:p>'
        '</w:txbxContent></v:textbox></v:shape></w:pict>'
    )
    run._r.append(parse_xml(xml))


def _prepare_document(path: str):
    """Run the production pipeline up to (and including) auto-resolution."""
    from qcaa_word_count.interactive import resolve_all
    from qcaa_word_count.pipeline import _prepare

    document = _prepare(path)
    with contextlib.redirect_stdout(io.StringIO()):
        resolve_all(document, auto_accept=True)
    return document


def _run(path: str) -> dict:
    """Run the real pipeline end-to-end with auto-accept and return the result.

    Uses the production ``_prepare`` (rather than re-assembling the
    pipeline steps here) so the tests exercise exactly the order the
    tool uses.
    """
    from qcaa_word_count.count import count_words

    return count_words(_prepare_document(path))


class TestBasicCounting(unittest.TestCase):
    def test_plain_paragraph(self):
        # heading "Introduction" (1) + "The quick brown fox jumps over
        # the lazy dog" (9) = 10
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["The quick brown fox jumps over the lazy dog"], path)
            self.assertEqual(_run(path)["total"], 10)

    def test_numbers_excluded(self):
        # heading (1) + "There were 5 cats" -> "There were cats" (3) = 4
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["There were 5 cats"], path)
            self.assertEqual(_run(path)["total"], 4)

    def test_number_with_unit_counts_the_unit(self):
        # heading (1) + "The mass was 5kg" (4).
        # "5kg" is one measurement token and a unit counts under the
        # QCAA rules, so this is 4 words, not 3.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["The mass was 5kg"], path)
            self.assertEqual(_run(path)["total"], 5)

    def test_unit_alone_counts(self):
        # heading (1) + "measured in kg" (3) = 4
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["measured in kg"], path)
            self.assertEqual(_run(path)["total"], 4)

    def test_symbol_excluded(self):
        # heading (1) + "the + sign" -> "the sign" (2) = 3
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["the + sign"], path)
            self.assertEqual(_run(path)["total"], 3)

    def test_equation_excluded(self):
        # heading (1) + "x = 5" -> 0 (variable, symbol, number) = 1
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["x = 5"], path)
            self.assertEqual(_run(path)["total"], 1)

    def test_abbreviations_units_and_formulas_count(self):
        # heading (1) + LPG, KOH, HCl, H2O, CO2 all count (5) plus the
        # connecting prose (3: "and", "and", "are") = 9
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["LPG KOH HCl H2O CO2 are and and"], path)
            self.assertEqual(_run(path)["total"], 9)


class TestRegions(unittest.TestCase):
    def test_references_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("This is body text with five words.")
            doc.add_heading("References", level=1)
            doc.add_paragraph("Smith, J. (2020). A book. Publisher.")
            doc.save(path)
            # heading "Introduction" (1) + body (7) = 8.
            # The "References" heading and its entry are excluded.
            self.assertEqual(_run(path)["total"], 8)

    def test_short_opening_without_heading_is_not_lost(self):
        # Regression: a document that opens with short paragraphs and no
        # Heading styles used to become 100% "title page" and report 0.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_paragraph("The experiment failed.")
            doc.add_paragraph("This is a normal body paragraph.")
            doc.save(path)
            # "The experiment failed." (3) + "This is a normal body
            # paragraph." (6) = 9
            self.assertEqual(_run(path)["total"], 9)

    def test_cover_page_with_stated_count_stays_excluded(self):
        # A real cover page announces its word count, so it must NOT be
        # rescued into the body.
        from qcaa_word_count.stated import extract_stated_count

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(
                ["Hour Maker", "A Business Pitch", "Edward Carroll",
                 "Word count: 797"],
                path, heading="",
            )
            document = _prepare_document(path)
            self.assertEqual(extract_stated_count(document), 797)
            self.assertEqual(_run(path)["total"], 0)


class TestCitations(unittest.TestCase):
    def test_apa_citation_excluded(self):
        # heading (1) + "Research shows this is true" (5) = 6;
        # "(Smith, 2020)." is excluded.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(
                ["Research shows this is true (Smith, 2020)."], path,
            )
            self.assertEqual(_run(path)["total"], 6)


class TestTextBoxes(unittest.TestCase):
    def test_text_box_counted_exactly_once(self):
        # Regression: box text was counted both in the host paragraph and
        # as its own TEXT_BOX block.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            para = doc.add_paragraph("Body paragraph here.")
            _add_text_box(para, "Boxed caption text")
            doc.save(path)

            document = _prepare_document(path)
            # heading (1) + body (3) + box (3) = 7
            from qcaa_word_count.count import count_words
            self.assertEqual(count_words(document)["total"], 7)

            # The host paragraph must not contain the box text.
            paragraphs = [b for b in document.blocks
                          if b.block_type.value == "paragraph"]
            self.assertTrue(paragraphs)
            for block in paragraphs:
                self.assertNotIn("Boxed caption text", block.text)


class TestTables(unittest.TestCase):
    def test_data_table_excluded(self):
        # heading (1) + "Body text goes here." (4) = 5; numbers-only
        # table is raw data and is excluded.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Body text goes here.")
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "1"
            table.cell(0, 1).text = "2"
            table.cell(1, 0).text = "3"
            table.cell(1, 1).text = "4"
            doc.save(path)
            self.assertEqual(_run(path)["total"], 5)


class TestCaptions(unittest.TestCase):
    def _document_with(self, path: str, text: str):
        doc = DocxDocument()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Body text here.")
        doc.add_paragraph(text)
        doc.save(path)
        return _prepare_document(path)

    def test_prose_figure_is_not_a_caption(self):
        # "Figure 3 shows the trend." is prose, not a caption.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            document = self._document_with(path, "Figure 3 shows the trend.")
            captions = [b for b in document.blocks if b.is_visual]
            self.assertEqual(captions, [])

    def test_labeled_caption_is_flagged(self):
        # "Figure 3: Trend over time" is a caption and is flagged for
        # review (the user decides whether it counts).
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            document = self._document_with(path, "Figure 3: Trend over time")
            captions = [b for b in document.blocks if b.is_visual]
            self.assertEqual(len(captions), 1)


class TestUserOverrides(unittest.TestCase):
    def _document(self, path: str):
        _make_docx(["One two three."], path)
        return _prepare_document(path)

    def _payload_for_first_counted(self, document):
        from qcaa_word_count.model import Decision

        target = next(
            s for b in document.blocks for s in b.spans
            if s.decision_record.decision == Decision.COUNT
        )
        return f"{target.source.block_index}:{target.source.char_start}"

    def test_new_payload_shape_applies(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            document = self._document(path)
            before = count_words(document)["total"]
            sid = self._payload_for_first_counted(document)
            with contextlib.redirect_stdout(io.StringIO()):
                _apply_user_overrides(
                    document, {"spans": {sid: "exclude"}, "tables": {},
                               "total": before},
                )
            self.assertEqual(count_words(document)["total"], before - 1)

    def test_legacy_envelope_still_applies(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            document = self._document(path)
            before = count_words(document)["total"]
            sid = self._payload_for_first_counted(document)
            with contextlib.redirect_stdout(io.StringIO()):
                _apply_user_overrides(
                    document, {"overrides": {"spans": {sid: "exclude"}}},
                )
            self.assertEqual(count_words(document)["total"], before - 1)

    def test_html_export_shape_is_read_by_cli(self):
        # Regression: the HTML preview exports {spans, tables, total},
        # but the CLI used to look only for a top-level "overrides" key
        # and silently applied nothing.
        from qcaa_word_count.cli import _load_overrides

        payload = {
            "spans": {"0:0": "exclude", "4:12": "count"},
            "tables": {"0": "exclude_all"},
            "total": 42,
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "qcaa_overrides.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(_load_overrides(path), payload)

    def test_missing_overrides_file_returns_none(self):
        from qcaa_word_count.cli import _load_overrides

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(_load_overrides("does-not-exist.json"))


class TestBrowserDecisions(unittest.TestCase):
    """Decisions made in the HTML preview rather than the terminal."""

    def _document(self, path):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.pipeline import _prepare

        document = _prepare(path)
        resolve_all(document, suggestions_only=True)
        return document

    def test_suggestions_leave_no_prompt_unanswered(self):
        from qcaa_word_count.count import count_words

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("The quick brown fox jumps over the lazy dog.")
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "Design"
            table.cell(0, 1).text = "Advantage"
            table.cell(1, 0).text = "Flying wing"
            table.cell(1, 1).text = "Low drag"
            doc.save(path)

            document = self._document(path)
            self.assertIsNotNone(document.tables[0].answer)
            self.assertGreater(count_words(document)["total"], 0)

    def test_table_headers_only_override(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "Design"
            table.cell(0, 1).text = "Advantage"
            table.cell(1, 0).text = "Flying wing"
            table.cell(1, 1).text = "Low drag"
            doc.save(path)

            document = self._document(path)
            _apply_user_overrides(document, {"tables": {"0": "headers_only"}})
            result = count_words(document)
            # heading (1) + header row (2); the data row does not count
            self.assertEqual(result["total"], 3)
            self.assertEqual(document.tables[0].answer.value, "headers_only")

    def test_counted_citation_is_restored(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["Some prose (Smith, 2020)."], path)
            document = self._document(path)
            before = count_words(document)["total"]

            _apply_user_overrides(
                document, {"citations_counted": ["(Smith, 2020)"]},
            )
            # "(Smith," counts again; "2020)." is still a number.
            self.assertEqual(count_words(document)["total"], before + 1)

    def test_block_override_counts_an_excluded_section(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.model import Region
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["Body text here."], path)
            document = self._document(path)
            before = count_words(document)["total"]

            target = None
            for block in document.blocks:
                block.region = Region.REFERENCES
                from qcaa_word_count.regions import apply_regional_decisions
                apply_regional_decisions(document)
                if block.region_record.decision.value == "exclude":
                    target = block.block_index
                    break

            self.assertIsNotNone(target)
            excluded = count_words(document)["total"]
            self.assertLess(excluded, before)
            _apply_user_overrides(document, {"blocks": {str(target): "count"}})
            self.assertGreater(count_words(document)["total"], excluded)

    def test_footnote_override(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.model import Footnote
        from qcaa_word_count.pipeline import _apply_user_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["Body text."], path)
            document = self._document(path)
            document.footnotes.append(Footnote(
                footnote_id="1", text="A commentary note.", kind="footnote",
                suggestion="commentary",
            ))
            before = count_words(document)["total"]
            _apply_user_overrides(document, {"footnotes": {"1": "count"}})
            self.assertEqual(count_words(document)["total"], before + 3)

    def test_span_override_survives_save_and_load(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.pipeline import _apply_user_overrides
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two three four."], path)
            document = self._document(path)
            target = None
            for block in document.blocks:
                for span in block.spans:
                    if span.text.startswith("four"):
                        target = f"{span.source.block_index}:{span.source.char_start}"
            self.assertIsNotNone(target)

            _apply_user_overrides(document, {"spans": {target: "exclude"}})
            total = count_words(document)["total"]
            save_path = os.path.join(tmp, "decisions.json")
            save_decisions(document, path, save_path=save_path, total=total)

            reloaded = self._document(path)
            load_decisions(reloaded, save_path)
            self.assertEqual(count_words(reloaded)["total"], total)

    def test_audit_export_does_not_replace_saved_decisions(self):
        from qcaa_word_count.pipeline import run

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two three."], path)
            with contextlib.redirect_stdout(io.StringIO()):
                run(path, mode="include-all", open_browser=False, save=True,
                    export_format="json", serve=False)
            decisions = os.path.join(tmp, "t_qcaa_decisions.json")
            audit = os.path.join(tmp, "t_qcaa_audit.json")
            self.assertTrue(os.path.isfile(audit))
            with open(decisions, encoding="utf-8") as f:
                self.assertIn("version", json.load(f))
            with open(audit, encoding="utf-8") as f:
                self.assertNotIn("version", json.load(f))


class TestTableCountingModes(unittest.TestCase):
    """Table answers must agree between the tool and the preview page."""

    def _calc_docx(self, path):
        """A table the classifier suggests excluding (calculation)."""
        doc = DocxDocument()
        doc.add_heading("Introduction", level=1)
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Mass"
        table.cell(0, 1).text = "Force"
        table.cell(1, 0).text = "5"
        table.cell(1, 1).text = "98"
        doc.save(path)

    def test_include_all_counts_tables_despite_suggestions(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.model import TableAnswer
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._calc_docx(path)
            document = _prepare(path)
            self.assertEqual(document.tables[0].suggestion.value, "raw_data")

            # "Include everything" must not fall back to the table
            # suggestion (which is exclude for a calculation table).
            with contextlib.redirect_stdout(io.StringIO()):
                resolve_all(document, auto_accept=True)
            self.assertEqual(document.tables[0].answer, TableAnswer.COUNT_ALL)

    def test_review_mode_keeps_table_suggestion(self):
        from qcaa_word_count.pipeline import recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._calc_docx(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document, _ = recompute_with_overrides(
                    path, "review", {}, save=False, load=False,
                )
            self.assertEqual(document.tables[0].answer.value, "exclude_all")

    def test_recompute_include_all_counts_tables(self):
        from qcaa_word_count.model import TableAnswer
        from qcaa_word_count.pipeline import recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._calc_docx(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document, _ = recompute_with_overrides(
                    path, "include-all", {}, save=False, load=False,
                )
            self.assertEqual(document.tables[0].answer, TableAnswer.COUNT_ALL)

    def test_preview_marks_word_kind_on_excluded_table(self):
        """Every span carries its word-level kind, whatever the table answer.

        The browser needs this to recolour a table when the user clicks
        "Count words": a whole-table exclusion rewrites data-rule to
        T-EXCLUDE-ALL, losing the word/number distinction.
        """
        from qcaa_word_count.count import count_words
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.output.html import build_html_preview
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._calc_docx(path)
            document = _prepare(path)
            with contextlib.redirect_stdout(io.StringIO()):
                resolve_all(document, suggestions_only=True)
            self.assertEqual(document.tables[0].answer.value, "exclude_all")
            html_text = build_html_preview(document, count_words(document))
            self.assertIn('data-kind="word"', html_text)
            self.assertIn('data-kind="number"', html_text)
            # The excluded table's spans keep their kind, not just a rule.
            table_html = html_text.split('data-table-index="0"', 1)[1]
            self.assertIn('data-kind="word"', table_html)

    def test_save_failure_warns_instead_of_raising(self):
        from qcaa_word_count.model import Document
        from qcaa_word_count import pipeline

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two."], path)
            document = Document(filename="t.docx")
            original = pipeline.save_decisions

            def boom(*args, **kwargs):
                raise PermissionError(13, "Permission denied", "t.json")

            pipeline.save_decisions = boom
            pipeline._SAVE_WARNING_SHOWN = False
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    saved = pipeline._save_or_warn(document, path, 2)
            finally:
                pipeline.save_decisions = original
            self.assertFalse(saved)
            self.assertIn("Couldn't save your decisions", out.getvalue())


class TestAnalysisRefresh(unittest.TestCase):
    """The page's analysis must follow the count, not the first render."""

    def _two_table_docx(self, path):
        doc = DocxDocument()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Some prose here.")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Mass"
        table.cell(0, 1).text = "Force"
        table.cell(1, 0).text = "5"
        table.cell(1, 1).text = "98"
        doc.save(path)

    def test_fragments_refresh_after_a_table_change(self):
        from qcaa_word_count.pipeline import (
            _browser_apply_response, recompute_with_overrides,
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._two_table_docx(path)
            with contextlib.redirect_stdout(io.StringIO()):
                _, before = recompute_with_overrides(
                    path, "review", {}, save=False, load=False,
                )
                _, after, response = _browser_apply_response(
                    path, "review", {"tables": {"0": "count_all"}},
                    save=False, load=False,
                )
            self.assertEqual(response["total"], after["total"])
            self.assertGreater(after["total"], before["total"])
            html_frags = response["html"]
            self.assertIn(str(after["total"]), html_frags["statistics"])
            self.assertIn("counted (words only)", html_frags["tables"])
            for key in ("banner", "stats_rows", "sections", "summary"):
                self.assertIn(key, html_frags)

    def test_preview_tags_citation_words_with_their_citation(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.output.html import build_html_preview
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["Some prose (Smith, 2020)."], path)
            document = _prepare(path)
            with contextlib.redirect_stdout(io.StringIO()):
                resolve_all(document, suggestions_only=True)
            html_text = build_html_preview(document, count_words(document))
            self.assertIn('data-citation="(Smith, 2020)"', html_text)

    def test_server_response_carries_the_analysis_fragments(self):
        import json as _json
        import urllib.request

        from qcaa_word_count.pipeline import _browser_apply_response
        from qcaa_word_count.server import PreviewServer

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            self._two_table_docx(path)

            def apply(payload):
                with contextlib.redirect_stdout(io.StringIO()):
                    _, _, response = _browser_apply_response(
                        path, "review", payload, save=False, load=False,
                    )
                return response

            server = PreviewServer(apply)
            server.start()
            try:
                request = urllib.request.Request(
                    server.url + "api/apply",
                    data=_json.dumps({"tables": {"0": "count_all"}}).encode(),
                    headers={"Content-Type": "application/json",
                             "X-QCAA-Token": server.token},
                )
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = _json.loads(response.read().decode("utf-8"))

                # A page that does not know the session token cannot
                # rewrite the decisions.
                import urllib.error
                forged = urllib.request.Request(
                    server.url + "api/apply",
                    data=b'{"tables": {}}',
                    headers={"Content-Type": "application/json"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(forged, timeout=30)
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()
            finally:
                server.stop()

            self.assertTrue(data["ok"])
            self.assertIn("html", data)
            self.assertIn(
                "counted (words only)", data["html"]["tables"],
            )


class TestReliabilityFixes(unittest.TestCase):
    """Regressions for the reliability audit (wrong-block / wrong-count bugs)."""

    def test_duplicate_blocks_restore_the_one_that_was_overridden(self):
        from qcaa_word_count.model import Decision
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Repeated line.")
            doc.add_paragraph("Middle prose sentence here.")
            doc.add_paragraph("Repeated line.")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            targets = [b for b in document.blocks if b.text.strip() == "Repeated line."]
            targets[1].region_record.as_manual_override(
                Decision.EXCLUDE, reason="second one only",
            )
            save_path = os.path.join(tmp, "d.json")
            save_decisions(document, path, save_path=save_path, total=1)

            with contextlib.redirect_stdout(io.StringIO()):
                reloaded = _prepare(path)
            load_decisions(reloaded, save_path, docx_path=path)
            same = [b for b in reloaded.blocks if b.text.strip() == "Repeated line."]
            self.assertEqual(same[0].region_record.decision.value, "count")
            self.assertEqual(same[1].region_record.decision.value, "exclude")

    def test_identical_tables_keep_their_own_answers(self):
        from qcaa_word_count.model import TableAnswer
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import load_decisions, save_decisions
        from qcaa_word_count.tables import apply_table_answer

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Prose.")
            for _ in range(2):
                table = doc.add_table(rows=2, cols=2)
                table.cell(0, 0).text = "Mass"
                table.cell(0, 1).text = "Force"
                table.cell(1, 0).text = "5"
                table.cell(1, 1).text = "98"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            for table, answer in zip(document.tables,
                                     (TableAnswer.EXCLUDE_ALL,
                                      TableAnswer.HEADERS_ONLY)):
                table.answer = answer
                apply_table_answer(table, answer, "test")
            save_path = os.path.join(tmp, "d.json")
            save_decisions(document, path, save_path=save_path, total=1)

            with contextlib.redirect_stdout(io.StringIO()):
                reloaded = _prepare(path)
            load_decisions(reloaded, save_path, docx_path=path)
            self.assertEqual(
                [t.answer.value if t.answer else None for t in reloaded.tables],
                ["exclude_all", "headers_only"],
            )

    def test_footnote_and_endnote_with_the_same_id_do_not_collide(self):
        from qcaa_word_count.model import Document, Footnote
        from qcaa_word_count.pipeline import _apply_user_overrides

        document = Document(filename="t.docx")
        document.footnotes = [
            Footnote(footnote_id="1", text="A note.", kind="footnote"),
            Footnote(footnote_id="1", text="An endnote.", kind="endnote"),
        ]
        _apply_user_overrides(document, {"footnotes": {"endnote:1": "count"}})
        self.assertIsNone(document.footnotes[0].answer)
        self.assertEqual(document.footnotes[1].answer, "count")

    def test_changed_docx_is_reported_on_load(self):
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two three."], path)
            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            save_path = os.path.join(tmp, "d.json")
            save_decisions(document, path, save_path=save_path, total=3)
            os.utime(path, (0, 0))          # pretend the .docx changed

            with contextlib.redirect_stdout(io.StringIO()):
                reloaded = _prepare(path)
            stats = load_decisions(reloaded, save_path, docx_path=path)
            self.assertTrue(stats["docx_changed"])

    def test_save_leaves_no_temp_file(self):
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two three."], path)
            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            save_path = save_decisions(document, path, total=3)
            self.assertTrue(os.path.isfile(save_path))
            self.assertEqual(
                [n for n in os.listdir(tmp) if n.endswith(".tmp")], [],
            )
            with open(save_path, encoding="utf-8") as f:
                json.load(f)   # still valid JSON

    def test_ambiguous_table_suggests_counting(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=3, cols=2)
            rows = [("Design", "Advantage"), ("Flying wing", "Low drag"),
                    ("Conventional", "Cheap")]
            for r, (a, b) in enumerate(rows):
                table.cell(r, 0).text = a
                table.cell(r, 1).text = b
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, suggestions_only=True)
            self.assertEqual(document.tables[0].suggestion.value, "ambiguous")
            self.assertEqual(document.tables[0].answer.value, "count_all")

    def test_caption_suggestion_excludes(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("The reaction rate rose with temperature.")
            doc.add_paragraph("Figure 1: Reaction rate versus temperature.")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, suggestions_only=True)
            captions = [b for b in document.blocks if b.is_visual]
            self.assertTrue(captions)
            for block in captions:
                self.assertEqual(block.region_record.decision.value, "exclude")

    def test_statistics_count_table_words(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.output import compute_statistics
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("alpha beta gamma delta.")
            table = doc.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "one two"
            table.cell(0, 1).text = "three four"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, auto_accept=True)
            result = count_words(document)
            stats = compute_statistics(document, result)
            self.assertEqual(stats["total_alpha_words"], result["total"])

    def test_text_box_inside_a_table_cell_is_counted(self):
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=1, cols=1)
            _add_text_box(table.cell(0, 0).paragraphs[0], "Callout word")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            self.assertIn("Callout word", document.tables[0].rows[0][0].text)


class TestCliFlags(unittest.TestCase):
    def test_html_preview_opens_by_default(self):
        from qcaa_word_count.cli import _build_parser

        self.assertTrue(_build_parser().parse_args([]).open_browser)

    def test_no_open_suppresses_browser(self):
        from qcaa_word_count.cli import _build_parser

        args = _build_parser().parse_args(["--no-open"])
        self.assertFalse(args.open_browser)

    def test_open_flag_is_explicit_and_wins(self):
        from qcaa_word_count.cli import _build_parser

        args = _build_parser().parse_args(["--no-open", "--open"])
        self.assertTrue(args.open_browser)


class TestDecisionLog(unittest.TestCase):
    def test_json_export_contains_all_blocks(self):
        from qcaa_word_count.ingest import ingest
        from qcaa_word_count.output import export_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            _make_docx(["One two three."], path)
            result = _run(path)
            document = ingest(path)
            json_out = export_decisions(document, result, format="json")
            self.assertIn("total", json_out)
            self.assertIn("blocks", json_out)


class TestAuditFixes(unittest.TestCase):
    """Regressions for the full audit: provenance, override order, export."""

    def test_word_override_inside_a_table_survives_a_table_override(self):
        from qcaa_word_count.pipeline import _prepare, recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Some prose here.")
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "someword"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            span = document.tables[0].rows[0][0].spans[0]
            sid = f"{span.source.block_index}:{span.source.char_start}"
            with contextlib.redirect_stdout(io.StringIO()):
                _, result = recompute_with_overrides(
                    path, "review",
                    {"tables": {"0": "count_all"}, "spans": {sid: "exclude"}},
                    save=False, load=False,
                )
            # heading (1) + prose (3) + table word excluded = 4.
            self.assertEqual(result["total"], 4)

    def test_auto_accept_is_not_saved_as_manual(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Body prose here.")
            doc.add_heading("Appendix A", level=1)
            doc.add_paragraph("Appendix words here.")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, auto_accept=True)
            appendix = [b for b in document.blocks
                        if b.region.value == "appendix"]
            self.assertTrue(appendix)
            self.assertTrue(all(b.region_record.source == "default"
                                for b in appendix))

            save_path = os.path.join(tmp, "d.json")
            save_decisions(document, path, save_path=save_path,
                           total=1)
            with open(save_path, encoding="utf-8") as f:
                payload = json.load(f)
            self.assertEqual(payload["blocks"], [])
            self.assertEqual(payload["tables"], [])
            self.assertEqual(payload["footnotes"], [])

            # A fresh review still asks about (and defaults to excluding)
            # the appendix.
            with contextlib.redirect_stdout(io.StringIO()):
                fresh = _prepare(path)
            load_decisions(fresh, save_path, docx_path=path)
            with contextlib.redirect_stdout(io.StringIO()):
                resolve_all(fresh, suggestions_only=True)
            for block in fresh.blocks:
                if block.region.value == "appendix":
                    self.assertEqual(
                        block.region_record.decision.value, "exclude")

    def test_legacy_auto_accept_block_is_ignored_on_load(self):
        from qcaa_word_count.model import Decision
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Body prose here.")
            doc.add_heading("Appendix A", level=1)
            doc.add_paragraph("Appendix words here.")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            appendix = next(b for b in document.blocks
                            if b.region.value == "appendix")
            appendix.region_record.as_manual_override(
                Decision.COUNT, reason="Auto-accepted (--default)")
            save_path = os.path.join(tmp, "d.json")
            save_decisions(document, path, save_path=save_path, total=1)

            with contextlib.redirect_stdout(io.StringIO()):
                fresh = _prepare(path)
            stats = load_decisions(fresh, save_path, docx_path=path)
            self.assertEqual(stats["restored"], 0)
            for block in fresh.blocks:
                if block.region.value == "appendix":
                    self.assertNotEqual(
                        block.region_record.source, "manual")

    def test_summary_uses_suggestions_not_count_everything(self):
        from qcaa_word_count.pipeline import run

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Body prose here.")
            doc.add_heading("Appendix A", level=1)
            doc.add_paragraph("Appendix words here.")
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "42"
            doc.save(path)

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = run(path, mode="summary", open_browser=False,
                         save=False, serve=False)
            self.assertEqual(rc, 0)
            # suggestion defaults: heading + prose (4); appendix and the
            # raw-data table are excluded.
            self.assertIn("\t4", out.getvalue())

    def test_suggestions_restore_citations_inside_tables(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "Claim (Smith, 2020)"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, suggestions_only=True)
            rules = [s.decision_record.rule_id
                     for cell in document.tables[0].iter_cells()
                     for s in cell.spans]
            self.assertIn("I-CITATION", rules)

    def test_export_includes_table_cells_and_footnote_spans(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.model import Footnote
        from qcaa_word_count.output import export_decisions
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.count import count_words

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "Cell words"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, suggestions_only=True)
            document.footnotes.append(Footnote(
                footnote_id="1", text="A commentary note.",
                kind="footnote", suggestion="commentary",
            ))
            document.footnotes[0].answer = "count"
            result = count_words(document)

            payload = json.loads(export_decisions(
                document, result, format="json"))
            self.assertEqual(
                payload["tables"][0]["cells"][0]["text"], "Cell words")
            self.assertTrue(payload["tables"][0]["cells"][0]["spans"])
            self.assertTrue(payload["footnotes"][0]["spans"])

            csv_text = export_decisions(document, result, format="csv")
            self.assertIn("table 1 r0c0", csv_text)
            self.assertIn("footnote 1", csv_text)

    def test_table_citation_is_tagged_for_recolouring(self):
        from qcaa_word_count.interactive import resolve_all
        from qcaa_word_count.output.html import build_html_preview
        from qcaa_word_count.pipeline import _prepare
        from qcaa_word_count.count import count_words

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.docx")
            doc = DocxDocument()
            doc.add_heading("Introduction", level=1)
            table = doc.add_table(rows=1, cols=1)
            table.cell(0, 0).text = "Claim (Smith, 2020)"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                resolve_all(document, suggestions_only=True)
            html_text = build_html_preview(document, count_words(document))
            table_html = html_text.split('data-table-index="0"', 1)[1]
            self.assertIn('data-citation="(Smith, 2020)"', table_html)

    def test_report_flags_are_rejected_for_summary(self):
        from qcaa_word_count.cli import main

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                main(["--summary", "--report", "json", "anything.docx"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
