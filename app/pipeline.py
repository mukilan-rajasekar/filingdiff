"""Orchestrator: runs the seven stages in sequence (five deterministic tools, two Gemini agents),
records an agent trace, and caches complete reports per ticker together with the filing pair they
cover. Incomplete runs (failed or unreviewed batches) are returned but never cached."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict

from . import config
from .agents import analyst, checker, differ, extractor, fetcher, verifier
from .trace import Trace

JOBS: dict[str, dict] = {}
_jobs_lock = threading.Lock()


TICKER_RE = re.compile(r"[A-Z][A-Z0-9]{0,5}([.\-][A-Z0-9]{1,2})?")


def valid_ticker(ticker: str) -> str:
    t = (ticker or "").upper().strip()
    if not TICKER_RE.fullmatch(t):
        raise ValueError("Invalid ticker")
    return t


def _report_path(ticker: str):
    return config.REPORT_DIR / f"{valid_ticker(ticker)}.json"


def _write_atomic(path, text: str) -> None:
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def cached_report(ticker: str) -> dict | None:
    try:
        p = _report_path(ticker)
    except ValueError:
        return None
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
    ticker = valid_ticker(ticker)
    deadline = time.time() + config.RUN_DEADLINE_S
    report: dict = {"ticker": ticker, "version": 2}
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
        missing = [name for key, name in (("risk_factors", "Risk Factors"), ("mdna", "MD&A"))
                   if not new_s[key] or not old_s[key]]
        if missing:
            ev.status = "warn"
            ev.detail += " (SECTION_UNAVAILABLE: " + ", ".join(missing) + " not found in one filing; not compared)"
        report["sections_unavailable"] = missing

    diff_stats = {}
    by_section: dict[str, list[differ.Change]] = {}
    with tr.step("Differ", "Align paragraphs, find edits incl. small high-signal ones") as ev:
        for sec in ("risk_factors", "mdna"):
            ch, st = differ.diff_section(sections["old"][sec], sections["new"][sec], sec)
            by_section[sec], diff_stats[sec] = ch, st
        caps = {"risk_factors": config.MAX_CANDIDATES_RISK, "mdna": config.MAX_CANDIDATES_MDA}
        all_changes = differ.select_candidates(by_section, caps)
        sent = {c.id for c in all_changes}
        for sec in by_section:
            diff_stats[sec]["candidates_sent"] = sum(1 for c in by_section[sec] if c.id in sent)
        rf, md = diff_stats["risk_factors"], diff_stats["mdna"]
        flagged = sum(1 for c in all_changes if c.flags)
        ev.detail = (f"Risk Factors: +{rf['added']} / -{rf['removed']} / ~{rf['modified']}; "
                     f"MD&A: +{md['added']} / -{md['removed']} / ~{md['modified']}; "
                     f"top {len(all_changes)} sent to Analyst ({flagged} via high-signal triggers)")
    report["diff_stats"] = diff_stats
    report["candidates"] = [{"id": c.id, "section": c.section, "kind": c.kind, "score": c.score, "flags": c.flags,
                             "preview": (c.new or c.old)[:160]} for c in all_changes]
    report["not_sent"] = [{"id": c.id, "section": c.section, "kind": c.kind, "score": c.score, "flags": c.flags,
                           "preview": (c.new or c.old)[:200]}
                          for sec in by_section for c in by_section[sec] if c.id not in sent][:80]

    with tr.step("Analyst", f"Classify {len(all_changes)} changes with Gemini (structured JSON)") as ev:
        log_lines: list[str] = []

        def log(msg: str) -> None:
            log_lines.append(msg)
            bad = any(w in msg for w in ("unavailable", "retry", "failed", "malformed"))
            tr.add("Analyst", msg, status="warn" if bad else "ok", ms=0)

        raw, an_stats = analyst.analyze(company, all_changes, log, deadline=deadline)
        ev.detail = (f"{len(raw)} raw findings from {an_stats['batches']} batches; models: "
                     + ", ".join(f"{m} x{n}" for m, n in an_stats["models"].items())
                     + f"; {an_stats['input_tokens'] + an_stats['output_tokens']:,} tokens")
        if an_stats["unreviewed"]:
            ev.status = "warn"
            ev.detail += f"; {an_stats['unreviewed']} candidate(s) unreviewed, shown in coverage"
    report["analyst_stats"] = an_stats

    with tr.step("Verifier", "Check each quote is in the changed filing text") as ev:
        kept, v_stats = verifier.verify(raw, {c.id: c for c in all_changes})
        ev.detail = f"kept {v_stats['kept']} of {v_stats['checked']}; dropped {v_stats['dropped']}"
        if v_stats["dropped_by_reason"]:
            ev.detail += " (" + ", ".join(f"{k}: {v}" for k, v in v_stats["dropped_by_reason"].items()) + ")"
    report["verifier_stats"] = v_stats

    changes_by_id = {c.id: c for c in all_changes}
    with tr.step("Checker", "Second Gemini pass: does the evidence support each takeaway?") as ev:
        def clog(msg: str) -> None:
            tr.add("Checker", msg, status="warn" if "failed" in msg else "ok", ms=0)
        kept, c_stats = checker.check(company, kept, changes_by_id, clog)
        ev.detail = (f"supported {c_stats['supported']}, partly {c_stats['partial']}, "
                     f"unsupported {c_stats['unsupported']} (dropped)")
        if c_stats["unchecked"]:
            ev.status = "warn"
            ev.detail += f", not checked {c_stats['unchecked']}"
    report["checker_stats"] = c_stats
    report["findings"] = kept
    report["complete"] = not an_stats["unreviewed"] and not c_stats["unchecked"]
    report["tokens"] = {"input": an_stats["input_tokens"] + c_stats["input_tokens"],
                        "output": an_stats["output_tokens"] + c_stats["output_tokens"],
                        "llm_calls": an_stats["llm_calls"] + c_stats["llm_calls"]}

    with tr.step("Reporter", "Assemble report and cache it") as ev:
        report["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        report["trace"] = tr.to_list()
        report["elapsed_s"] = round(time.time() - tr.t0, 1)
        ev.detail = f"{len(kept)} findings" + ("" if report["complete"] else " (incomplete run: not cached)")
    report["trace"] = tr.to_list()
    if report["complete"]:
        _write_atomic(_report_path(ticker), json.dumps(report, indent=1))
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
