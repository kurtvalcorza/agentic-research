#!/usr/bin/env python3
"""
kappa.py — inter-rater agreement for dual-reviewer screening. Standard library
only (math) — no dependencies.

Dual independent screening is the systematic-review gold standard; the modern
LLM analogue runs two independent screeners (two models or two prompts) and
adjudicates disagreements. This script quantifies how well the two agree
(Cohen's kappa — chance-corrected, because raw % agreement is inflated by the
include/exclude class imbalance) and, when a reference/gold column is supplied,
how each rater performs against it (sensitivity/recall + Matthews correlation,
the metrics the LLM-screening literature reports).

It also lists the DISAGREEMENTS — the records a third reviewer/human must
adjudicate.

INPUT — JSONL (one record per line) or CSV with a header. Each record needs an
id and two rater labels; a reference label is optional:
  {"id": "p001", "rater_a": "INCLUDE", "rater_b": "EXCLUDE", "reference": "INCLUDE"}
Labels are case-insensitive; INCLUDE/EXCLUDE (UNCERTAIN allowed, treated as its
own category for kappa; for MCC it is mapped to EXCLUDE unless --uncertain-include).

USAGE
  python kappa.py screening.jsonl
  python kappa.py screening.csv --a rater_a --b rater_b --ref reference
  python kappa.py screening.jsonl --json

OUTPUT
  Markdown (default): kappa, % agreement, interpretation, per-rater metrics vs
  reference (if given), and the disagreement list. --json for machine output.
  Exit 0 (this is a measurement, not a gate) unless --min-kappa is set, in which
  case exit 1 if kappa is below the floor. If every label is the same, kappa is
  undefined; full agreement passes, with a note on stderr.
  Exit 2 if any record lacks a label: an unscreened record is not an agreement.
  With --min-kappa, also exit 2 on a malformed line or a label outside --labels
  (two screeners that both wrote ERROR did not agree on anything). For ratings
  other than screening, name them: --labels LOW,HIGH,UNCLEAR.
"""
from __future__ import annotations
import argparse, csv, json, math, sys


def load(path: str):
    """Return (rows, number of malformed lines skipped)."""
    rows, bad = [], 0
    if path and path.lower().endswith(".csv"):
        with open(path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    else:
        src = open(path, encoding="utf-8") if path else sys.stdin
        for n, ln in enumerate(src, 1):
            ln = ln.strip()
            if not ln:
                continue
            try:
                rows.append(json.loads(ln))
            except json.JSONDecodeError as e:
                bad += 1
                sys.stderr.write(f"[kappa] skipping malformed line {n}: {e}\n")
    return rows, bad


def norm(label) -> str:
    return str(label or "").strip().upper()


def cohens_kappa(pairs: list[tuple[str, str]]) -> tuple[float, float, dict]:
    """Return (kappa, observed_agreement, confusion) for two raters."""
    n = len(pairs)
    if n == 0:
        return float("nan"), float("nan"), {}
    cats = sorted({a for a, _ in pairs} | {b for _, b in pairs})
    conf = {(a, b): 0 for a in cats for b in cats}
    for a, b in pairs:
        conf[(a, b)] += 1
    po = sum(conf[(c, c)] for c in cats) / n
    a_marg = {c: sum(conf[(c, b)] for b in cats) / n for c in cats}
    b_marg = {c: sum(conf[(a, c)] for a in cats) / n for c in cats}
    pe = sum(a_marg[c] * b_marg[c] for c in cats)
    kappa = (po - pe) / (1 - pe) if (1 - pe) else float("nan")
    return kappa, po, conf


def interpret(k: float) -> str:
    if k != k:  # nan
        return "undefined"
    if k < 0: return "less than chance"
    if k < 0.20: return "slight"
    if k < 0.40: return "fair"
    if k < 0.60: return "moderate"
    if k < 0.80: return "substantial"
    return "almost perfect"


def _md(x, pct: bool = False) -> str:
    """Format a metric for markdown, rendering NaN/inf as 'n/a' (never a literal 'nan')."""
    if not (isinstance(x, (int, float)) and math.isfinite(x)):
        return "n/a"
    return f"{x:.1%}" if pct else f"{x:.3f}"


def vs_reference(rater: list[str], ref: list[str], uncertain_include: bool) -> dict:
    def bin_(x):
        x = norm(x)
        if x == "INCLUDE":
            return 1
        if x == "UNCERTAIN":
            return 1 if uncertain_include else 0
        return 0
    tp = tn = fp = fn = 0
    for r, g in zip(rater, ref):
        rb, gb = bin_(r), bin_(g)
        if rb and gb: tp += 1
        elif rb and not gb: fp += 1
        elif not rb and gb: fn += 1
        else: tn += 1
    sens = tp / (tp + fn) if (tp + fn) else float("nan")   # recall — the key SR metric
    spec = tn / (tn + fp) if (tn + fp) else float("nan")
    prec = tp / (tp + fp) if (tp + fp) else float("nan")
    denom = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    mcc = ((tp * tn - fp * fn) / denom) if denom else float("nan")
    return {"tp": tp, "tn": tn, "fp": fp, "fn": fn, "sensitivity_recall": sens,
            "specificity": spec, "precision": prec, "mcc": mcc}


def _json_safe(obj):
    """Recursively replace non-finite floats (NaN/inf) with None so json.dumps emits valid JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    return obj


def main() -> int:
    ap = argparse.ArgumentParser(description="Dual-reviewer agreement (Cohen's kappa) + reference metrics.")
    ap.add_argument("infile", nargs="?")
    ap.add_argument("--a", default="rater_a"); ap.add_argument("--b", default="rater_b")
    ap.add_argument("--ref", default="reference"); ap.add_argument("--id", default="id")
    ap.add_argument("--uncertain-include", action="store_true", help="count UNCERTAIN as INCLUDE for MCC")
    ap.add_argument("--min-kappa", type=float, default=None, help="exit 1 if kappa below this floor")
    ap.add_argument("--labels", default="INCLUDE,EXCLUDE,UNCERTAIN", help="labels --min-kappa accepts, comma-separated")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    rows, malformed = load(args.infile)
    pairs = [(norm(r.get(args.a)), norm(r.get(args.b))) for r in rows]
    missing = [r.get(args.id, i) for i, (r, p) in enumerate(zip(rows, pairs)) if not all(p)]
    if missing or not rows:
        sys.stderr.write(f"[kappa] {len(missing)} of {len(rows)} records have a missing label "
                         f"(first: {', '.join(map(str, missing[:20]))}); screen them first\n" if rows else "[kappa] no records\n")
        return 2
    unknown = {x for p in pairs for x in p} - {norm(x) for x in args.labels.split(",")}
    if args.min_kappa is not None and (malformed or unknown):
        sys.stderr.write(f"[kappa] cannot gate: {malformed} malformed lines; labels not in --labels: {', '.join(sorted(unknown)) or 'none'}\n")
        return 2
    kappa, po, _ = cohens_kappa(pairs)
    disagreements = [r.get(args.id, i) for i, r in enumerate(rows) if norm(r.get(args.a)) != norm(r.get(args.b))]

    has_ref = any(args.ref in r and r.get(args.ref) not in (None, "") for r in rows)
    ref_metrics = None
    if has_ref:
        ref = [norm(r.get(args.ref)) for r in rows]
        ref_metrics = {
            "rater_a": vs_reference([norm(r.get(args.a)) for r in rows], ref, args.uncertain_include),
            "rater_b": vs_reference([norm(r.get(args.b)) for r in rows], ref, args.uncertain_include),
        }

    result = {"n": len(rows), "cohens_kappa": kappa, "observed_agreement": po,
              "interpretation": interpret(kappa), "n_disagreements": len(disagreements),
              "disagreements": disagreements, "vs_reference": ref_metrics}

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    if args.json:
        print(json.dumps(_json_safe(result), indent=2, allow_nan=False))
    else:
        print("# Dual-reviewer screening agreement\n")
        print(f"- Records double-screened: **{result['n']}**")
        kdisp = _md(kappa)
        print(f"- Cohen's kappa: **{kdisp}** ({result['interpretation']})  ·  observed agreement: {_md(po, pct=True)}")
        print(f"- Disagreements to adjudicate (3rd reviewer/human): **{len(disagreements)}**")
        if kappa == kappa and kappa < 0.60:
            print("\n> ⚠️ Kappa below 0.60 (moderate) — the criteria may be ambiguous. Pilot/refine criteria and re-screen before trusting the split.")
        if ref_metrics:
            print("\n## Vs reference (gold/adjudicated)\n")
            print("| Rater | Sensitivity/recall | Specificity | Precision | MCC |")
            print("|:--|:--|:--|:--|:--|")
            for k, m in ref_metrics.items():
                print(f"| {k} | {_md(m['sensitivity_recall'])} | {_md(m['specificity'])} | {_md(m['precision'])} | {_md(m['mcc'])} |")
            print("\n> Recall is the metric that matters for screening — a missed include is the costly error. Report it (and the chance-corrected MCC), not raw accuracy, which class imbalance inflates.")
        if disagreements:
            print("\n## Disagreements (adjudicate these)\n")
            print(", ".join(str(d) for d in disagreements[:50]) + (" …" if len(disagreements) > 50 else ""))

    if args.min_kappa is not None:
        if kappa != kappa:
            sys.stderr.write("[kappa] undefined: every label is the same, so agreement beyond chance cannot be shown\n")
        elif kappa < args.min_kappa:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
