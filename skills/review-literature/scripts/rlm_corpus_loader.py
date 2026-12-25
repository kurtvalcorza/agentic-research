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


_LABEL = re.compile(
    r"(?P<mark>#{1,6}[ \t]+)?(?P<open>[*_]{0,2})(?P<number>(?-i:[0-9]{1,2}|[IVX]{1,4})[.)][ \t]*)?(?P<open2>[*_]{0,2})"
    r"(?P<kind>(?:paper|article|extended|structured|english|author'?s?'?)[ \t]+)?"
    r"(?P<word>abstract|a b s t r a c t)(?![^\W_])(?P<close>[*_]{0,2})(?P<rest>.*)",
    re.IGNORECASE,
)
_HEADING = re.compile(r"(#{1,6})[ \t]+\S")
_PAGE = re.compile(
    r"(?:pp?\.?[ \t]*)?(?:[a-z]?[0-9]+(?:[ \t]*[-\u2013][ \t]*[a-z]?[0-9]+)?|[ivxlc]+(?:[ \t]*[-\u2013][ \t]*[ivxlc]+)?)\.?",
    re.IGNORECASE,
)
_NOT_THE_ABSTRACT = ("graphical", "visual", "video")
_MIN_UNMARKED = 100  # shorter text after "Abstract Xyz" is more likely a title


def _paragraph(lines: list[str], level: int = 0) -> str:
    """Return the first paragraph. Under a heading of this level, keep deeper subheadings too."""
    kept: list[str] = []
    whole_section = False
    for line in lines:
        heading = _HEADING.match(line.strip())
        if heading:
            if kept and not whole_section:
                break
            if not level or len(heading.group(1)) <= level:
                break
            whole_section = True
        elif not line.strip() and kept and not whole_section:
            break
        if line.strip() or kept:
            kept.append(line)
        if len(kept) >= 400:
            break
    return "\n".join(kept).strip()[:3000].strip()


def _extract_abstract(text: str) -> str:
    """Return the text under an "Abstract" label, or "" if there is no clear one.

    A blank result is reported to the user, so a doubtful label is not used. A clear label
    ("Abstract" alone on its line, or followed by a colon, dash or full stop) wins over
    "Abstract Although ...", which must be long and read like a sentence.
    """
    lines = text.replace("\r\n", "\n").replace("\u00a0", " ").split("\n")
    unmarked = ""
    previous = ""
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        before, previous = previous, line
        match = _LABEL.match(line)
        if not match:
            continue
        rest = match.group("rest").strip()
        level = len((match.group("mark") or "").strip())
        kind = match.group("kind")
        if kind and rest and not rest.startswith(":"):
            continue  # "Structured abstract" is a label only alone or with a colon
        if match.group("word").startswith("abs") and not (level or match.group("number") or (kind and rest)):
            continue  # lowercase "abstract" is a word in a sentence
        before = before if _HEADING.match(before) else before.strip("*_: \t")
        if len(before.split()) <= 2 and before.lower().endswith(_NOT_THE_ABSTRACT) and not _HEADING.match(before):
            continue  # "Graphical" on one line, "Abstract" on the next
        if re.match(r"\.[ \t]*\.", rest) or _PAGE.fullmatch(rest.strip(" \t:*_\u2013\u2014-").lstrip(". \t*_")):
            continue  # table of contents: dots or only a page number
        # A dot or hyphen needs a space after it: "Abstract-State Machines" is not a label
        opened = "" if match.group("close") else match.group("open") or match.group("open2")
        bold_ends = bool(opened) and rest[1:].startswith(opened)
        if not rest or re.match(r"[:\u2013\u2014]|[.-](?:[ \t]|$)", rest) or (bold_ends and rest[0] in ".-"):
            rest = rest[1 + len(opened) if bold_ends else 1:].lstrip()
            below = lines[i + 1:i + 1000]
            if below and re.fullmatch(r"={3,}|-{3,}", below[0].strip()):
                below = below[1:]  # heading underline
            found = _paragraph([rest] + below, level)
            if found:
                return found
        elif not unmarked and not level and re.match(r"[A-Z]\S*[ \t]+[a-z]\S*[ \t]+[a-z]", rest):
            found = _paragraph([rest] + lines[i + 1:i + 1000])
            if len(found) >= _MIN_UNMARKED and re.search(r"[.!?](?:\s|$)", found):
                unmarked = found
    return unmarked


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
