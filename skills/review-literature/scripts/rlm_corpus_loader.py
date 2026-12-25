#!/usr/bin/env python
"""RLM corpus loader template.

Builds a JSONL corpus from PDF/MD files for REPL-based screening/extraction.
The output is meant to be loaded into a Python REPL as `corpus`.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def _read_pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except Exception as exc:
            raise RuntimeError("Install pypdf or PyPDF2 to read PDFs") from exc

    reader = PdfReader(str(path))
    parts = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            parts.append("")
    return "\n".join(parts)


def _read_md_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def _extract_title(text: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    if match:
        return match.group(1).strip()
    return fallback


# "Abstract" at the start of a line, allowing a heading mark, a number and bold or italics
_LABEL = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?[*_]{0,2}(?:[0-9IVX]{1,4}[.)][ \t]*)?[*_]{0,2}"
    r"(?:abstract|a b s t r a c t)\b(?P<rest>[^\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
# "Abstract" at the end of a line that PDF extraction joined to other text
_JOINED_LABEL = re.compile(r"(?<!Graphical )(?<!GRAPHICAL )\b(?:Abstract|ABSTRACT)[ \t]{0,4}:?[ \t]{0,4}$", re.MULTILINE)
_MIN_UNMARKED = 100  # shorter text after "Abstract Xyz" is more likely a title


def _paragraph(text: str) -> str:
    """Return the first paragraph of text, or "" if it is a heading."""
    paragraph = re.split(r"\n[ \t]*\n", text.lstrip()[:20000], maxsplit=1)[0].strip()
    return "" if paragraph.startswith("#") else paragraph[:3000]


def _extract_abstract(text: str) -> str:
    """Return the first paragraph after an "Abstract" label, or "" if none is found.

    Clear labels win: "Abstract" alone on its line, or followed by a colon, dash or full stop.
    Then "Abstract Although ...", if the text is long enough not to be a title. Last, a line
    that ends in "Abstract". Table-of-contents lines are skipped.
    """
    text = text.replace("\r\n", "\n")
    unmarked = ""
    for match in _LABEL.finditer(text):
        rest = match.group("rest")
        if len(rest.strip()) > 1 and not rest.strip(" \t.0123456789"):
            continue  # table of contents: only dots and a page number
        body = rest.lstrip(" \t*_:.\u2013\u2014-") + text[match.end():match.end() + 20000]
        if re.match(r"[ \t]*[*_]{0,2}[ \t]*(?:[:.\u2013\u2014-]|$)", rest):
            paragraph = _paragraph(body)
            if paragraph:
                return paragraph
        elif not unmarked and re.match(r"[ \t]+[A-Z]", rest):
            paragraph = _paragraph(body)
            if len(paragraph) >= _MIN_UNMARKED:
                unmarked = paragraph
    if unmarked:
        return unmarked
    joined = _JOINED_LABEL.search(text)
    return _paragraph(text[joined.end():joined.end() + 20000]) if joined else ""


def build_corpus(paths: list[Path]) -> list[dict[str, str]]:
    corpus = []
    for idx, path in enumerate(paths, start=1):
        if path.suffix.lower() == ".pdf":
            text = _read_pdf_text(path)
        else:
            text = _read_md_text(path)
        title = _extract_title(text, path.stem)
        abstract = _extract_abstract(text)
        corpus.append(
            {
                "id": f"P{idx:03d}",
                "path": str(path),
                "title": title,
                "abstract": abstract,
                "text": text,
            }
        )
    return corpus


def main() -> int:
    parser = argparse.ArgumentParser(description="Build JSONL corpus for RLM workflows")
    parser.add_argument("corpus_dir", type=Path, help="Directory with PDF/MD files")
    parser.add_argument("--out", type=Path, default=Path("corpus.jsonl"))
    args = parser.parse_args()

    files = sorted(
        [p for p in args.corpus_dir.rglob("*") if p.suffix.lower() in {".pdf", ".md"}]
    )
    corpus = build_corpus(files)

    with args.out.open("w", encoding="utf-8") as f:
        for item in corpus:
            f.write(json.dumps(item, ensure_ascii=False))
            f.write("\n")

    print("Wrote", args.out)
    no_text = [c["path"] for c in corpus if not c["text"].strip()]
    no_abstract = [c["path"] for c in corpus if c["text"].strip() and not c["abstract"]]
    print(f"Papers: {len(corpus)}. No readable text: {len(no_text)}. No abstract found: {len(no_abstract)}.")
    for path in no_text:
        print("  no text (scanned? run OCR):", path)
    for path in no_abstract:
        print("  no abstract (read the paper itself):", path)
    print("REPL load snippet:")
    print("import json")
    print("corpus = [json.loads(line) for line in open(r'%s', 'r', encoding='utf-8')]" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
