"""Orchestrator: runs the six agents in sequence, records an agent trace, publishes partial results
and caches the final report per (ticker, filing pair)."""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict

from . import config
from .agents import analyst, differ, extractor, fetcher, verifier
from .trace import Trace

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _report_path(ticker: str):
    return config.REPORT_DIR / f"{ticker.upper()}.json"


def cached_report(ticker: str) -> dict | None:
    p = _report_path(ticker)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return None


def list_cached() -> list[dict]:
    out = []
    for p in sorted(config.REPORT_DIR.glob("*.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
            out.append({"ticker": r["ticker"], "company": r["company"], "findings": len(r["findings"]),
                        "generated_at": r["generated_at"]})
        except Exception:
            continue
    return out


def run(ticker: str, job: dict) -> dict:
    tr: Trace = job["trace"]
    ticker = ticker.upper().strip()
    report: dict = {"ticker": ticker}
    job["partial"] = report

    with tr.step("Fetcher", "Resolve ticker to SEC CIK") as ev:
        cik, company = fetcher.resolve_ticker(ticker)
        ev.detail = f"{company} (CIK {cik})"
    report.update(company=company, cik=cik)

    with tr.step("Fetcher", "Locate the two latest 10-K filings") as ev:
        filings = fetcher.latest_annual_filings(cik)
        ev.detail = " vs ".join(f"{f.form} filed {f.filing_date}" for f in filings)
    new_f, old_f = filings
    with tr.step("Fetcher", "Download filings from EDGAR (rate-limited, cached)") as ev:
        for f in filings:
            fetcher.download(f)
        ev.detail = f"{len(new_f.html)//1024} KB + {len(old_f.html)//1024} KB"
    report["filings"] = {k: {kk: vv for kk, vv in asdict(f).items() if kk != "html"} for k, f in
                         (("new", new_f), ("old", old_f))}

    sections = {}
    with tr.step("Extractor", "Isolate Item 1A Risk Factors and Item 7 MD&A") as ev:
        new_s, old_s = extractor.extract(new_f.html), extractor.extract(old_f.html)
        sections = {"new": new_s, "old": old_s}
        ev.detail = (f"Risk Factors {len(old_s['risk_factors'])}->{len(new_s['risk_factors'])} paragraphs, "
                     f"MD&A {len(old_s['mdna'])}->{len(new_s['mdna'])} paragraphs")
        if not new_s["risk_factors"] or not old_s["risk_factors"]:
            ev.status = "warn"
            ev.detail += " (Risk Factors section not found in one filing)"

    all_changes: list[differ.Change] = []
    diff_stats = {}
    with tr.step("Differ", "Align paragraphs year over year (fuzzy similarity matrix)") as ev:
        for sec, cap in (("risk_factors", config.MAX_CANDIDATES_RISK), ("mdna", config.MAX_CANDIDATES_MDA)):
            ch, st = differ.diff_section(sections["old"][sec], sections["new"][sec], sec)
            diff_stats[sec] = st | {"candidates_sent": min(cap, len(ch))}
            all_changes.extend(ch[:cap])
        rf, md = diff_stats["risk_factors"], diff_stats["mdna"]
        ev.detail = (f"Risk Factors: +{rf['added']} / -{rf['removed']} / ~{rf['modified']}; "
                     f"MD&A: +{md['added']} / -{md['removed']} / ~{md['modified']}; "
                     f"top {len(all_changes)} sent to Analyst")
    report["diff_stats"] = diff_stats
    report["candidates"] = [{"id": c.id, "section": c.section, "kind": c.kind, "score": c.score,
                             "preview": (c.new or c.old)[:160]} for c in all_changes]

    with tr.step("Analyst", f"Classify {len(all_changes)} changes with Gemini (structured JSON)") as ev:
        log_lines: list[str] = []

        def log(msg: str) -> None:
            log_lines.append(msg)
            bad = any(w in msg for w in ("unavailable", "retry", "failed", "malformed"))
            tr.add("Analyst", msg, status="warn" if bad else "ok", ms=0)

        raw, an_stats = analyst.analyze(company, all_changes, log)
        ev.detail = (f"{len(raw)} raw findings from {an_stats['batches']} batches; models: "
                     + ", ".join(f"{m} x{n}" for m, n in an_stats["models"].items()))
        if an_stats["failed_batches"]:
            ev.status = "warn"
            ev.detail += f"; {an_stats['failed_batches']} batch(es) failed, partial results kept"
    report["analyst_stats"] = an_stats

    with tr.step("Verifier", "Ground every claim in verbatim filing text") as ev:
        kept, v_stats = verifier.verify(raw, {c.id: c for c in all_changes})
        ev.detail = f"kept {v_stats['kept']} of {v_stats['checked']}; dropped {v_stats['dropped']}"
        if v_stats["dropped_by_reason"]:
            ev.detail += " (" + ", ".join(f"{k}: {v}" for k, v in v_stats["dropped_by_reason"].items()) + ")"
    report["verifier_stats"] = v_stats
    report["findings"] = kept

    with tr.step("Reporter", "Assemble report and cache it") as ev:
        report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        report["trace"] = tr.to_list()
        report["elapsed_s"] = round(time.time() - tr.t0, 1)
        ev.detail = f"{len(kept)} verified findings"
    report["trace"] = tr.to_list()
    _report_path(ticker).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def start_job(ticker: str) -> str:
    job_id = uuid.uuid4().hex[:10]
    job = {"id": job_id, "ticker": ticker.upper(), "status": "running", "trace": Trace(), "result": None,
           "error": None, "partial": None}
    with _jobs_lock:
        JOBS[job_id] = job

    def target():
        try:
            job["result"] = run(ticker, job)
            job["status"] = "done"
        except Exception as e:
            job["status"] = "error"
            job["error"] = f"{type(e).__name__}: {e}"[:400]

    threading.Thread(target=target, daemon=True).start()
    return job_id


def job_view(job_id: str) -> dict | None:
    job = JOBS.get(job_id)
    if not job:
        return None
    return {"id": job["id"], "ticker": job["ticker"], "status": job["status"], "error": job["error"],
            "trace": job["trace"].to_list(), "result": job["result"]}
