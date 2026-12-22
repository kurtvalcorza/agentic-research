#!/usr/bin/env python3
"""
resolve_citation.py — external citation verification backend for the verify-sources skill.

Resolves DOIs (or title+author+year) against free bibliographic APIs and reports
existence + retraction status. Standard-library only (urllib) — no pip install,
no API key. OpenAlex is primary (clean `is_retracted` boolean); CrossRef is the
fallback, and is also asked for corrections, concerns and retractions of every
DOI (`updated-by`), because OpenAlex only carries a retraction flag.

This is the no-scite-MCP backend. When the scite MCP is available, prefer it
(it adds Smart-Citation fidelity signals); this script covers existence +
integrity for any user/agent.

USAGE
  # Resolve DOIs (args or stdin, one per line):
  python resolve_citation.py 10.1038/s41586-020-2649-2 "10.1016/S0140-6736(97)11096-0"
  echo "10.1038/s41586-020-2649-2" | python resolve_citation.py

  # Reverse-lookup by title (quote it):
  python resolve_citation.py --title "Array programming with NumPy" --author Harris --year 2020

  # JSON output (default is a markdown table):
  python resolve_citation.py --json 10.1038/s41586-020-2649-2

  # Check that a DOI is the work the draft cites (one DOI plus any of these):
  python resolve_citation.py 10.1038/s41586-020-2649-2 --title "Array programming with NumPy" --author Harris --year 2020

STATUS
  VERIFIED    resolves, and matches the title/author/year given (if any)
  FLAGGED     resolves, but has a correction or concern, or is itself a notice
  RETRACTED   a retraction is on record
  UNVERIFIED  no record, or the record is a different work
  ERROR       a request failed, so nothing was learned: run it again

  No contact address is sent. --mailto adds one, only if its owner agreed.

EXIT CODE
  0 if all resolved and none retracted; 1 if any UNVERIFIED, RETRACTED or ERROR
  (so it can act as a shell-level gate).
"""
from __future__ import annotations
import argparse, json, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from difflib import SequenceMatcher

TITLE_MATCH = 0.85
SUBTITLE = re.compile(r"[:?：？]|\.\s|\s[-–—]+\s|—")
UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")     # Japanese and Chinese: no spaces to count words by


def user_agent(mailto: str) -> str:
    return "verify-sources/1.1" + (f" (mailto:{mailto})" if mailto else "")


def _url(base: str, mailto: str, **params) -> str:
    if mailto:
        params["mailto"] = mailto
    return base + ("?" + urllib.parse.urlencode(params) if params else "")


def _get(url: str, mailto: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": user_agent(mailto)})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - report any failure as a resolution miss
        return None, str(e)


def _openalex_authors(work) -> list[str]:
    return [a.get("author", {}).get("display_name") or "" for a in (work.get("authorships") or [])]


def _fold(s) -> str:
    s = unicodedata.normalize("NFKD", re.sub(r"<[^>]+>", " ", s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^\w]+", " ", re.sub(r"^\s*retracted( article)?:", " ", s)).strip()


def same_title(cited: str, found: str) -> bool:
    """True if the titles match, allowing one of them to leave out the subtitle.

    A main title under three words ("Deep learning") is shared by many works, so it is not enough.
    """
    a, b = _fold(cited), _fold(found)
    if not a or not b:
        return False
    if SequenceMatcher(None, a, b).ratio() >= TITLE_MATCH:
        return True
    if a != _fold(SUBTITLE.split(found, maxsplit=1)[0]) and b != _fold(SUBTITLE.split(cited, maxsplit=1)[0]):
        return False
    short = min(a, b, key=len)
    return len(short.split()) >= 3 or (len(short) >= 6 and bool(UNSPACED.search(short)))


def same_author(cited: str, names: list[str]) -> bool:
    """True if one listed author has the cited surname, as whole words.

    Accepts "Hawking", "Hawking, S.", "S. Hawking", "Hawking S" and "Stephen Hawking".
    """
    cited = re.sub(r"\bet al\b.*", "", cited, flags=re.I).strip()
    words = cited.split(",")[0].split() if "," in cited else cited.split()
    if len(words) > 1 and re.fullmatch(r"(?:[A-Z]\.?-?){1,3}", words[-1]):
        words = words[:-1]                                   # "Hawking SW"
    words = _fold(" ".join(words)).split()
    words = [w for w in words if not re.fullmatch("[a-z]", w)] or words
    for name in names:
        have = _fold(name).split()
        if words and words[-1] in have and all(w in have or w[0] in have for w in words[:-1]):
            return True
    return False


def _year(v):
    m = re.match(r"\s*(\d{4})", str(v))                      # "2020a" is 2020
    return int(m[1]) if m else None


def mismatch(rec: dict, title: str, author: str, year) -> str:
    """Say how the resolved record differs from the citation; empty if it does not."""
    why = []
    if title and not same_title(title, rec["resolved_title"]):
        why.append("title")
    if author and not same_author(author, rec["authors"]):
        why.append("author")
    if year and rec["year"] and (_year(year) is None or abs(int(rec["year"]) - _year(year)) > 1):
        why.append("year")
    return ", ".join(why)


def _clean_doi(doi: str) -> str:
    """Strip a leading doi.org URL or 'doi:' PREFIX (not a character set) and normalize."""
    doi = (doi or "").strip()
    low = doi.lower()
    for p in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if low.startswith(p):
            return doi[len(p):].strip()
    return doi


def _crossref(doi: str, mailto: str):
    data, err = _get(_url(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}", mailto), mailto)
    return (data or {}).get("message"), err


def _apply_updates(out: dict, message: dict) -> None:
    """Crossref: `updated-by` lists notices about this work; `update-to` means this DOI is itself a notice."""
    about = [((u.get("type") or "").lower(), u.get("DOI", "")) for u in message.get("updated-by") or []]
    retraction = [d for t, d in about if t in ("retraction", "withdrawal", "removal")]
    if retraction:
        out.update(status="RETRACTED", is_retracted=True, retraction_source=f"crossref:updated-by:{retraction[0]}")
    elif message.get("update-to") and out["status"] == "VERIFIED":
        kind = (message["update-to"][0].get("type") or "update").lower()
        out.update(status="FLAGGED", note=f"this DOI is a {kind} notice for {message['update-to'][0].get('DOI', '')}, not the work itself")
    elif about and out["status"] == "VERIFIED":
        out.update(status="FLAGGED", note="; ".join(f"{t}: {d}" for t, d in about))


def resolve_doi(doi: str, mailto: str, title: str = "", author: str = "", year=None) -> dict:
    doi = _clean_doi(doi)
    out = {"doi": doi, "status": "UNVERIFIED", "resolved_title": None, "authors": [],
           "year": None, "journal": None, "is_retracted": False, "retraction_source": None, "backend": None, "note": ""}
    if not doi:
        out["note"] = "empty DOI"
        return out

    data, err = _get(_url(f"https://api.openalex.org/works/doi:{urllib.parse.quote(doi)}", mailto), mailto)
    message, err2 = _crossref(doi, mailto)
    if data:
        out["backend"] = "openalex"
        out["resolved_title"] = data.get("title")
        out["authors"] = _openalex_authors(data)
        out["year"] = data.get("publication_year")
        out["journal"] = ((data.get("primary_location") or {}).get("source") or {}).get("display_name")
        out["is_retracted"] = bool(data.get("is_retracted"))
        out["status"] = "RETRACTED" if out["is_retracted"] else "VERIFIED"
        if out["is_retracted"]:
            out["retraction_source"] = "openalex:is_retracted"
        if not message:                                     # 404: not a Crossref DOI (DataCite, for example)
            out["note"] = f"corrections and concerns not checked (crossref: {err2})"
            if "404" not in str(err2) and not out["is_retracted"]:
                out.update(status="ERROR", note=f"could not check for a retraction, run again (crossref: {err2})")
    elif message:
        out["backend"] = "crossref"
        out["resolved_title"] = (message.get("title") or [None])[0]
        out["authors"] = [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in message.get("author") or []]
        dp = (message.get("published") or message.get("published-print") or message.get("published-online") or {}).get("date-parts")
        out["year"] = dp[0][0] if dp and dp[0] else None
        out["journal"] = (message.get("container-title") or [None])[0]
        out["status"] = "VERIFIED"
    else:
        missing = all("404" in str(e) for e in (err, err2))
        out["status"] = "UNVERIFIED" if missing else "ERROR"
        out["note"] = ("unresolved" if missing else "could not check, run again") + f" (openalex: {err}; crossref: {err2})"
        return out

    if message:
        _apply_updates(out, message)
    why = mismatch(out, title, author, year)
    if why and out["status"] != "RETRACTED":
        out.update(status="UNVERIFIED", note=f"DOI resolves to a different work ({why} do not match the citation)")
    return out


def reverse_lookup(title: str, author: str, year, mailto: str) -> dict:
    out = {"doi": None, "status": "UNVERIFIED", "resolved_title": title, "authors": [], "year": year,
           "journal": None, "is_retracted": False, "retraction_source": None, "backend": "openalex", "note": ""}
    data, err = _get(_url("https://api.openalex.org/works", mailto, search=title, per_page=5), mailto)
    if data is None:
        out.update(status="ERROR", note=f"could not check, run again (openalex: {err})")
        return out
    results = data.get("results") or []
    for w in results:
        rec = {"resolved_title": w.get("title"), "authors": _openalex_authors(w), "year": w.get("publication_year")}
        doi = _clean_doi(w.get("doi") or "")
        if doi and not mismatch(rec, title, author, year):
            res = resolve_doi(doi, mailto, title, author, year)
            res["note"] = "; ".join(n for n in ("matched via title reverse-lookup", res["note"]) if n)
            return res
    if results:
        w = results[0]
        out["note"] = (f"no matching record; nearest is \"{(w.get('title') or '')[:80]}\" "
                       f"({w.get('publication_year')}, {w.get('doi') or 'no DOI'}): review manually")
    else:
        out["note"] = "no record for this title: likely fabricated, investigate"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Resolve citations against OpenAlex/CrossRef and report retraction status.")
    ap.add_argument("dois", nargs="*", help="DOIs to resolve (or pipe one per line on stdin)")
    ap.add_argument("--title", help="look a work up by title; with one DOI, the title that DOI should have")
    ap.add_argument("--author", default="", help="author surname the record must have")
    ap.add_argument("--year", default="", help="publication year the record must have (within 1)")
    ap.add_argument("--mailto", default="", help="contact email to send with requests (optional; only if its owner agreed)")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a markdown table")
    args = ap.parse_args()

    # Resolved titles/authors and the status icons are non-ASCII; force UTF-8 so
    # this runs on Windows consoles (cp1252) and anywhere else.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 - older Pythons / odd streams
        pass

    results = []
    dois = list(args.dois)
    expect = (args.title or "", args.author, args.year or None)
    if len(dois) > 1 and any(expect):
        ap.error("--title/--author/--year describe one work: give one DOI with them")
    if not dois and args.title:
        results.append(reverse_lookup(*expect, args.mailto))
    elif not dois and not sys.stdin.isatty():
        dois += [ln.strip() for ln in sys.stdin if ln.strip()]
    for i, doi in enumerate(dois):
        if i:
            time.sleep(0.3)  # be polite
        results.append(resolve_doi(doi, args.mailto, *expect))
    if not results:
        ap.error("nothing to check: give DOIs, --title, or DOIs on stdin")

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print("| Status | DOI | Resolved title | Authors | Year | Note |")
        print("|:---|:---|:---|:---|:---|:---|")
        for r in results:
            icon = {"VERIFIED": "✅", "RETRACTED": "⛔", "UNVERIFIED": "⚠️", "FLAGGED": "🚩", "ERROR": "❔"}.get(r["status"], "?")
            auths = ", ".join(r["authors"][:2]) + ("…" if len(r["authors"]) > 2 else "")
            title = (r["resolved_title"] or "")[:60]
            print(f"| {icon} {r['status']} | {r['doi'] or '—'} | {title} | {auths} | {r['year'] or ''} | {r['retraction_source'] or r['note']} |")

    bad = [r for r in results if r["status"] in ("UNVERIFIED", "RETRACTED", "ERROR")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
