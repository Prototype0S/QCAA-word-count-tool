"""Regression tests for the span/region/citation accuracy rules.

Converted from a pytest-only file (pytest is not a dependency of this
tool, so the tests never ran). Run with:

    python -m unittest tests.test_accuracy -v
"""
from __future__ import annotations

import tempfile
import unittest

from qcaa_word_count.citations import (
    _author_is_plausible,
    find_apa_citations,
)
from qcaa_word_count.helpers import (
    classify_span,
    is_equation_token,
    is_number_unit_token,
)
from qcaa_word_count.model import (
    Block, BlockType, Citation, Decision, Document, Region, SourceLocation, Span,
)
from qcaa_word_count.regions import (
    _looks_like_body_prose,
    _looks_like_reference,
)


class TestOrdinals(unittest.TestCase):
    def test_ordinals_are_not_number_units(self):
        for tok in ("1st", "2nd", "3rd", "4th", "10th", "21st"):
            self.assertFalse(is_number_unit_token(tok), tok)

    def test_tech_adjectives_are_not_number_units(self):
        for tok in ("3D", "4K", "5G", "2FA"):
            self.assertFalse(is_number_unit_token(tok), tok)

    def test_real_units_are_still_number_units(self):
        for tok in ("5kg", "100km", "2mL", "37°C"):
            self.assertTrue(is_number_unit_token(tok), tok)


class TestCompoundNumbers(unittest.TestCase):
    def test_compound_numbers_are_not_equations(self):
        for tok in ("1-to-1", "2-in-1", "3-on-3", "1-by-1"):
            self.assertFalse(is_equation_token(tok), tok)


class TestCitationPunctuation(unittest.TestCase):
    def _make_doc(self, text: str) -> Document:
        from qcaa_word_count.helpers import make_spans_for_text

        doc = Document(filename="test.docx")
        block = Block(block_type=BlockType.PARAGRAPH, block_index=0)
        block.raw_text = text
        block.spans = make_spans_for_text(text, block_index=0)
        block.region = Region.BODY
        doc.blocks.append(block)
        return doc

    def test_sentence_final_citation_fully_excluded(self):
        from qcaa_word_count.citations import apply_citation_exclusions

        doc = self._make_doc("Some text (Smith, 2020).")
        doc.citations = [Citation(text="(Smith, 2020)", source="auto")]
        apply_citation_exclusions(doc)
        counted = [s.text for s in doc.blocks[0].spans
                   if s.decision_record.decision == Decision.COUNT]
        self.assertNotIn("(Smith,", counted)
        self.assertNotIn("2020).", counted)

    def test_citation_mid_sentence_fully_excluded(self):
        from qcaa_word_count.citations import apply_citation_exclusions

        doc = self._make_doc("As (Smith, 2020) argued.")
        doc.citations = [Citation(text="(Smith, 2020)", source="auto")]
        apply_citation_exclusions(doc)
        counted = [s.text for s in doc.blocks[0].spans
                   if s.decision_record.decision == Decision.COUNT]
        self.assertNotIn("(Smith,", counted)
        self.assertNotIn("2020)", counted)


class TestNonAuthorCitation(unittest.TestCase):
    def test_figure_year_not_a_citation(self):
        self.assertEqual(find_apa_citations("(Figure, 2020)"), [])

    def test_table_year_not_a_citation(self):
        self.assertEqual(find_apa_citations("(Table, 2019)"), [])

    def test_smith_year_is_a_citation(self):
        result = find_apa_citations("(Smith, 2020)")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][0], "(Smith, 2020)")

    def test_corporate_multiword_is_a_citation(self):
        result = find_apa_citations("(Australian Bureau of Statistics, 2026)")
        self.assertEqual(len(result), 1)

    def test_malformed_period_comma_is_a_citation(self):
        result = find_apa_citations("(Australian Bureau of Statistics. , 2026)")
        self.assertEqual(len(result), 1)


class TestEquationHeavyBrackets(unittest.TestCase):
    def _make_span(self, text: str) -> Span:
        return Span(text=text, source=SourceLocation(0, 0, len(text)))

    def test_prose_bracket_in_equation_heavy_is_word(self):
        _, rec = classify_span("(labelled", equation_heavy=True)
        self.assertEqual(rec.decision, Decision.COUNT)

    def test_numeric_bracket_in_equation_heavy_is_equation(self):
        _, rec = classify_span("(3.5)", equation_heavy=True)
        self.assertEqual(rec.decision, Decision.EXCLUDE)

    def test_single_letter_bracket_in_equation_heavy_is_equation(self):
        _, rec = classify_span("(m)", equation_heavy=True)
        self.assertEqual(rec.decision, Decision.EXCLUDE)


class TestReferenceDetection(unittest.TestCase):
    def test_apa_entry(self):
        self.assertTrue(_looks_like_reference(
            "Smith, J. (2020). The title. CUP."))

    def test_author_year_entry(self):
        self.assertTrue(_looks_like_reference("Smith (2020). A report."))

    def test_author_and_year_entry(self):
        self.assertTrue(_looks_like_reference(
            "Smith and Jones (2020). A report."))

    def test_organisation_year_entry(self):
        self.assertTrue(_looks_like_reference(
            "Australian Bureau of Statistics (2026). National population estimate."
        ))

    def test_url_entry(self):
        self.assertTrue(_looks_like_reference(
            "Retrieved 20 October 2026, from https://example.com/report.pdf"
        ))

    def test_entry_with_stray_period(self):
        self.assertTrue(_looks_like_reference(
            "Australian Bureau of Statistics. . (2026). Quarterly estimates "
            "[Data set]. . https://dataexplorer.abs.gov.au/vis?tm=Quarterly"
        ))

    def test_entry_with_data_set_period(self):
        self.assertTrue(_looks_like_reference(
            "Australian Bureau of Statistics. (2026). Quarterly estimates "
            "[Data set]. https://dataexplorer.abs.gov.au/"
        ))

    def test_long_prose_with_url_is_not_reference(self):
        self.assertFalse(_looks_like_reference(
            "In 2020 the Reserve Bank published a report on the state of the "
            "economy. It found that growth had slowed significantly. This was "
            "confirmed by subsequent analysis. The pattern continued into the "
            "following year. Economists remain divided on the causes. "
            "https://example.com/paper"
        ))

    def test_prose_with_year_and_journal_hint_is_not_reference(self):
        self.assertFalse(_looks_like_reference(
            "In 2020 the Journal of Economics published a study. The findings "
            "were significant. Further work is needed. This was confirmed. "
            "The pattern continued."
        ))


class TestTitlePageProse(unittest.TestCase):
    def test_short_title_is_not_prose(self):
        self.assertFalse(_looks_like_body_prose("Hour Maker"))

    def test_byline_is_not_prose(self):
        self.assertFalse(_looks_like_body_prose(
            "A Business Pitch By Edward Carroll"))

    def test_stated_count_line_is_not_prose(self):
        self.assertFalse(_looks_like_body_prose("Word Count: 1500"))

    def test_two_sentences_is_prose(self):
        self.assertTrue(_looks_like_body_prose(
            "What am I trying to make? An app to help young students."))

    def test_one_long_sentence_is_prose(self):
        self.assertTrue(_looks_like_body_prose(
            "I chose the name Hour Maker as it captures the core idea of the "
            "business to help young people."
        ))


class TestCitationPersistence(unittest.TestCase):
    def test_manual_citations_survive_round_trip(self):
        from qcaa_word_count.state import load_decisions, save_decisions

        with tempfile.TemporaryDirectory() as tmp:
            save_path = f"{tmp}/state.json"
            doc = Document(filename="test.docx")
            doc.citations = [Citation(text="(ABS, 2026)", source="manual")]
            save_decisions(doc, "fake.docx", save_path=save_path, total=100)

            doc2 = Document(filename="test.docx")
            load_decisions(doc2, save_path)
            self.assertTrue(any(
                c.text == "(ABS, 2026)" and c.source == "manual"
                for c in doc2.citations
            ))


class TestTokeniser(unittest.TestCase):
    def test_tokenize_splits_on_whitespace_only(self):
        from qcaa_word_count.helpers import tokenize

        self.assertEqual(tokenize("Hello, world (Smith, 2020)."),
                         ["Hello,", "world", "(Smith,", "2020)."])


class TestCitationBoundaries(unittest.TestCase):
    def test_symbol_beside_a_citation_is_not_a_citation(self):
        """A punctuation-only token proves nothing about containment."""
        from qcaa_word_count.citations import (
            _all_alnum_in_citations,
        )

        block_text = "shown as (Smith, 2020). = 2400% increase"
        start = block_text.index("=")
        in_citation, _ = _all_alnum_in_citations(
            block_text, start, start + 1,
            [(block_text.index("(Smith"), block_text.index(")") + 1, "auto")],
        )
        self.assertFalse(in_citation)

    def test_software_name_is_not_a_citation(self):
        from qcaa_word_count.citations import find_apa_citations

        self.assertEqual(find_apa_citations("We used Excel (2016) for this."), [])
        self.assertEqual(
            find_apa_citations("The fit was made in Fusion (2021)."), [],
        )

    def test_prose_opener_with_a_year_is_not_a_citation(self):
        from qcaa_word_count.citations import find_apa_citations

        text = "See the method (refer to the appendix, 2020) for detail."
        self.assertEqual(find_apa_citations(text), [])

    def test_real_citation_still_detected(self):
        from qcaa_word_count.citations import find_apa_citations

        self.assertEqual(
            [m for m, _ in find_apa_citations("Rate rose (Smith, 2020).")],
            ["(Smith, 2020)"],
        )


class TestRegionRegressions(unittest.TestCase):
    """Regressions for the reliability audit (structure detection)."""

    def _prepare(self, path):
        import contextlib, io

        from qcaa_word_count.pipeline import _prepare

        with contextlib.redirect_stdout(io.StringIO()):
            return _prepare(path)

    def _docx(self, tmp, name, build):
        import docx

        path = f"{tmp}/{name}"
        doc = docx.Document()
        build(doc)
        doc.save(path)
        return path

    def test_cover_page_with_a_heading_title_is_excluded(self):
        from qcaa_word_count.stated import extract_stated_count

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("10.3 Student Experiment Report", level=1)
                doc.add_paragraph("By Edward Carroll")
                doc.add_paragraph("Word Count: 1180")
                doc.add_heading("Rationale:", level=1)
                doc.add_paragraph("Temperature affects reaction rates.")

            document = self._prepare(self._docx(tmp, "a.docx", build))
            regions = [b.region.value for b in document.blocks]
            self.assertEqual(regions[:3], ["title_page"] * 3)
            self.assertEqual(regions[3], "body")
            self.assertEqual(extract_stated_count(document), 1180)

    def test_body_opening_with_its_own_heading_is_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("Introduction", level=1)
                doc.add_paragraph("The quick brown fox jumps over the lazy dog.")
                doc.add_heading("Overview", level=1)
                doc.add_paragraph("More prose follows here.")

            document = self._prepare(self._docx(tmp, "b.docx", build))
            for block in document.blocks:
                self.assertEqual(block.region.value, "body", block.text[:30])

    def test_two_body_paragraphs_quoting_links_are_not_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("Introduction", level=1)
                doc.add_paragraph("Design prose paragraph one explains the method.")
                doc.add_paragraph(
                    "I printed the front gear from "
                    "https://www.thingiverse.com/thing:30139 and it fitted."
                )
                doc.add_paragraph(
                    "The rear gear came from "
                    "https://www.thingiverse.com/thing:594578 which worked too."
                )

            document = self._prepare(self._docx(tmp, "c.docx", build))
            regions = [b.region.value for b in document.blocks]
            self.assertNotIn("references", regions)

    def test_lettered_appendix_heading_is_an_appendix(self):
        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("Introduction", level=1)
                doc.add_paragraph("Body prose that should count.")
                doc.add_heading("Appendix A: Raw Data", level=1)
                doc.add_paragraph("This appendix paragraph has ten words in it.")

            document = self._prepare(self._docx(tmp, "d.docx", build))
            self.assertEqual(document.blocks[-1].region.value, "appendix")

    def test_references_heading_with_a_parenthetical_is_recognised(self):
        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("Introduction", level=1)
                doc.add_paragraph("Body prose.")
                doc.add_heading("References (APA 7)", level=1)
                doc.add_paragraph("Smith, J. (2020). A book. Publisher.")

            document = self._prepare(self._docx(tmp, "e.docx", build))
            self.assertEqual(document.blocks[-1].region.value, "references")


class TestRunConcatenation(unittest.TestCase):
    """Word splits words across runs; we must not invent spaces."""

    def _text(self, para):
        from qcaa_word_count.helpers import _extract_text_from_element

        return _extract_text_from_element(para._element)[0]

    def test_word_split_across_runs_stays_one_word(self):
        import docx

        doc = docx.Document()
        para = doc.add_paragraph()
        first = para.add_run("G")
        first.bold = True
        para.add_run("rade 10 students")
        self.assertEqual(self._text(para), "Grade 10 students")

    def test_suffix_split_across_runs_stays_one_word(self):
        import docx

        doc = docx.Document()
        para = doc.add_paragraph()
        para.add_run("The tool was design")
        run = para.add_run("ed for students.")
        run.italic = True
        self.assertEqual(self._text(para), "The tool was designed for students.")
        from qcaa_word_count.helpers import make_spans_for_text

        tokens = [s.text for s in make_spans_for_text(self._text(para), 0)]
        self.assertNotIn("ed", tokens)

    def test_existing_spaces_survive(self):
        import docx

        doc = docx.Document()
        para = doc.add_paragraph()
        para.add_run("Hello ")
        para.add_run("world")
        self.assertEqual(self._text(para), "Hello world")

    def test_dropped_math_object_keeps_words_apart(self):
        import docx

        doc = docx.Document()
        para = doc.add_paragraph()
        para.add_run("radius")
        # An inline math object, as Word would create for "r".
        omath = para._element.makeelement(
            "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath", {}
        )
        para._element.append(omath)
        para.add_run("squared")
        self.assertEqual(self._text(para), "radius squared")


class TestUnitAndMergeRegressions(unittest.TestCase):
    """Units, tech adjectives and merged table cells (accuracy audit 2)."""

    def test_lowercase_and_electronic_units_count(self):
        from qcaa_word_count.helpers import classify_span
        from qcaa_word_count.model import Decision

        for tok in ("5v", "15V", "1000uf", "1000uF", "1000µF", "470uF,",
                    "12rpm", "60hz", "60Hz", "30M", "10Ω", "5mA", "3m"):
            _, rec = classify_span(tok)
            self.assertEqual(
                rec.decision, Decision.COUNT, f"{tok} -> {rec.rule_id}",
            )

    def test_tech_adjectives_are_words_not_equations(self):
        from qcaa_word_count.helpers import classify_span
        from qcaa_word_count.model import Decision, SpanType

        for tok in ("3d", "3D", "2d", "4k", "5g"):
            span_type, rec = classify_span(tok)
            self.assertEqual(rec.decision, Decision.COUNT, tok)
            self.assertEqual(span_type, SpanType.WORD, tok)

    def test_numbered_first_heading_is_body_not_title_page(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/section.docx"
            doc = docx.Document()
            doc.add_heading("3. Building the Solution", level=1)
            doc.add_paragraph(
                "The prototype was assembled from laser cut plywood today."
            )
            doc.add_heading("Results", level=1)
            doc.add_paragraph("The drone flew for two minutes in the test.")
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            self.assertEqual(document.blocks[0].region.value, "body")
            self.assertGreater(
                sum(1 for s in document.blocks[0].spans
                    if s.decision_record.decision.name == "COUNT"),
                0,
            )

    def test_vertically_merged_cell_is_counted_once(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/merged.docx"
            doc = docx.Document()
            doc.add_paragraph(
                "Intro paragraph with enough words to look like body prose."
            )
            table = doc.add_table(rows=3, cols=2)
            table.cell(1, 0).merge(table.cell(2, 0))
            table.cell(1, 0).text = "Vertical Cell Words"
            table.cell(1, 1).text = "10"
            table.cell(2, 1).text = "30"
            doc.save(path)

            with contextlib.redirect_stdout(io.StringIO()):
                document, _ = recompute_with_overrides(
                    path, "include-all", {}, save=False, load=False,
                )
            texts = [c.text for row in document.tables[0].rows for c in row]
            self.assertEqual(
                texts.count("Vertical Cell Words"), 1, texts,
            )
            self.assertEqual(texts.count("30"), 1, texts)


if __name__ == "__main__":
    unittest.main()
