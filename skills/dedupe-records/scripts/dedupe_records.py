#!/usr/bin/env python3
"""
dedupe_records.py — record-level deduplication for the dedupe-records skill.
Standard library only (difflib) — no dependencies.

Cross-database searching and snowballing produce heavy duplication (the same
paper from OpenAlex + CrossRef + a snowball edge, or a preprint + its published
version). Naive "same DOI" matching misses near-duplicates. This script applies
a stepwise method (after Bramer et al.):

  1. Exact DOI match (normalized).
  2. Fuzzy title match: normalized-title similarity >= threshold AND year within
     +/-1 AND a shared first-author surname AND the same numbers in both titles
     (guards against same-title-different-paper collisions, "Part I" / "Part II"
     and yearly editions).
  3. Preprint <-> published reconciliation: when a duplicate group contains both
     a preprint (arXiv/biorxiv/ssrn/preprint DOI or type) and a published record,
     keep the published one as canonical.

Input:  JSONL records (one per line) as emitted by search_openalex.py — must have
        at least: doi, title, year, authors (list). Extra fields are preserved.
Output: deduped JSONL on stdout (canonical record per group, with a
        `duplicate_of` list of the dropped ids) + a summary report on stderr,
        OR a markdown report with --report.

Counts are split by PRISMA 2020 arm. Records carrying a `snowball` field came from
citation searching ("other methods"); all others came from databases. A snowball
record already found by a database counts as a database record, so only new
snowball records enter the other-methods arm. Each output record says which arm it
belongs to in `prisma_arm`.

USAGE
  cat corpus.jsonl | python dedupe_records.py > deduped.jsonl
  python dedupe_records.py corpus.jsonl --threshold 0.92 --report
"""
from __future__ import annotations
import argparse, json, re, sys, unicodedata
from difflib import SequenceMatcher

PREPRINT_HINTS = ("arxiv", "biorxiv", "medrxiv", "ssrn", "preprint", "10.48550")
BIORXIV_DOI = re.compile(r"^10\.1101/\d")       # journals such as Genome Research use 10.1101/<letters>
ROMAN = {r: n for n, r in enumerate("i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), 1)}


def norm_doi(doi) -> str:
    if not doi:
        return ""
    return str(doi).lower().replace("https://doi.org/", "").replace("doi:", "").strip()


def norm_title(t) -> str:
    if not t:
        return ""
    t = unicodedata.normalize("NFKD", re.sub(r"<[^>]+>", " ", str(t)))   # strip any markup
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"[^\w ]+", " ", t)          # punctuation -> space
    return re.sub(r"\s+", " ", t).strip()


def surnames(authors) -> set[str]:
    """Possible first-author surnames: "Maria Santos", "Santos, Maria" and "Santos M" all give santos."""
    a = (authors[0] if isinstance(authors, list) else str(authors)) if authors else ""
    if "," in a:
        return {norm_title(a.split(",")[0])} - {""}
    parts = a.split()
    if not parts:
        return set()
    initials_last = len(parts) > 1 and re.fullmatch(r"(?:[A-Z]\.?-?){1,3}", parts[-1])
    return {norm_title(" ".join(parts[:-1]) if initials_last else parts[-1])} - {""}


def numbers(title: str) -> list[int]:
    """Every number in a normalized title: "covid19" gives 19, "h5n1" gives 1 and 5, "part ii" gives 2."""
    return sorted([int(d) for d in re.findall(r"\d+", title)] + [ROMAN[w] for w in title.split() if w in ROMAN])


def _year(v):
    """Parse a year to int (first 4 chars), or None if unparseable — never raises."""
    try:
        return int(str(v)[:4])
    except (TypeError, ValueError):
        return None


def is_preprint(rec) -> bool:
    doi = norm_doi(rec.get("doi"))
    typ = (rec.get("type") or "").lower()
    venue = (rec.get("venue") or "").lower()
    return bool(BIORXIV_DOI.match(doi)) or any(h in doi for h in PREPRINT_HINTS) or "preprint" in typ or any(h in venue for h in PREPRINT_HINTS)


def rec_id(rec) -> str:
    return norm_doi(rec.get("doi")) or rec.get("openalex_id") or norm_title(rec.get("title"))


def dedupe(records: list[dict], threshold: float) -> tuple[list[dict], dict]:
    groups: list[list[dict]] = []
    doi_index: dict[str, int] = {}      # normalized doi -> group index

    for rec in records:
        d = norm_doi(rec.get("doi"))
        placed = False
        # 1. exact DOI
        if d and d in doi_index:
            groups[doi_index[d]].append(rec)
            placed = True
        if not placed:
            nt, yr, sn = norm_title(rec.get("title")), rec.get("year"), surnames(rec.get("authors"))
            # 2. fuzzy title + year + author guard (scan existing groups' canonical record)
            for gi, g in enumerate(groups):
                c = g[0]
                cnt, cyr, csn = norm_title(c.get("title")), c.get("year"), surnames(c.get("authors"))
                if not nt or not cnt:
                    continue
                yi, cyi = _year(yr), _year(cyr)
                year_ok = (yi is None or cyi is None) or abs(yi - cyi) <= 1
                author_ok = not sn or not csn or bool(sn & csn)
                if year_ok and author_ok and numbers(nt) == numbers(cnt) and SequenceMatcher(None, nt, cnt).ratio() >= threshold:
                    g.append(rec)
                    placed = True
                    break
        if not placed:
            groups.append([rec])
        # index the doi to the (new or matched) group
        if d:
            gi = next(i for i, g in enumerate(groups) if rec in g)
            doi_index[d] = gi

    canon, dup_removed = [], 0
    arms = dict.fromkeys(("databases_identified", "databases_duplicates_removed", "databases_after_dedup",
                          "snowball_identified", "snowball_already_in_databases", "snowball_duplicates_removed", "snowball_new"), 0)
    for g in groups:
        snow = sum(1 for r in g if r.get("snowball"))
        db = len(g) - snow
        arms["databases_identified"] += db
        arms["snowball_identified"] += snow
        if db:
            arms["databases_after_dedup"] += 1
            arms["databases_duplicates_removed"] += db - 1
            arms["snowball_already_in_databases"] += snow
        else:
            arms["snowball_new"] += 1
            arms["snowball_duplicates_removed"] += snow - 1
        arm = "databases" if db else "other"
        if len(g) == 1:
            canon.append({**g[0], "prisma_arm": arm})
            continue
        # 3. preprint<->published reconciliation: prefer a published record
        published = [r for r in g if not is_preprint(r)]
        winner = (published or g)
        # among candidates, prefer the one with a DOI, then most-cited
        winner = sorted(winner, key=lambda r: (bool(norm_doi(r.get("doi"))), r.get("cited_by_count") or 0), reverse=True)[0]
        dup_ids = [rec_id(r) for r in g if r is not winner]   # against the ORIGINAL winner, before copy
        winner = dict(winner)
        winner["duplicate_of"] = dup_ids
        winner["prisma_arm"] = arm
        canon.append(winner)
        dup_removed += len(g) - 1

    report = {"identified": len(records), "duplicates_removed": dup_removed,
              "after_dedup": len(canon), "groups_merged": sum(1 for g in groups if len(g) > 1), **arms}
    return canon, report


def main() -> int:
    ap = argparse.ArgumentParser(description="Record-level dedup for a merged literature corpus.")
    ap.add_argument("infile", nargs="?", help="JSONL input (default: stdin)")
    ap.add_argument("--threshold", type=float, default=0.92, help="fuzzy title-similarity cutoff (0-1)")
    ap.add_argument("--report", action="store_true", help="emit a markdown report instead of JSONL")
    args = ap.parse_args()

    src = open(args.infile, encoding="utf-8") if args.infile else sys.stdin
    records = []
    for i, ln in enumerate(src, 1):
        if not ln.strip():
            continue
        try:
            records.append(json.loads(ln))
        except json.JSONDecodeError as e:
            sys.stderr.write(f"[dedupe] skipping malformed line {i}: {e}\n")
    canon, rep = dedupe(records, args.threshold)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    if args.report:
        print("# Deduplication report\n")
        print(f"- Records identified (pre-dedup): **{rep['identified']}**")
        print(f"- Duplicate records removed: **{rep['duplicates_removed']}** ({rep['groups_merged']} groups merged)")
        print(f"- Records after deduplication: **{rep['after_dedup']}**\n")
        print("## For the PRISMA 2020 flow (counts.json)\n")
        print("| Arm | Identified | Removed | Left |\n|:--|--:|--:|--:|")
        print(f"| Databases and registers | {rep['databases_identified']} | {rep['databases_duplicates_removed']} | {rep['databases_after_dedup']} |")
        gone = rep["snowball_already_in_databases"] + rep["snowball_duplicates_removed"]
        print(f"| Citation searching (snowball) | {rep['snowball_identified']} | {gone} | {rep['snowball_new']} |\n")
        print(f"- `duplicates_removed`: **{rep['databases_duplicates_removed']}** (databases arm only)")
        print(f"- `identified_other` → `citation searching`: **{rep['snowball_new']}** new records. Of the {gone} removed, "
              f"{rep['snowball_already_in_databases']} were already found by a database; note this in the search log.")
    else:
        for r in canon:
            print(json.dumps(r, ensure_ascii=False))
    sys.stderr.write(f"[dedupe] {rep['identified']} -> {rep['after_dedup']} ({rep['duplicates_removed']} removed)\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
