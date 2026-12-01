"""Fetcher agent: resolves a ticker to a CIK and downloads the two most recent annual reports from SEC EDGAR.

Uses only SEC's free public endpoints, a declared User-Agent, a client-side rate limiter (< 10 req/s)
and an on-disk cache so repeated runs never re-download a filing.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

import httpx

from .. import config

_lock = threading.Lock()
_last = [0.0]


def _throttle() -> None:
    with _lock:
        wait = (1.0 / config.SEC_MAX_RPS) - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


def _get(url: str, retries: int = 4) -> bytes:
    headers = {"User-Agent": config.SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    delay = 1.0
    for attempt in range(retries):
        _throttle()
        try:
            r = httpx.get(url, headers=headers, timeout=30, follow_redirects=True)
            if r.status_code == 200:
                return r.content
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 2
                continue
            r.raise_for_status()
        except httpx.TransportError:
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"SEC request failed after {retries} attempts: {url}")


def _cached(name: str, url: str, max_age_s: int | None = None) -> bytes:
    path = config.RAW_DIR / name
    if path.exists() and (max_age_s is None or time.time() - path.stat().st_mtime < max_age_s):
        return path.read_bytes()
    data = _get(url)
    path.write_bytes(data)
    return data


@dataclass
class Filing:
    form: str
    accession: str
    filing_date: str
    report_date: str
    primary_doc: str
    url: str
    html: str = ""


def resolve_ticker(ticker: str) -> tuple[str, str]:
    data = json.loads(_cached("company_tickers.json", "https://www.sec.gov/files/company_tickers.json", 7 * 86400))
    t = ticker.upper().strip()
    for row in data.values():
        if row["ticker"].upper() == t:
            return str(row["cik_str"]).zfill(10), row["title"]
    raise ValueError(f"Unknown ticker '{ticker}' (not in SEC company_tickers.json)")


ANNUAL_FORMS = ("10-K", "10-K405")  # original annual reports only: 10-K/A amendments and 20-F are excluded


def _annual_from(rec: dict, cik: str) -> list[Filing]:
    out: list[Filing] = []
    for i, form in enumerate(rec.get("form", [])):
        if form in ANNUAL_FORMS and rec["primaryDocument"][i]:
            acc = rec["accessionNumber"][i]
            url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                   f"{acc.replace('-', '')}/{rec['primaryDocument'][i]}")
            out.append(Filing(form, acc, rec["filingDate"][i], rec["reportDate"][i], rec["primaryDocument"][i], url))
    return out


def latest_annual_filings(cik: str, n: int = 2) -> list[Filing]:
    sub = json.loads(_cached(f"submissions_{cik}.json", f"https://data.sec.gov/submissions/CIK{cik}.json", 86400))
    out = _annual_from(sub["filings"]["recent"], cik)
    # Frequent filers (banks issuing many prospectuses) push older 10-Ks out of the "recent" list;
    # EDGAR pages them into extra submission files.
    for page in sub["filings"].get("files", []):
        if len(out) >= n:
            break
        name = page["name"]
        rec = json.loads(_cached(name, f"https://data.sec.gov/submissions/{name}", 86400))
        out += _annual_from(rec, cik)
    out.sort(key=lambda f: f.filing_date, reverse=True)
    if len(out) < n:
        raise ValueError("Fewer than two original 10-K annual reports found on EDGAR for this company "
                         "(foreign filers using Form 20-F are not supported yet)")
    return out[:n]


def download(f: Filing) -> Filing:
    f.html = _cached(f"{f.accession}.htm", f.url).decode("utf-8", errors="replace")
    return f
