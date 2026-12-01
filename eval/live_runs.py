"""End-to-end runs on real filing pairs (needs GEMINI_API_KEY). Records latency, coverage, token use,
Verifier drops by reason and Checker verdicts, and refreshes the cached demo reports.

Usage: python -m eval.live_runs NVDA TSLA ...   -> eval/results/live_runs.json
"""
from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

from app import pipeline
from app.trace import Trace


def main(tickers: list[str]) -> None:
    path = Path(__file__).parent / "results" / "live_runs.json"
    previous = [r for r in (json.loads(path.read_text()) if path.exists() else []) if "ticker" in r]
    rows = []
    for t in tickers:
        t0 = time.time()
        try:
            r = pipeline.run(t, {"trace": Trace()})
        except Exception as e:
            rows.append({"ticker": t, "ok": False, "error": f"{type(e).__name__}: {e}"[:200]})
            print(t, "ERROR", e, flush=True)
            continue
        v, c, a = r["verifier_stats"], r["checker_stats"], r["analyst_stats"]
        row = {"ticker": t, "ok": True, "complete": r["complete"], "seconds": round(time.time() - t0, 1),
               "edits_detected": sum(r["diff_stats"][s][k] for s in r["diff_stats"] for k in ("added", "removed", "modified")),
               "sent_to_analyst": len(r["candidates"]), "sent_via_triggers": sum(1 for x in r["candidates"] if x["flags"]),
               "analyst_findings": v["checked"], "unreviewed": a["unreviewed"],
               "verifier_dropped": v["dropped"], "verifier_dropped_by_reason": v["dropped_by_reason"],
               "checker_supported": c["supported"], "checker_partial": c["partial"], "checker_unsupported": c["unsupported"],
               "findings_shown": len(r["findings"]), "tokens": r["tokens"]}
        rows.append(row)
        print(json.dumps(row), flush=True)
        time.sleep(5)  # be gentle with free-tier rate limits
    rerun = {r["ticker"] for r in rows}
    rows = [r for r in previous if r["ticker"] not in rerun] + rows  # merge: latest run per ticker wins
    ok = [x for x in rows if x.get("ok")]
    if ok:
        secs = sorted(x["seconds"] for x in ok)
        summary = {"runs": len(rows), "succeeded": len(ok), "complete": sum(x["complete"] for x in ok),
                   "p50_seconds": statistics.median(secs), "max_seconds": secs[-1],
                   "mean_tokens": round(statistics.mean(x["tokens"]["input"] + x["tokens"]["output"] for x in ok))}
        print("SUMMARY", json.dumps(summary))
        rows.append({"summary": summary})
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    (out / "live_runs.json").write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main([t.upper() for t in sys.argv[1:]] or ["NVDA", "TSLA", "KO", "SNAP", "MSFT", "GOOGL", "AAPL", "PFE"])
