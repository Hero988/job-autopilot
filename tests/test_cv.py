"""Offline CV contract tests. All evidence belongs to a fictional applicant."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import docx
import pymupdf

from scripts import cv


ORIGINAL = """Eli García
Leeds | +44 0000 000000 | eli@example.test
Adviser, Example Co | 2021–2025
Answered 40 customer enquiries a day by phone and email.
Handled returns & refunds.
Developed Node.js tools and React.js components.
B.Sc. Computer Science
"""
SCRIPT = Path(cv.__file__).resolve()


class CVTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.original = Path("original.txt")
        self.original.write_text(ORIGINAL, encoding="utf-8")
        self.source = cv.extract(self.original)
        self.item = {"text": "Handled 40 customer enquiries daily by phone and email.",
                     "sources": ["L4"]}
        self.plan = {
            "source_sha256": self.source["sha256"],
            "name": "L1", "contact": ["L2"], "role": "Support Adviser",
            "sections": [
                {"heading": "Profile", "items": [
                    {"text": "Customer adviser experienced in returns & refunds.",
                     "sources": ["L3", "L4", "L5"], "style": "paragraph"}]},
                {"heading": "Experience", "items": [
                    {"text": self.source["lines"]["L3"], "sources": ["L3"], "style": "heading"},
                    self.item]}]}
        self.args = argparse.Namespace(command="build", job="A1", original=self.original,
                                       plan=Path("plan.json"), replace=False)

    def build(self):
        self.args.plan.write_text(json.dumps(self.plan), encoding="utf-8")
        return cv.run(self.args)

    def test_extract_preserves_two_columns_and_source_lines(self):
        main = ["Alex Lee", "Customer service", "Handled email enquiries", "Updated records"]
        sidebar = ["London", "alex@example.test", "Excel", "Time management"]
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            for i in reversed(range(len(main))):
                page.insert_text((400, 40 + i * 18), sidebar[i])
                page.insert_text((48, 40 + i * 18), main[i])
            pdf.save("two-column.pdf")
        self.assertEqual(list(cv.extract("two-column.pdf")["lines"].values()), main + sidebar)

    def test_extract_docx_including_header_and_table(self):
        source = docx.Document()
        source.sections[0].header.paragraphs[0].text = "Eli García"
        source.add_paragraph("Summary")
        source.add_table(1, 1).cell(0, 0).text = "Worked in Leeds"
        source.save("source.docx")
        self.assertEqual(list(cv.extract("source.docx")["lines"].values()),
                         ["Eli García", "Summary", "Worked in Leeds"])

    def test_cli_pipeline_and_original(self):
        def command(*args, stdin=None):
            result = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(command("extract", self.original), self.source)
        built = command("build", "A1", self.original, "-", stdin=json.dumps(self.plan))
        self.assertEqual(command("verify", "A1", self.original), built)
        self.assertEqual(built["pages"], 1)
        self.assertEqual(json.loads(Path(built["manifest"]).read_text())["plan"], self.plan)
        for key in ("pdf", "docx"):
            self.assertFalse(Path(built[key]).stat().st_mode & 0o077)
            text = " ".join(cv.extract(built[key])["lines"].values())
            for expected in ("Eli García", "eli@example.test", "Target role: Support Adviser",
                             "returns & refunds", self.item["text"]):
                self.assertIn(expected, text)
            self.assertNotIn("sources", text)
        self.assertEqual(self.original.read_text(), ORIGINAL)

    def test_technical_and_academic_titles(self):
        self.plan["role"] = "Node.js and React.js Developer (B.Sc.)"
        self.item.update(text="B.Sc. Computer Science. Developed Node.js tools and React.js components.",
                         sources=["L6", "L7"])
        self.assertEqual(self.build()["pages"], 1)

    def test_multi_page_no_clipped_text(self):
        self.plan["sections"][1]["items"].extend([self.item] * 84)
        result = self.build()
        self.assertGreater(result["pages"], 1)
        with pymupdf.open(result["pdf"]) as document:
            for page in document:
                for block in page.get_text("blocks"):
                    self.assertTrue(page.rect.contains(pymupdf.Rect(block[:4])))
            self.assertEqual("".join(page.get_text() for page in document).count("40 customer"), 85)

    def test_repeatable(self):
        first = self.build()
        self.assertEqual(first, self.build())
        self.args.job = "A2"
        self.assertEqual(self.build()["sha256"], first["sha256"])

    def test_tampering(self):
        result = self.build()
        with open(result["pdf"], "ab") as file:
            file.write(b"altered")
        self.args.command = "verify"
        with self.assertRaisesRegex(ValueError, "changed"):
            cv.run(self.args)

    def test_no_uncited_or_changed_numbers(self):
        for value in ("400", "40%", "£40", "40+", "40.5", "40K", "40 million", "five"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "number"):
                self.item["text"] = f"Answered {value} customer enquiries"
                self.build()
        self.item.update(text="Answered 40 customer enquiries.", sources=["L3"])
        with self.assertRaisesRegex(ValueError, "number"):
            self.build()
        self.assertFalse(Path("cv/A1").exists())

    def test_invalid_claims(self):
        for text, refs in (("Handled returns.", []), ("Handled returns.", ["L900"]),
                           ("Pilot licence", ["L4"]), ("email new@example.test", ["L4"]),
                           ("phone +44 0000 111111", ["L4"])):
            self.item.update(text=text, sources=refs)
            with self.subTest(text=text), self.assertRaises((ValueError, KeyError)):
                self.build()
        self.item.update(text="Senior Adviser", sources=["L3"], style="heading")
        with self.assertRaisesRegex(ValueError, "headings"):
            self.build()

    def test_contact_and_name_must_reference_original(self):
        self.plan["contact"] = ["L4"]
        with self.assertRaisesRegex(ValueError, "contact"):
            self.build()
        self.plan["contact"] = ["L2"]
        self.plan["name"] = "Someone Else"
        with self.assertRaises(KeyError):
            self.build()

    def test_tracker_and_replace_guards(self):
        def track(role="Support Adviser", status="WORKING"):
            Path("applications.csv").write_text(f"id,role,status,applied\nA1,{role},{status},\n")
        track("Other role")
        with self.assertRaisesRegex(ValueError, "tracker"):
            self.build()
        track()
        initial = self.build()
        self.item["text"] = "Answered customer enquiries by phone and email."
        with self.assertRaisesRegex(ValueError, "replace"):
            self.build()
        self.args.replace = True
        for status in ("SUBMITTING", "SUBMITTED", "INTERVIEW", "REJECTED", "OFFER", "BOUNCED"):
            track(status=status)
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "replace"):
                self.build()
        track()
        self.assertNotEqual(initial["sha256"], self.build()["sha256"])

    def test_empty_stale_and_traversal(self):
        self.args.job = "../cv"
        with self.assertRaisesRegex(ValueError, "ID"):
            self.build()
        self.args.job = "A1"
        self.original.write_text(ORIGINAL + "new line")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.build()
        self.original.write_text("")
        with self.assertRaisesRegex(ValueError, "no text"):
            self.build()
