import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from contract_chunker import (
    ExtractedPage, Source, build_records, extract_pypdf_pages, extract_unstructured_pages, find_sections,
    record_path, run,
)


def make_source(*pages):
    return Source([ExtractedPage(text) for text in pages])


def chunks(source, max_chars=12_000, max_lines=201):
    return build_records(source, find_sections(source), "fictional.pdf", True, max_chars, max_lines)


class StructureTests(unittest.TestCase):
    def test_listings_definitions_and_prose_references(self):
        source = make_source(
            "Example Transit Agreement",
            "TABLE OF CONTENTS\nARTICLE 22A\nRest periods .... 4\n"
            "22A.1 Night work .... 4\nSECTION II - OPERATIONS\nTraining .... 5",
            "ADDENDA\nAddendum Page\n1 Payment .... 10\n2 Training .... 11",
            "ALPHABETICAL INDEX\nDuty .... 3\nTraining .... 5",
            "DEFINITIONS\nI  Terminal:\n  The place where a trip begins.\n"
            "III\n\nAn eligible worker is one with at least:\n12\nmonths' experience.",
            "SECTION II\nOPERATIONS",
            "ARTICLE 22A\nRest Periods\n22A.1 An employee may use the intervals in\n"
            "Article 30\nfor the required work.\nArticle 41 at the terminal still applies.\n"
            "Article 90 - Training\nApplies on weekdays only.\n65A.5 is also referenced.",
            "The exception for night duty follows.\n22A.2 Employees may request an extension.",
            "ARTICLE 65A — Safety Equipment\n65A.5 Safety checks happen monthly.",
            "APPENDIX A — Allowances\nAllowance: 24 units.",
            "ADDENDUM 2: Training\nTraining counts toward eligibility.",
            "SUPPLEMENTAL AGREEMENT\nSigned by both parties.",
        )
        records = chunks(source)
        supplements = [r for r in records if r.chunk_type == "supplement"]
        self.assertEqual([r.section_type for r in supplements], [
            "front_matter", "contents", "index", "index", "definitions", "section",
            "appendix", "addendum", "supplement",
        ])
        definitions = next(r for r in supplements if r.section_type == "definitions")
        self.assertIn("I  Terminal:\n  The place", definitions.text)
        self.assertIn("\nIII\n\n", definitions.text)
        self.assertIn("\n12\n", definitions.text)
        articles = [r.article for r in records if r.chunk_type == "article"]
        self.assertEqual(articles, ["22A", "65A"])
        paragraphs = [r for r in records if r.chunk_type == "paragraph"]
        self.assertEqual([r.paragraph for r in paragraphs], ["22A.1", "22A.2", "65A.5"])
        self.assertEqual([(r.page_start, r.page_end) for r in paragraphs], [(7, 8), (8, 8), (9, 9)])
        self.assertIn("Article 30\nfor the required work.", paragraphs[0].text)
        for record in records:
            raw = source.markdown[record.source_start:record.source_end]
            self.assertIn(raw, record.text)
            self.assertEqual(record.line_start, source.markdown.count("\n", 0, record.source_start) + 1)
            self.assertEqual(record.line_end, source.markdown.count("\n", 0, record.source_end - 1) + 1)

    def test_navigation_can_end_mid_page(self):
        source = make_source(
            "TABLE OF CONTENTS\nInvoices .... 2\nSuppliers .... 3\n\n"
            "DEFINITIONS\nA. Vendor means an accredited supplier.\n\n"
            "SCHEDULE A\nInspect each sample invoice.",
            "INDEX\nInvoice .... 1\nVendor .... 2\n\nKeep records for three years.",
        )
        records = chunks(source)
        self.assertEqual([record.section_type for record in records],
                         ["contents", "definitions", "supplement", "index", "document"])
        for record, expected in zip(records, (
            "Invoices .... 2", "Vendor means", "sample invoice", "Vendor .... 2", "three years",
        )):
            self.assertIn(expected, source.markdown[record.source_start:record.source_end])

    def test_duplicate_printed_labels_have_unique_files_and_locations(self):
        source = make_source(
            "ARTICLE 5\nPayments\n5.1 First occurrence.\n\n5.2 Other provision.",
            "5.1(b) Second occurrence has the same parent label.\n5.1, Third occurrence.",
        )
        records = [r for r in chunks(source) if r.paragraph == "5.1"]
        self.assertEqual([r.file_name for r in records], [
            "article-5-5-1.md", "article-5-5-1--occurrence-2.md", "article-5-5-1--occurrence-3.md",
        ])
        self.assertEqual([r.occurrence for r in records], [1, 2, 3])
        self.assertEqual([(r.page_start, r.page_end) for r in records], [(1, 1), (2, 2), (2, 2)])
        self.assertIn("5.1(b) Second", records[1].text)
        self.assertIn("5.1, Third", records[2].text)

    def test_two_aligned_rows_preserve_layout_for_rate_grids(self):
        from contract_chunker import has_table
        header = "                     Year One     Year Two     Year Three\n"
        rates = ("Class A\n"
                 "Per hour                  3.20         3.50           3.75\n"
                 "Per day                  25.60        28.00          30.00\n")
        self.assertTrue(has_table(header + rates))
        self.assertFalse(has_table(header + rates.replace("        28.00", "                    28.00")))
        self.assertFalse(has_table("Some text    3.50    3.75\nOther text   28.00   30.00\n"))

    def test_heading_detection_does_not_rewrite_the_source(self):
        text = "  ARTICLE\t 23A  \nHours of W\u00adork\n23A.1   Units  \n\n\nI\n12\n"
        source = make_source(text)
        self.assertIn(text, source.markdown)
        article = chunks(source)[0]
        self.assertEqual(article.title, "Hours of Work")
        self.assertIn(text, article.text)


class GeneralDocumentTests(unittest.TestCase):
    def test_wrapped_references_across_pages_leave_repeated_clauses_intact(self):
        source = Source([
            ExtractedPage("ARTICLE 7\nLeave Credits\n7.4 Credits are settled under paragraph\n 103", (3,)),
            ExtractedPage(" 104", (0,)),
            ExtractedPage(
                " 105\n\n7.2(a) above and recorded monthly.\n"
                "\nNOTE: Apply the limits in paragraphs 7.1 and\n7.2, if eligible.\n"
                "\n7.2\n(a) This rule applies to daytime crews.\n"
                "\n7.2 This rule applies to evening crews.", (0,),
            ),
        ])
        records = chunks(source, max_chars=260, max_lines=30)
        paragraphs = [r for r in records if r.chunk_type == "paragraph"]
        self.assertEqual([(r.paragraph, r.occurrence) for r in paragraphs], [("7.4", 1), ("7.2", 1), ("7.2", 2)])
        parent = paragraphs[0]
        self.assertEqual((parent.page_start, parent.page_end), (1, 3))
        self.assertIn("<!-- Page 2 -->", parent.text)
        self.assertIn(" 104", parent.text)
        self.assertIn("7.2(a) above and recorded monthly.", parent.text)
        self.assertIn("7.2, if eligible.", parent.text)
        article = next(r for r in records if r.chunk_type == "article" and "7.2(a) above" in r.text)
        self.assertIn("7.4 Credits are settled", article.text)

    def test_research_chapters_sections_and_numbering_independent_of_parent(self):
        source = make_source(
            "CHAPTER IV — Protocol\nSECTION A2 — Specimens\n"
            "1.1 Collect one specimen.\n1.2 Label it upon receipt.\n\n"
            "12.50 mg per vial is the target dose.\n\n"
            "12.50     15.20     14.30\n",
            "SECTION B-3 — Consent\n1.1 Record consent.\n"
            "IV.B.2 Document an exception.\n"
            "Clause C-4: Written consent is required.\n",
            "ARTICLE V\nReporting\n1.1 Publish the final summary.\n"
            "1.2 Archive the anonymized results.\n"
            "Paragraph 2.1 describes record access in the companion policy.",
        )
        records = chunks(source)
        self.assertEqual([r.section_type for r in records if r.chunk_type == "supplement"], [
            "chapter", "section", "section",
        ])
        paragraphs = [r for r in records if r.chunk_type == "paragraph"]
        self.assertEqual([(r.section_label, r.paragraph) for r in paragraphs], [
            ("SECTION A2", "1.1"), ("SECTION A2", "1.2"), ("SECTION B-3", "1.1"),
            ("SECTION B-3", "IV.B.2"), ("SECTION B-3", "C-4"), ("ARTICLE V", "1.1"), ("ARTICLE V", "1.2"),
        ])
        self.assertEqual(len({r.file_name for r in paragraphs}), len(paragraphs))
        self.assertIn("12.50     15.20     14.30", next(r.text for r in records if r.section_label == "SECTION A2"))
        self.assertIn("Paragraph 2.1 describes record access", paragraphs[-1].text)

    def test_public_health_manual_and_procurement_attachments_without_articles(self):
        manual = make_source(
            "# safe storage\nIV. Check the expiry date before opening.\n"
            "B2. Replace damaged supplies.\n\nVENTILATION\n\nLeave air vents unobstructed.",
        )
        manual_records = chunks(manual)
        self.assertEqual([r.title for r in manual_records if r.chunk_type == "supplement"],
                         ["safe storage", "VENTILATION"])
        self.assertEqual([r.paragraph for r in manual_records if r.chunk_type == "paragraph"], ["IV", "B2"])

        tender = make_source(
            "DEFINITIONS\n1. Bidder means an eligible supplier.\n"
            "SCHEDULE 1.2 — Deliveries\nDelivery is due within 30 days.\n"
            "EXHIBIT A — Forms\nSign the acceptance certificate.\n"
            "APPENDIX B — Inspection\nCheck the serial number on arrival.\n"
            "SUPPLEMENTARY AGREEMENT\nThe supplier will provide replacement stock."
        )
        self.assertEqual([r.section_type for r in chunks(tender) if r.chunk_type == "supplement"],
                         ["definitions", "supplement", "appendix", "appendix", "supplement"])

    def test_unstructured_letter_falls_back_to_bounded_prose_and_line_chunks(self):
        source = make_source(
            "Dear customer,\n\nYour insurer received the updated contact information.\n\n"
            + "This long unbroken line verifies that the fallback can preserve every word. " * 8,
            "We will send a confirmation by mail.\n"
            "Your reference amount is\n75\nLeave this value with the surrounding prose.",
        )
        records = chunks(source, max_chars=112, max_lines=7)
        self.assertGreater(len(records), 3)
        self.assertTrue(all(r.chunk_type == "supplement" and r.section_type == "document" for r in records))
        self.assertTrue(all(len(r.text) <= 112 and len(r.text.splitlines()) <= 7 for r in records))
        self.assertTrue(all(source.markdown[r.source_start:r.source_end] in r.text for r in records))
        for line in source.lines:
            self.assertTrue(all(any(r.source_start <= n < r.source_end for r in records)
                                for n in range(line.start, line.end)))
        self.assertTrue(any(r.page_start == 2 and "\n75\n" in r.text for r in records))


class LimitsTests(unittest.TestCase):
    def test_article_parts_keep_paragraph_table_and_note_together(self):
        body = "ARTICLE 8\nPay\n8.1 Introductory clause.\n\n"
        body += "8.2 Rates:\nClass      Miles      Rate\n"
        body += "Road         100      4.25\nYard          75      3.10\n"
        body += "NOTE: Rates apply to all shifts.\n\n8.3 Review after each shift.\n"
        records = chunks(make_source(body), max_chars=190, max_lines=14)
        articles = [r for r in records if r.chunk_type == "article"]
        tables = [r for r in articles if "100      4.25" in r.text]
        self.assertEqual(len(tables), 1)
        self.assertIn("8.2 Rates:", tables[0].text)
        self.assertIn("Yard          75      3.10", tables[0].text)
        self.assertIn("NOTE: Rates apply", tables[0].text)
        self.assertTrue(all(len(r.text) <= 190 and len(r.text.splitlines()) <= 14 for r in records))

    def test_oversized_clause_preserves_every_character_and_repeats_context(self):
        lines = ["7.1 " + "A-long-unbroken-token" * 50, "(a) Exception to the rule."]
        source = make_source("ARTICLE 7\nTravel\n" + "\n".join(lines))
        records = [r for r in chunks(source, 150, 9) if r.chunk_type == "paragraph"]
        self.assertGreater(len(records), 3)
        self.assertEqual("".join(source.markdown[r.source_start:r.source_end] for r in records),
                         "\n".join(lines) + "\n")
        for part, record in enumerate(records, 1):
            self.assertEqual((record.part, record.part_count), (part, len(records)))
            self.assertIn("## Paragraph 7.1", record.text)
            self.assertLessEqual(len(record.text), 150)
            self.assertLessEqual(len(record.text.splitlines()), 9)

    def test_lettered_definitions_keep_multiline_entries_together(self):
        first = "A. Depot means the place\nwhere fictional trams are stored.\n"
        second = "B. Shift means a rostered period\nof fictional driving.\n"
        source = make_source("DEFINITIONS\n" + first + second.rstrip("\n"))
        records = chunks(source, max_chars=95)
        bodies = [source.markdown[r.source_start:r.source_end] for r in records]
        self.assertIn(first, bodies)
        self.assertIn(second, bodies)

    def test_tiny_limits_make_progress_even_between_pages(self):
        source = make_source("DEFINITIONS\n45", "\n\n", "IV")
        records = chunks(source, 1, 1)
        self.assertTrue(all(len(r.text) == 1 and len(r.text.splitlines()) == 1 for r in records))
        for line in source.lines:
            self.assertTrue(all(any(r.source_start <= n < r.source_end for r in records)
                                for n in range(line.start, line.end)))


class ExportTests(unittest.TestCase):
    def test_optional_extractor_keeps_physical_pages_and_table_scope(self):
        pdf_module = ModuleType("pypdf")
        pdf_module.PdfReader = lambda _: SimpleNamespace(pages=[None] * 3)
        partition_module = ModuleType("unstructured.partition.pdf")
        partition_module.partition_pdf = lambda **_: [
            SimpleNamespace(text="ARTICLE 1", category="Title", metadata=SimpleNamespace(page_number=1)),
            SimpleNamespace(text="1.1 Rate and classification", metadata=SimpleNamespace(page_number=1)),
            SimpleNamespace(text="ARTICLE 18\nTable value", category="Table", metadata=SimpleNamespace(page_number=3)),
        ]
        with patch.dict("sys.modules", {"pypdf": pdf_module, "unstructured.partition.pdf": partition_module}):
            source = Source(extract_unstructured_pages(Path("fictional.pdf")))
        records = chunks(source)
        self.assertEqual(source.empty_pages, [2])
        self.assertEqual([r.article for r in records if r.chunk_type == "article"], ["1"])
        paragraph = next(r for r in records if r.chunk_type == "paragraph")
        self.assertEqual((paragraph.page_start, paragraph.page_end), (1, 3))
        self.assertIn("ARTICLE 18\nTable value", paragraph.text)

    def test_indexes_match_files_and_rerun_removes_only_stale_chunks(self):
        source = make_source("DEFINITIONS\nA  Example", "ARTICLE 2\nPay\n2.1 Hours.\n2.1 Days.")
        with tempfile.TemporaryDirectory() as temp, patch("contract_chunker.extract_pdf", return_value=(source, "test")):
            output = Path(temp)
            options = (Path("fictional.pdf"), output, True, "pypdf", "auto", 12_000, 201)
            with patch("builtins.print"):
                self.assertEqual(run(*options), 0)
            jsonl = output / "contract_chunks.jsonl"
            indexed = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
            with (output / "contract_chunks.csv").open(encoding="utf-8", newline="") as stream:
                self.assertEqual([row["chunk_id"] for row in csv.DictReader(stream)],
                                 [row["chunk_id"] for row in indexed])
            for row in indexed:
                self.assertEqual(record_path(output, row["chunk_type"], row["file_name"]).read_text(encoding="utf-8"),
                                 row["text"])
            other = output / "paragraphs" / "operator-notes.md"
            other.touch()
            with patch("builtins.print"):
                self.assertEqual(run(*options[:2], False, *options[3:]), 0)
            self.assertEqual(list(other.parent.iterdir()), [other])

    def test_pypdf_page_folios_and_layout(self):
        try:
            from pypdf import PdfWriter
            from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject)
        except ImportError:
            self.skipTest("pypdf is required only for the PDF extraction test")
        writer = PdfWriter()
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        content = [
            [(303, 40, "1"), (80, 710, "ARTICLE 1"), (80, 690, "Pay"),
             (80, 670, "1.1"), (80, 650, "III"), (80, 630, "43")]
            + [(x, y, value) for y, row in [
                (610, ("Duty", "Units", "Rate")), (590, ("Road", "150", "7.25")),
                (570, ("Yard", "200", "8.32")), (550, ("Night", "230", "9.15")),
            ] for x, value in zip((80, 260, 400), row)],
            [(303, 40, "2")],
            [(303, 40, "3"), (80, 710, "1.2 Continuing eligibility.")],
            [],
        ]
        for locations in content:
            page = writer.add_blank_page(612, 792)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            })
            stream = DecodedStreamObject()
            stream.set_data("\n".join(f"BT /F1 11 Tf 1 0 0 1 {x} {y} Tm ({value}) Tj ET"
                                      for x, y, value in locations).encode("ascii"))
            page[NameObject("/Contents")] = stream
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "fictional.pdf"
            with path.open("wb") as stream:
                writer.write(stream)
            source = Source(extract_pypdf_pages(path, "auto"))
        self.assertEqual(source.folio_only_pages, [2])
        self.assertEqual(source.empty_pages, [4])
        self.assertIn("<!-- Page 2 -->", source.markdown)
        self.assertIn("<!-- Page 4 -->", source.markdown)
        paragraphs = [r for r in chunks(source) if r.chunk_type == "paragraph"]
        self.assertEqual([(r.page_start, r.page_end) for r in paragraphs], [(1, 1), (3, 3)])
        self.assertRegex(paragraphs[0].text, r"Road {3,}150 {3,}7\.25")
        self.assertIn("III", paragraphs[0].text)
        self.assertIn("43", paragraphs[0].text)


if __name__ == "__main__":
    unittest.main()
