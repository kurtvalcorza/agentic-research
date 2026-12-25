"""The review-literature corpus loader finds labelled abstracts and lists the papers it cannot read."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _load import load

loader = load("skills/review-literature/scripts/rlm_corpus_loader.py")


class AbstractTests(unittest.TestCase):
    def check(self, text, expected):
        self.assertEqual(loader._extract_abstract(text), expected)

    def test_common_layouts(self):
        for text in (
            "# T\n\n## Abstract\n\nWe show it.\n\n## Intro\nx",
            "# T\n\nAbstract\nWe show it.\n\nx",
            "# T\n\nAbstract: We show it.\n\nx",
            "# T\n\nAbstract\u2014We show it.\n\nx",
            "# T\n\n**Abstract.** We show it.\n\nx",
            "# T\n\nABSTRACT\n\nWe show it.",
            "A B S T R A C T\nWe show it.\n\nx",
            "# T\n\n## **Abstract**\n\nWe show it.\n\nx",
            "**Abstract**: We show it.\n\nx",
            "1. Abstract\nWe show it.\n\nx",
            "T\r\nAbstract\r\nWe show it.\r\n\r\nx",
            "Paper abstract:\nWe show it.\n\nx",
            "Abstract\u00a0\nWe show it.\n\nx",
            "**Abstract:** We show it.\n\nx",
            "## abstract\nWe show it.\n\nx",
            "__Abstract__\nWe show it.\n\nx",
            "**Abstract.**We show it.\n\nx",
            "**Abstract:**We show it.\n\nx",
            "Structured abstract: We show it.\n\nx",
            "## Extended Abstract\nWe show it.\n\nx",
            "**Paper abstract:**\nWe show it.\n\nx",
            "Abstract\n========\n\nWe show it.\n\nx",
            "Abstract\n--------\nWe show it.\n\nx",
        ):
            with self.subTest(text=text):
                self.check(text, "We show it.")

    def test_keeps_wrapped_lines(self):
        self.check("Abstract: one\ntwo\n\nthree", "one\ntwo")

    def test_text_on_the_label_line_without_punctuation(self):
        long = "Although models are common, " + "we show it " * 10 + "here."
        self.check(f"Abstract {long}\n\nx", long.strip())
        self.check(f"**Abstract** {long}\n\nx", long.strip())
        for title in ("Abstract Art in the 20th Century", "Abstract Syntax Trees " + "in compilers " * 12,
                      "# Abstract Algebra and representation theory " + "of groups " * 12):
            with self.subTest(title=title):
                self.check(f"{title}\n\nBody", "")

    def test_structured_abstract(self):
        self.check("## Abstract\n\n### Background\n\nA.\n\n### Results\n\nB.\n\n## Intro\nx",
                   "### Background\n\nA.\n\n### Results\n\nB.")
        self.check("Abstract: #1 cause of failure is timeout.\n\nx", "#1 cause of failure is timeout.")

    def test_clear_label_wins(self):
        long = "Although models are common, " + "we show it " * 10 + "here."
        self.check(f"Abstract {long}\n\nAbstract\nWe show it.", "We show it.")
        self.check("Abstract Art in the 20th Century\n\nBody\n\nAbstract\nWe show it.", "We show it.")
        self.check("Contents\nAbstract .......... 3\nAbstract . . . . 3\nAbstract 3\nAbstract .... iv\n\nAbstract\nWe show it.", "We show it.")
        self.check("Graphical Abstract\nFigure\n\nAbstract\nWe show it.", "We show it.")
        self.check("# Abstract-State Machines for Design\n\nBody\n\n## Abstract\n\nWe show it.", "We show it.")
        self.check("# Generative Models for Video\n\nAbstract\n\nWe show it.", "We show it.")

    def test_contents_line_is_skipped(self):
        for lead in (" .......... ", " . . . . ", ". ", " . ", ": ", " - ", " \u2013 ", " "):
            for page in ("3", "3.", "1-3", "1\u20133", "p. 3", "pp. 1-3", "S1", "iv", "iv-vi", "iv - vi", "**3**"):
                with self.subTest(lead=lead, page=page):
                    self.check(f"Abstract{lead}{page}\n1. Introduction. 4\n\nAbstract\nWe show it.", "We show it.")

    def test_keeps_the_first_characters(self):
        self.check("Abstract: -10 degrees is the threshold.\n\nx", "-10 degrees is the threshold.")
        self.check("Abstract: *In vitro* assays show it.\n\nx", "*In vitro* assays show it.")
        self.check("Abstract\u2014*In vitro* assays show it.\n\nx", "*In vitro* assays show it.")
        self.check("Abstract: 3 of 4 models fail.\n\nx", "3 of 4 models fail.")

    def test_not_an_abstract(self):
        self.check("Abstract art is popular.\n\nx", "")
        self.check("We give an abstract\nmodel.\n\nx", "")
        self.check("## Abstract\n\n## Introduction\n\nx", "")
        self.check("Graphical Abstract\nFigure\n\nx", "")
        self.check("Graphical\nAbstract\nFigure\n\nx", "")
        self.check("**Graphical**\n**Abstract**\nFigure\n\nx", "")
        self.check("Abstract Reasoning in the Wild:\nA Comprehensive Benchmark for Evaluating\n"
                   "Visual Pattern Completion in Frontier Models\n\nSummary", "")
        self.check("Structured abstract formats help readers.\n\nx", "")
        self.check("Video abstract:\nFigure\n\nx", "")
        self.check("2. Concrete vs. Abstract\nWe compare both.\n\nx", "")
        self.check("It moves from concrete to\nabstract. We test it.\n\nx", "")
        self.check("We give an\nabstract\nmodel.\n\nx", "")
        self.check("Abstract-based reasoning fails.\n\nx", "")
        self.check("This is abstract:\nlet G be a graph.\n\nx", "")
        self.check("The formulation is deliberately abstract:\nlet G be a graph.\n\nx", "")
        self.check("The distinction is not merely\nabstract: it affects speed.\n\nx", "")
        self.check("We consider (i) concrete and\nii. abstract\nmodels.\n\nx", "")
        self.check("Abstract Algebra and Representation Theory of Finite Groups\n"
                   "Alice Smith, Department of Mathematics, Example University\n\nx", "")
        self.check("Abstract .......... 3\n", "")
        self.check("Abstract", "")
        self.check("No label here.", "")


class MainTests(unittest.TestCase):
    def test_lists_papers_without_abstract_or_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "good.md").write_text("Abstract: ok.\n", encoding="utf-8")
            (root / "none.md").write_text("Just text.\n", encoding="utf-8")
            (root / "empty.md").write_text("", encoding="utf-8")
            (root / "scan.md").write_text("\n\n", encoding="utf-8")
            out = root / "o.jsonl"
            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["x", str(root), "--out", str(out)]), redirect_stdout(buf):
                self.assertEqual(loader.main(), 0)
            text = buf.getvalue()
            self.assertIn("Papers: 4. No readable text: 2. No abstract found: 1.", text)
            warnings = [line.strip() for line in text.splitlines() if line.startswith("  no ")]
            self.assertEqual(warnings, [f"no text (scanned? run OCR): {root / 'empty.md'}",
                                        f"no text (scanned? run OCR): {root / 'scan.md'}",
                                        f"no abstract (read the paper itself): {root / 'none.md'}"])
            corpus = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual({Path(c["path"]).name: c["abstract"] for c in corpus},
                             {"good.md": "ok.", "none.md": "", "empty.md": "", "scan.md": ""})


if __name__ == "__main__":
    unittest.main()
