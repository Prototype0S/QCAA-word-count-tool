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

    def test_single_trailing_reference_entry_is_excluded(self):
        from qcaa_word_count.model import Block, BlockType, Document, Region
        from qcaa_word_count.regions import detect_regions

        document = Document(filename="x.docx")
        texts = [
            "Body prose that opens the report. It has two sentences.",
            "Smith, J. (2020). A book. Publisher.",
        ]
        for i, text in enumerate(texts):
            block = Block(block_type=BlockType.PARAGRAPH, block_index=i)
            block.raw_text = text
            document.blocks.append(block)
        detect_regions(document)
        self.assertEqual(document.blocks[1].region, Region.REFERENCES)

    def test_single_weak_url_line_is_not_a_reference(self):
        from qcaa_word_count.model import Block, BlockType, Document, Region
        from qcaa_word_count.regions import detect_regions

        document = Document(filename="x.docx")
        texts = [
            "Body prose that opens the report. It has two sentences.",
            "See https://example.com",
        ]
        for i, text in enumerate(texts):
            block = Block(block_type=BlockType.PARAGRAPH, block_index=i)
            block.raw_text = text
            document.blocks.append(block)
        detect_regions(document)
        self.assertNotEqual(document.blocks[1].region, Region.REFERENCES)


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

    def test_measurement_in_parentheses_is_not_an_equation(self):
        from qcaa_word_count.helpers import classify_span
        from qcaa_word_count.model import Decision

        # Regression: a leading bracket defeated number+unit matching, so
        # the "°" then matched the equation rule. Temperature in brackets
        # must count exactly like a temperature without them.
        for tok in ("(26°C),", "40°C,", "80°C)", "(5kg),", "[37°C]"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.rule_id, "I-MEASUREMENT", tok)
            self.assertEqual(rec.decision, Decision.COUNT, tok)

    def test_composite_units_count(self):
        from qcaa_word_count.helpers import classify_span, is_unit_token
        from qcaa_word_count.model import Decision

        for tok in ("5m/s", "5kg/m³", "5N·m", "5J/kg·K", "5m/s²"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.decision, Decision.COUNT, tok)
        for tok in ("km/h", "m/s", "N·m"):
            self.assertTrue(is_unit_token(tok), tok)
        # Variables squared remain equations, and a prose "and/or" word
        # is not mistaken for a unit.
        self.assertEqual(classify_span("v²")[1].rule_id, "I-EQUATION")
        self.assertEqual(classify_span("and/or")[1].rule_id, "I-WORD")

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


class TestExtractionRegressions(unittest.TestCase):
    """Content controls, nested tables, text boxes, numbered headings."""

    def _docx(self, tmp, name, build):
        import docx

        path = f"{tmp}/{name}"
        doc = docx.Document()
        build(doc)
        doc.save(path)
        return path

    def _prepare(self, path):
        import contextlib
        import io

        from qcaa_word_count.pipeline import _prepare

        with contextlib.redirect_stdout(io.StringIO()):
            return _prepare(path)

    def test_content_control_paragraph_is_read(self):
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_paragraph("Alpha beta gamma delta.")
                sdt = parse_xml(
                    f'<w:sdt {nsdecls("w")}><w:sdtPr/><w:sdtContent>'
                    f'<w:p><w:r><w:t>Sdt words inside control.</w:t></w:r>'
                    f'</w:p></w:sdtContent></w:sdt>')
                doc.element.body.insert(len(doc.element.body) - 1, sdt)

            document = self._prepare(self._docx(tmp, "sdt.docx", build))
            texts = [b.raw_text for b in document.blocks]
            self.assertIn("Sdt words inside control.", texts)

    def test_nested_table_text_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_paragraph("Intro paragraph for the nested table case.")
                outer = doc.add_table(rows=1, cols=2)
                outer.cell(0, 0).text = "Outer header"
                inner = outer.cell(0, 1).add_table(rows=1, cols=2)
                inner.cell(0, 0).text = "Inner one"
                inner.cell(0, 1).text = "Inner two"

            document = self._prepare(self._docx(tmp, "nested.docx", build))
            cells = [c.text for row in document.tables[0].rows for c in row]
            joined = " | ".join(cells)
            self.assertIn("Inner one", joined)
            self.assertIn("Inner two", joined)

    def test_text_box_is_not_duplicated_by_alternate_content(self):
        from docx.oxml import parse_xml

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                para = doc.add_paragraph("Host paragraph words here.")
                alt = parse_xml(
                    '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats'
                    '.org/markup-compatibility/2006">'
                    '<mc:Choice Requires="wps">'
                    '<w:drawing xmlns:w="http://schemas.openxmlformats.org/'
                    'wordprocessingml/2006/main"><w:txbxContent><w:p><w:r>'
                    '<w:t>Box words inside</w:t></w:r></w:p></w:txbxContent>'
                    '</w:drawing></mc:Choice>'
                    '<mc:Fallback><w:pict xmlns:w="http://schemas.openxmlformats'
                    '.org/wordprocessingml/2006/main"><w:txbxContent><w:p><w:r>'
                    '<w:t>Box words inside</w:t></w:r></w:p></w:txbxContent>'
                    '</w:pict></mc:Fallback></mc:AlternateContent>')
                para._element.append(alt)

            document = self._prepare(self._docx(tmp, "box.docx", build))
            matches = [b for b in document.blocks
                       if b.raw_text == "Box words inside"]
            self.assertEqual(len(matches), 1, [b.raw_text for b in document.blocks])

    def test_numbered_heading_triggers_regions(self):
        from qcaa_word_count.model import Block, BlockType, Document
        from qcaa_word_count.regions import detect_regions

        document = Document(filename="x.docx")
        texts = [("h", "6. References"),
                 ("p", "Smith, J. (2020). A book. Publisher."),
                 ("h", "7. Appendix A: Raw Data"),
                 ("p", "Raw readings were taken across four trials.")]
        for i, (kind, text) in enumerate(texts):
            block = Block(
                block_type=(BlockType.HEADING if kind == "h"
                            else BlockType.PARAGRAPH),
                block_index=i, style_name="Heading 1")
            block.raw_text = text
            document.blocks.append(block)
        detect_regions(document)
        self.assertEqual(document.blocks[0].region.value, "references")
        self.assertEqual(document.blocks[2].region.value, "appendix")

    def test_contents_typed_as_plain_text(self):
        from qcaa_word_count.model import Block, BlockType, Document
        from qcaa_word_count.regions import detect_regions

        document = Document(filename="x.docx")
        texts = ["Body prose that opens this report. It has two sentences.",
                 "Contents", "Aim .......... 1", "Method .......... 2"]
        for i, text in enumerate(texts):
            block = Block(block_type=BlockType.PARAGRAPH, block_index=i)
            block.raw_text = text
            document.blocks.append(block)
        detect_regions(document)
        self.assertEqual(document.blocks[1].region.value, "contents")
        self.assertEqual(document.blocks[2].region.value, "contents")

    def test_byline_needs_a_name(self):
        from qcaa_word_count.captions import looks_like_caption
        from qcaa_word_count.model import Block

        def kind(text):
            block = Block(block_type=BlockType.PARAGRAPH)
            block.raw_text = text
            return looks_like_caption(block)

        self.assertTrue(kind("By Edward Carroll")[0])
        self.assertFalse(kind("By 2020, the project was complete.")[0])
        self.assertFalse(
            kind("By comparing the two designs, the student found it.")[0])

    def test_prose_with_a_table_label_is_not_a_caption(self):
        from qcaa_word_count.captions import looks_like_caption
        from qcaa_word_count.model import Block

        def kind(text):
            block = Block(block_type=BlockType.PARAGRAPH)
            block.raw_text = text
            return looks_like_caption(block)

        self.assertFalse(kind("Table 2 contains the results of the experiment.")[0])
        self.assertFalse(kind("Table 2-3 shows the results.")[0])
        self.assertTrue(kind("Table 2: Mean drag coefficient by wing.")[0])

    def test_stated_count_with_spaced_thousands_and_parenthetical(self):
        from qcaa_word_count.model import Block, Document, Region
        from qcaa_word_count.stated import extract_stated_count

        def stated(text):
            document = Document(filename="x.docx")
            block = Block(block_type=BlockType.PARAGRAPH)
            block.raw_text = text
            block.region = Region.TITLE_PAGE
            document.blocks.append(block)
            return extract_stated_count(document)

        self.assertEqual(stated("Word count: 1 180"), 1180)
        self.assertEqual(stated("Word count (excluding references): 1180"), 1180)
        self.assertEqual(stated("Word count: 1,180"), 1180)

    def test_appendix_subsection_heading_keeps_appendix(self):
        from qcaa_word_count.model import Block, BlockType, Document
        from qcaa_word_count.regions import detect_regions

        document = Document(filename="x.docx")
        specs = [("h", 1, "Appendix A: Data"),
                 ("p", 2, "Appendix prose that belongs to the appendix."),
                 ("h", 2, "References"),
                 ("p", 2, "More appendix prose after a subsection heading.")]
        for i, (kind, level, text) in enumerate(specs):
            block = Block(
                block_type=(BlockType.HEADING if kind == "h"
                            else BlockType.PARAGRAPH),
                block_index=i, style_name=f"Heading {level}")
            block.raw_text = text
            document.blocks.append(block)
        detect_regions(document)
        self.assertEqual(document.blocks[-1].region.value, "appendix")


class TestClassifierRegressions(unittest.TestCase):
    """Citation forms, article 'a', superscript units, unit labels."""

    def test_citation_locators_and_particles(self):
        from qcaa_word_count.citations import find_apa_citations

        for text, expected in [
            ("(Smith, 2020 p. 12)", "(Smith, 2020 p. 12)"),
            ("(Smith, 2020, para. 4)", "(Smith, 2020, para. 4)"),
            ("(van der Berg, 2020)", "(van der Berg, 2020)"),
            ("(Smith et al. 2020)", "(Smith et al. 2020)"),
            ("(Smith & Jones 2020, para. 3)", "(Smith & Jones 2020, para. 3)"),
        ]:
            matches = [m for m, _ in find_apa_citations(text)]
            self.assertIn(expected, matches, text)

    def test_article_a_survives_equation_heavy_text(self):
        from qcaa_word_count.helpers import classify_span

        _, rec = classify_span("a", equation_heavy=True)
        self.assertEqual(rec.decision.name, "COUNT")

    def test_superscript_and_degree_measurements_count(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("5m²", "5.2m²", "45°", "45°C"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.decision.name, "COUNT", tok)

    def test_single_letter_words_are_not_labelled_units(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("a", "A", "C", "s", "in"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.rule_id, "I-WORD", tok)
        # ...but they are still units next to a number.
        for tok in ("5m", "5in", "30s"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.rule_id, "I-MEASUREMENT", tok)


class TestPreviewRegressions(unittest.TestCase):
    """Template injection, statistics, span ids, reading time."""

    def _render(self, tmp, name, build, mode="include-all"):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import recompute_with_overrides

        path = f"{tmp}/{name}"
        doc = docx.Document()
        build(doc)
        doc.save(path)
        with contextlib.redirect_stdout(io.StringIO()):
            document, result = recompute_with_overrides(
                path, mode, {}, save=False, load=False)
        return document, result

    def test_document_text_cannot_inject_html(self):
        from qcaa_word_count.output.html import build_html_preview

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_heading("Report <img src=x onerror=alert(1)> title",
                                level=1)
                doc.add_paragraph("Body {{summary_json}} words here.")

            document, result = self._render(tmp, "xss.docx", build)
            html = build_html_preview(document, result)
            markup = html.split("<script>")[0]
            self.assertNotIn("<img src=x", markup)
            self.assertIn("&lt;img src=x", markup)
            # The placeholder in the document must survive verbatim.
            self.assertIn("{{summary_json}}", html)

    def test_adjacent_tables_do_not_double_count_statistics(self):
        from qcaa_word_count.output.stats import compute_statistics

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_paragraph("Intro paragraph for the table case.")
                for _ in range(2):
                    table = doc.add_table(rows=2, cols=2)
                    table.cell(0, 0).text = "Header one"
                    table.cell(0, 1).text = "Header two"
                    table.cell(1, 0).text = "Value one"
                    table.cell(1, 1).text = "Value two"

            document, result = self._render(tmp, "tables.docx", build)
            stats = compute_statistics(document, result)
            self.assertEqual(
                sum(s["words"] for s in stats["sections"]), result["total"],
            )

    def test_span_ids_are_unique_across_many_tables(self):
        import re

        from qcaa_word_count.output.html import build_html_preview

        with tempfile.TemporaryDirectory() as tmp:
            def build(doc):
                doc.add_paragraph("Intro paragraph for the id case.")
                first = doc.add_table(rows=11, cols=2)
                for r in range(11):
                    first.cell(r, 0).text = f"row{r}"
                    first.cell(r, 1).text = "value"
                second = doc.add_table(rows=1, cols=2)
                second.cell(0, 0).text = "second"
                second.cell(0, 1).text = "cell"

            document, result = self._render(tmp, "ids.docx", build)
            ids = re.findall(r'data-span-id="([^"]+)"',
                             build_html_preview(document, result))
            self.assertEqual(len(ids), len(set(ids)), "duplicate span ids")

    def test_reading_time_rounds_half_up(self):
        from qcaa_word_count.output.html import _reading_minutes

        self.assertEqual(_reading_minutes({"total": 500}), 3)
        self.assertEqual(_reading_minutes({"total": 100}), 1)
        self.assertEqual(_reading_minutes({"total": 0}), 1)


class TestExplainAndNotices(unittest.TestCase):
    """--why trace, table evidence, unicode normalisation, unread content."""

    def test_explain_matches_classify(self):
        from qcaa_word_count.helpers import classify_span, explain_token

        corpus = ["5v", "5kg", "3d", "45°", "5m²", "100%", "E=mc^2",
                  "a", "(Smith,", "2020)", "Figure", "ﬁnal", "５kg",
                  "x", "kg", "30m", "https://example.com", "C6",
                  "H₂O", "CO₂", "Ca²⁺", "SO₄²⁻"]
        for tok in corpus:
            _, rec = classify_span(tok)
            steps = explain_token(tok)
            first_match = next((name for name, matched, _ in steps if matched),
                               "ordinary word")
            expected = {
                "I-MEASUREMENT": "number + unit",
                "I-NUMBER-UNIT": "number + unit",
                "I-EQUATION": "equation",
                "I-CHEMICAL-FORMULA": "chemical formula",
                "I-SYMBOL": "symbol",
                "I-NUMBER": "number",
                "I-UNIT": "unit",
                "I-URL": "URL",
                "I-VARIABLE": "single-letter variable",
                "I-LABEL": "criterion label",
                "I-WORD": "ordinary word",
            }.get(rec.rule_id, "ordinary word")
            self.assertEqual(first_match, expected, f"{tok} -> {rec.rule_id}")

    def test_unicode_forms_are_normalised_for_matching(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("５kg", "５v", "ﬁnal"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.decision.name, "COUNT", tok)
        _, rec = classify_span("２０２４")
        self.assertEqual(rec.rule_id, "I-NUMBER")

    def test_table_evidence_is_recorded(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/table.docx"
            doc = docx.Document()
            doc.add_paragraph("Intro paragraph for the table evidence case.")
            table = doc.add_table(rows=2, cols=2)
            table.cell(0, 0).text = "Header words here"
            table.cell(0, 1).text = "Header two"
            table.cell(1, 0).text = "Value one"
            table.cell(1, 1).text = "Value two"
            doc.save(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document, result = recompute_with_overrides(
                    path, "review", {}, save=False, load=False)
            self.assertTrue(document.tables[0].evidence)
            self.assertIn("evidence", result["tables"][0])

    def test_first_page_header_is_reported_as_not_counted(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/first-header.docx"
            doc = docx.Document()
            doc.add_paragraph("Body words that should count.")
            section = doc.sections[0]
            section.different_first_page_header_footer = True
            section.first_page_header.paragraphs[0].text = "First page header"
            doc.save(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            self.assertTrue(any("header" in n.lower()
                                for n in document.notices))

    def test_headers_and_footers_are_reported_as_not_counted(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/header.docx"
            doc = docx.Document()
            doc.add_paragraph("Body words that should count.")
            doc.sections[0].header.paragraphs[0].text = "Running head words"
            doc.save(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
            self.assertTrue(any("header" in n.lower()
                                for n in document.notices))


class TestStressTestFindings(unittest.TestCase):
    """Regressions found while reconciling the tool against a manual count.

    Email addresses, dates, spaced units with a power ("20 m²"), statistics
    written with "<", and the terminal "include everything from here on"
    option, which set the flag but kept prompting.
    """

    def test_email_address_is_not_a_word(self):
        from qcaa_word_count.helpers import classify_span

        _, rec = classify_span("test@example.com")
        self.assertEqual(rec.rule_id, "I-EMAIL")
        self.assertEqual(rec.decision.name, "EXCLUDE")
        # Trailing punctuation and brackets are stripped before matching.
        for tok in ("test@example.com,", "(test@example.com)",
                    "first.last+tag@mail.example.org."):
            self.assertEqual(classify_span(tok)[1].rule_id, "I-EMAIL", tok)

    def test_email_only_changes_the_count_by_one_word(self):
        import contextlib
        import io

        import docx

        from qcaa_word_count.pipeline import recompute_with_overrides

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/email.docx"
            doc = docx.Document()
            doc.add_paragraph(
                "An email address such as test@example.com contains tokens.")
            doc.save(path)
            with contextlib.redirect_stdout(io.StringIO()):
                _, result = recompute_with_overrides(
                    path, "review", {}, save=False, load=False)
            # "An email address such as contains tokens." = 7 words.
            self.assertEqual(result["total"], 7)

    def test_dates_are_numbers_not_equations(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("3/4/2026", "2026-12-01", "01.11.2026"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.rule_id, "I-DATE", tok)
            self.assertEqual(rec.decision.name, "EXCLUDE", tok)

    def test_spaced_unit_with_a_power_still_counts(self):
        from qcaa_word_count.helpers import classify_span

        _, rec = classify_span("m²")
        self.assertEqual((rec.rule_id, rec.decision.name), ("I-UNIT", "COUNT"))
        _, rec = classify_span("cm³")
        self.assertEqual(rec.decision.name, "COUNT")
        # Variables squared are still arithmetic.
        for tok in ("x²", "v²", "r²"):
            self.assertEqual(classify_span(tok)[1].rule_id, "I-EQUATION", tok)

    def test_statistics_with_comparison_operators_are_excluded(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("p<0.05", "p>0.05", "p≤0.01", "n>30"):
            self.assertEqual(
                classify_span(tok)[1].decision.name, "EXCLUDE", tok)

    def test_vulgar_fractions_are_numbers(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("½", "⅓", "2½"):
            self.assertEqual(classify_span(tok)[1].rule_id, "I-NUMBER", tok)

    def test_include_everything_stops_prompting(self):
        import contextlib
        import io
        from unittest import mock

        import docx

        from qcaa_word_count import interactive
        from qcaa_word_count.model import TableAnswer
        from qcaa_word_count.pipeline import _prepare

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/two_tables.docx"
            doc = docx.Document()
            doc.add_paragraph("Intro paragraph before the tables.")
            for _ in range(2):
                table = doc.add_table(rows=2, cols=2)
                table.cell(0, 0).text = "Header one"
                table.cell(0, 1).text = "Header two"
                table.cell(1, 0).text = "Value one"
                table.cell(1, 1).text = "Value two"
            doc.save(path)
            with contextlib.redirect_stdout(io.StringIO()):
                document = _prepare(path)
                with mock.patch.object(interactive, "_menu",
                                       return_value="all") as menu:
                    auto = interactive.resolve_tables(
                        document, auto_accept=False)
            self.assertTrue(auto)
            self.assertEqual(menu.call_count, 1, "prompted after 'all'")
            self.assertTrue(all(t.answer == TableAnswer.COUNT_ALL
                                for t in document.tables))


class TestChemicalFormulaeAndReporting(unittest.TestCase):
    """Regressions for the audit fixes: subscripts, span source, unresolved."""

    def _spans(self, text):
        from qcaa_word_count.helpers import make_spans_for_text
        return make_spans_for_text(text, block_index=0)

    def test_subscripted_formulae_count_like_ascii_ones(self):
        from qcaa_word_count.helpers import classify_span

        for tok in ("H₂O", "CO₂", "CaCO₃", "SO₄²⁻", "Ca²⁺", "H2O", "CO2",
                    "NaCl", "NaOH"):
            _, rec = classify_span(tok)
            self.assertEqual(rec.decision.name, "COUNT", tok)

    def test_alphanumeric_labels_are_not_formulae(self):
        from qcaa_word_count.helpers import is_chemical_formula

        for tok in ("C6", "A4", "x²", "3D"):
            self.assertFalse(is_chemical_formula(tok), tok)

    def test_explain_reports_formula_step(self):
        from qcaa_word_count.helpers import explain_token

        steps = explain_token("H₂O")
        names = [name for name, matched, _ in steps if matched]
        self.assertIn("chemical formula", names)

    def test_table_answer_source_is_attributed(self):
        from qcaa_word_count.model import (
            Block, BlockType, Table, TableAnswer,
        )
        from qcaa_word_count.tables import apply_table_answer

        def make_table():
            cell = Block(block_type=BlockType.TABLE_CELL)
            cell.raw_text = "Flying wing"
            cell.spans = self._spans(cell.raw_text)
            table = Table(rows=[[cell]])
            return table

        suggested = make_table()
        apply_table_answer(suggested, TableAnswer.COUNT_ALL,
                           reason="Suggested by the tool", source="auto")
        self.assertTrue(all(s.decision_record.source == "auto"
                            for s in suggested.iter_cells().__next__().spans))

        answered = make_table()
        apply_table_answer(answered, TableAnswer.COUNT_ALL,
                           reason="User answered")
        self.assertTrue(all(s.decision_record.source == "manual"
                            for s in answered.iter_cells().__next__().spans))

    def test_unresolved_block_is_reported_not_silently_dropped(self):
        from qcaa_word_count.count import count_words
        from qcaa_word_count.model import (
            Block, BlockType, Decision, DecisionRecord, Document, Region,
        )

        block = Block(block_type=BlockType.PARAGRAPH, region=Region.BODY)
        block.raw_text = "three words here"
        block.spans = self._spans(block.raw_text)
        block.region_record = DecisionRecord(decision=Decision.UNDECIDED)

        result = count_words(Document(blocks=[block]))
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["unresolved_spans"], 3)

    def test_table_token_count_is_spans_not_words(self):
        from qcaa_word_count.model import Block, BlockType, Table

        cell = Block(block_type=BlockType.TABLE_CELL)
        cell.raw_text = "12 kg"
        cell.spans = self._spans(cell.raw_text)
        table = Table(rows=[[cell]])
        self.assertEqual(table.token_count, 2)
        self.assertEqual(table.word_count, table.token_count)


if __name__ == "__main__":
    unittest.main()

