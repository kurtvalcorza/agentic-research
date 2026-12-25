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


def _extract_abstract(text: str) -> str:
    """Return the first paragraph after an "Abstract" label, or "" if none is found.

    The label must start a line. It may be a heading, bold, or followed by a colon or dash,
    with the text on the same line or below it.
    """
    match = re.search(
        r"^[ \t]*(?:#{1,6}[ \t]*)?[*_]{0,2}(?:abstract|a b s t r a c t)\b(?P<rest>[^\n]*)\n?(?P<below>.*)",
        text,
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    if not match:
        return ""
    rest = match.group("rest")
    # "Abstract art is ..." is a sentence, not a label; "Abstract Although ..." is a label
    if rest.strip() and not re.match(r"[ \t]*[*_]{0,2}[ \t]*[:.\u2013\u2014-]|[ \t]+[A-Z]", rest):
        return ""
    inline = re.sub(r"^[\s*_:.\u2013\u2014-]+", "", rest)
    below = match.group("below")
    body = f"{inline}\n{below}" if inline else below.lstrip()
    paragraph = re.split(r"\n\s*\n", body, maxsplit=1)[0].strip()
    if paragraph.startswith("#"):
        return ""
    return paragraph[:3000]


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
