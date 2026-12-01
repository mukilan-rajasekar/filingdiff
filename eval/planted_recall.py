"""Planted-edit recall benchmark for the Differ (deterministic, no LLM, no API key).

Why: a finding the Differ never surfaces can't be recovered by the Analyst or Verifier, so the
Differ's recall under the fixed LLM budget (42 candidates) caps the recall of the whole system.
There is no public labeled dataset of "material 10-K edits", so we plant known edits into real
filing pairs and measure how many reach the Analyst.

Method: for each company, take the real Risk Factors and MD&A from its two latest 10-Ks (all the
real year-over-year edits stay in place as competition), pick paragraphs that did not change, and
plant one edit of each type into the NEW filing (both filings for the numeric/date cases, so only
the number or year differs). An edit counts as surfaced if the planted paragraph is among the
candidates sent to the Analyst and the planted words are inside its changed spans.

Edit types (each is a real-world pattern an analyst cares about):
  modal      "may" -> "will" in an existing sentence (1 word)
  negation   "not " removed from an existing sentence (1 word)
  guidance   capex guidance sentence, $10 billion -> $18 billion (numbers only)
  deadline   completion deadline 2027 -> 2030 (year only)
  weakness   "We have identified a material weakness in our internal control." inserted (11 words)
  probe      a new 24-word DOJ investigation sentence inserted

Usage: python -m eval.planted_recall [TICKER ...]   (compares eval/baseline_differ_v1.py, the
original sprint Differ, with app/agents/differ.py). Writes eval/results/planted_recall.json.
"""
from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path

from app import config
from app.agents import differ, extractor, fetcher
from eval import baseline_differ_v1 as base

TYPES = ["modal", "negation", "guidance", "deadline", "weakness", "probe"]
SEEDS = [1, 2, 3]
CAPS = {"risk_factors": config.MAX_CANDIDATES_RISK, "mdna": config.MAX_CANDIDATES_MDA}


def plant(kind: str, old_p: str, new_p: str) -> tuple[str, str, str] | None:
    """Returns (old_paragraph, new_paragraph, planted_token) or None if the paragraph doesn't fit."""
    if kind == "modal":
        if " may " not in new_p:
            return None
        return old_p, new_p.replace(" may ", " will ", 1), "will"
    if kind == "negation":
        m = re.search(r"\b(do|does|did|is|are|was|were|will|would|could|may|cannot|can) not ", new_p)
        if not m:
            return None
        return old_p, new_p[:m.end() - 4] + new_p[m.end():], "not"
    if kind == "guidance":
        s = " We expect capital expenditures of approximately ${} billion over the next fiscal year."
        return old_p + s.format(10), new_p + s.format(18), "$18"
    if kind == "deadline":
        s = " We currently expect the program to be completed by {}."
        return old_p + s.format(2027), new_p + s.format(2030), "2030."
    if kind == "weakness":
        return old_p, new_p + " We have identified a material weakness in our internal control.", "weakness"
    if kind == "probe":
        return old_p, new_p + (" We are now the subject of an investigation by the U.S. Department of Justice "
                               "regarding our sales practices in certain international markets."), "Justice"
    raise ValueError(kind)


def surfaced(changes: list, selected_ids: set[str], para: str, token: str) -> tuple[bool, bool]:
    for c in changes:
        if c.new == para:
            changed = " ".join(t for op, t in c.diff_ops if op in "+-") if c.kind == "modified" else c.new
            hit = token.strip(".").lower() in changed.lower()
            return hit, hit and c.id in selected_ids
    return False, False


def run_ticker(ticker: str) -> list[dict]:
    cik, company = fetcher.resolve_ticker(ticker)
    new_f, old_f = fetcher.latest_annual_filings(cik)
    for f in (new_f, old_f):
        fetcher.download(f)
    new_s, old_s = extractor.extract(new_f.html), extractor.extract(old_f.html)
    rows = []
    for seed in SEEDS:
        rnd = random.Random(f"{ticker}-{seed}")
        sec_old = {s: list(old_s[s]) for s in CAPS}
        sec_new = {s: list(new_s[s]) for s in CAPS}
        planted = []  # (type, section, new_paragraph, token)
        for kind in TYPES:
            sec = "mdna" if kind in ("guidance",) else rnd.choice(["risk_factors", "mdna"])
            olds = set(sec_old[sec])
            idxs = [i for i, p in enumerate(sec_new[sec]) if p in olds and len(p.split()) > 25
                    and all(p != q for _, _, q, _ in planted)]
            rnd.shuffle(idxs)
            for i in idxs:
                p = sec_new[sec][i]
                r = plant(kind, p, p)
                if r:
                    o2, n2, tok = r
                    sec_old[sec][sec_old[sec].index(p)] = o2
                    sec_new[sec][i] = n2
                    planted.append((kind, sec, n2, tok))
                    break
        for name, mod, select in (("baseline_v1", base, None), ("current", differ, differ.select_candidates)):
            by_sec = {s: mod.diff_section(sec_old[s], sec_new[s], s)[0] for s in CAPS}
            if select:
                sel = select(by_sec, CAPS)
            else:
                sel = [c for s in CAPS for c in by_sec[s][:CAPS[s]]]
            ids = {c.id for c in sel}
            for kind, sec, para, tok in planted:
                det, inb = surfaced(by_sec[sec], ids, para, tok)
                rows.append({"ticker": ticker, "seed": seed, "differ": name, "type": kind, "section": sec,
                             "detected": det, "within_budget": inb,
                             "real_edits_competing": sum(len(v) for v in by_sec.values())})
    return rows


def main(tickers: list[str]) -> None:
    rows = []
    for t in tickers:
        print("running", t, flush=True)
        rows += run_ticker(t)
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    (out / "planted_recall.json").write_text(json.dumps(rows, indent=1))
    print("\n| edit type | baseline detected | baseline sent to Analyst | current detected | current sent to Analyst |")
    print("|---|---|---|---|---|")
    for kind in TYPES + ["ALL"]:
        cells = []
        for name in ("baseline_v1", "current"):
            sub = [r for r in rows if r["differ"] == name and (kind == "ALL" or r["type"] == kind)]
            cells += [f"{sum(r['detected'] for r in sub)}/{len(sub)}", f"{sum(r['within_budget'] for r in sub)}/{len(sub)}"]
        print(f"| {kind} | " + " | ".join(cells) + " |")
    n = len({(r['ticker'], r['seed']) for r in rows})
    print(f"\n{len(tickers)} companies x {len(SEEDS)} seeds = {n} filing pairs; "
          f"median real edits competing: {sorted(r['real_edits_competing'] for r in rows)[len(rows)//2]}")


if __name__ == "__main__":
    main([t.upper() for t in sys.argv[1:]] or ["NVDA", "TSLA", "KO", "SNAP", "MSFT", "AAPL", "JPM", "PFE"])
