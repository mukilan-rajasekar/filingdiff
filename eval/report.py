"""Prints the README tables from eval/results/*.json.  Usage: python -m eval.report"""
import collections
import json
import statistics
from pathlib import Path

R = Path(__file__).parent / "results"
rows = [x for x in json.loads((R / "live_runs.json").read_text()) if "ticker" in x and x.get("ok")]
print("| Company | Seconds | Edits found | Sent to Analyst (via triggers) | Verifier drops* | Checker: supported / partly / unsupported | Shown | Gemini tokens |")
print("|---|---:|---:|---:|---:|---:|---:|---:|")
tot = collections.Counter()
for x in rows:
    vd = x["verifier_dropped"] - x["verifier_dropped_by_reason"].get("immaterial (analyst)", 0)
    tok = x["tokens"]["input"] + x["tokens"]["output"]
    print(f"| {x['ticker']} | {x['seconds']} | {x['edits_detected']} | {x['sent_to_analyst']} ({x['sent_via_triggers']}) | {vd} | "
          f"{x['checker_supported']} / {x['checker_partial']} / {x['checker_unsupported']} | {x['findings_shown']} | {tok:,} |")
    tot.update(vd=vd, cs=x["checker_supported"], cp=x["checker_partial"], cu=x["checker_unsupported"], sh=x["findings_shown"],
               sent=x["sent_to_analyst"], trig=x["sent_via_triggers"], tok=tok)
reasons = collections.Counter()
for x in rows:
    reasons.update(x["verifier_dropped_by_reason"])
secs = [x["seconds"] for x in rows]
print(f"\nTotals: {tot}\nVerifier reasons: {dict(reasons)}\nseconds p50 {statistics.median(secs)} max {max(secs)}; "
      f"mean tokens {round(tot['tok'] / len(rows))}; complete {sum(x['complete'] for x in rows)}/{len(rows)}")
