#!/usr/bin/env python3
"""
search_openalex.py — keyless literature search + snowballing backend for the
acquire-corpus skill. Standard library only (urllib), no API key.

OpenAlex (https://openalex.org, ~250M works, free) is the baseline corpus-
building backend. This script does three jobs:

  search    Query OpenAlex with filters; page through; emit records.
  snowball  From seed DOIs, pull backward (referenced_works) and/or forward
            (cited_by) neighbours — citation chaining.
  reconstruct-abstract  (internal) rebuild an abstract from the inverted index.

Each emitted record: openalex_id, doi, title, authors, year, venue, type,
abstract, cited_by_count, referenced_works_count. Output is JSONL (one record
per line) or a markdown table. The acquire-corpus skill turns the JSONL into
corpus files + a PRISMA-S search log.

USAGE
  # Search (records to stdout as JSONL):
  python search_openalex.py search --query "AI tutoring systems K-12" \
      --from 2018-01-01 --to 2026-06-13 --type article --lang en --max 200

  # Snowball from seed DOIs (both directions):
  python search_openalex.py snowball --seeds 10.1038/s41586-020-2649-2 \
      --direction both --max 100

  # Markdown table instead of JSONL:
  python search_openalex.py search --query "..." --md

NOTES
  - No contact address is sent. --mailto adds one, only if its owner agreed.
  - Without a key OpenAlex allows a limited number of requests a day; a search
    page costs far more of it than a single-record lookup. It serves the first
    10,000 results of a query; split a larger search, for example by year.
  - stderr gives the total hits and the number fetched. TRUNCATED means --max cut
    the results; INCOMPLETE (exit 1) means a request failed or OpenAlex stopped
    early. Neither is a full search: raise --max or run again before logging
    the count. A work repeated across result pages is fetched once.
  - The search string is a natural-language query; OpenAlex ranks by relevance.
    For a documented Boolean strategy, run several searches and record each in
    the PRISMA-S log (the acquire-corpus skill handles that).
  - Date-stamp every run: the search log must record the date each query ran.
"""
from __future__ import annotations
import argparse, json, sys, time, urllib.error, urllib.parse, urllib.request

BASE = "https://api.openalex.org/works"


def user_agent(mailto: str) -> str:
    return "acquire-corpus/1.1" + (f" (mailto:{mailto})" if mailto else "")


def _get(url: str, mailto: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(mailto)})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return None, str(e)


def reconstruct_abstract(inv) -> str:
    if not inv:
        return ""
    positions = []
    for word, idxs in inv.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(w for _, w in positions)


def to_record(w: dict) -> dict:
    return {
        "openalex_id": w.get("id"),
        "doi": (w.get("doi") or "").replace("https://doi.org/", "") or None,
        "title": w.get("title"),
        "authors": [a.get("author", {}).get("display_name", "") for a in (w.get("authorships") or [])][:8],
        "year": w.get("publication_year"),
        "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name"),
        "type": w.get("type"),
        "is_retracted": bool(w.get("is_retracted")),
        "abstract": reconstruct_abstract(w.get("abstract_inverted_index")),
        "cited_by_count": w.get("cited_by_count"),
        "referenced_works": w.get("referenced_works") or [],
    }


def _collect(url: str, params: dict, limit: int, mailto: str):
    """Page through up to `limit` different works. Returns (works, total hits, error)."""
    params = {**params, "per_page": "200", "page": 0}         # cursor paging needs an API key
    if mailto:
        params["mailto"] = mailto
    works, total, served, err = {}, None, 0, None
    while len(works) < limit:
        params["page"] += 1
        data, err = _get(f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}", mailto)
        if data is None:
            break
        meta = data.get("meta") or {}
        total = meta.get("count", total)
        results = data.get("results") or []
        served, had = served + len(results), len(works)
        for w in results:
            works.setdefault(w.get("id") or w.get("doi"), w)
        if len(works) == had or (served >= total if total is not None else len(results) < 200):
            break
        time.sleep(0.25)
    if not err and len(works) < min(limit, total or 0):
        err = f"OpenAlex listed {total} works but served {len(works)}"
    return list(works.values())[:limit], total, err


def _note(label: str, got: int, total, err, limit: int) -> bool:
    """Report one query on stderr; True if it completed."""
    flag = f" INCOMPLETE: {err}" if err else (" TRUNCATED by --max" if total and total > got >= limit else "")
    sys.stderr.write(f"{label} -> fetched {got} of {'unknown' if total is None else total}{flag}\n")
    return not err


def search(args) -> list[dict]:
    """Sets args.incomplete if the results are not all there."""
    filters = []
    if args.from_date:
        filters.append(f"from_publication_date:{args.from_date}")
    if args.to_date:
        filters.append(f"to_publication_date:{args.to_date}")
    if args.type:
        filters.append(f"type:{args.type}")
    if args.lang:
        filters.append(f"language:{args.lang}")
    params = {"search": args.query}
    if filters:
        params["filter"] = ",".join(filters)
    works, total, err = _collect(BASE, params, args.max, args.mailto)
    args.incomplete = not _note(f"[search] '{args.query}' (date={args.run_date})", len(works), total, err, args.max)
    return [to_record(w) for w in works]


def snowball(args) -> list[dict]:
    """--max applies to each direction of each seed. Sets args.incomplete if a request failed."""
    out, seen, ok = [], set(), True
    q = f"?mailto={urllib.parse.quote(args.mailto)}" if args.mailto else ""

    def add(work, tag):
        if work.get("id") not in seen:
            seen.add(work.get("id"))
            out.append({**to_record(work), "snowball": tag})

    for seed in args.seeds:
        seed = seed.strip().replace("https://doi.org/", "")
        data, err = _get(f"{BASE}/doi:{urllib.parse.quote(seed)}{q}", args.mailto)
        if not data:
            ok = _note(f"[snowball] seed {seed}", 0, None, err, args.max) and ok
            continue
        if args.direction in ("backward", "both"):
            refs = data.get("referenced_works") or []
            failed = 0
            for ref in refs[: args.max]:
                work, _ = _get(f"{BASE}/{ref.rsplit('/', 1)[-1]}{q}", args.mailto)
                if work:
                    add(work, f"backward<-{seed}")
                else:
                    failed += 1
                time.sleep(0.2)
            got = min(len(refs), args.max) - failed
            ok = _note(f"[snowball] backward {seed}", got, len(refs), f"{failed} references failed" if failed else None, args.max) and ok
        if args.direction in ("forward", "both") and data.get("cited_by_api_url"):
            works, total, err = _collect(data["cited_by_api_url"], {}, args.max, args.mailto)
            for w in works:
                add(w, f"forward->{seed}")
            ok = _note(f"[snowball] forward {seed}", len(works), total, err, args.max) and ok
    sys.stderr.write(f"[snowball] {len(args.seeds)} seed(s), dir={args.direction} -> {len(out)} records\n")
    args.incomplete = not ok
    return out


def emit(records: list[dict], as_md: bool):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if as_md:
        print("| Year | Title | Authors | DOI | Cited by |")
        print("|:---|:---|:---|:---|:---|")
        for r in records:
            au = ", ".join(r["authors"][:2]) + ("…" if len(r["authors"]) > 2 else "")
            print(f"| {r['year'] or ''} | {(r['title'] or '')[:70]} | {au} | {r['doi'] or '—'} | {r['cited_by_count'] or 0} |")
    else:
        for r in records:
            print(json.dumps(r, ensure_ascii=False))


def positive(v: str) -> int:
    if int(v) < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return int(v)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Keyless OpenAlex search + snowball for acquire-corpus.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search")
    s.add_argument("--query", required=True)
    s.add_argument("--from", dest="from_date", default="")
    s.add_argument("--to", dest="to_date", default="")
    s.add_argument("--type", default="", help="OpenAlex work type, e.g. article")
    s.add_argument("--lang", default="", help="ISO language, e.g. en")
    s.add_argument("--max", type=positive, default=200)
    s.add_argument("--mailto", default="")
    s.add_argument("--run-date", dest="run_date", default="", help="date this search was run (for the PRISMA-S log)")
    s.add_argument("--md", action="store_true")

    n = sub.add_parser("snowball")
    n.add_argument("--seeds", nargs="+", required=True, help="seed DOIs")
    n.add_argument("--direction", choices=["backward", "forward", "both"], default="both")
    n.add_argument("--max", type=positive, default=100, help="limit for each direction of each seed")
    n.add_argument("--mailto", default="")
    n.add_argument("--md", action="store_true")

    args = ap.parse_args(argv)
    recs = search(args) if args.cmd == "search" else snowball(args)
    emit(recs, args.md)
    return 1 if args.incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
