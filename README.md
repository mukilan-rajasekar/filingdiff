---
title: FilingDiff
emoji: 📑
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: Multi-agent 10-K change detector with verified claims
---

# FilingDiff

**What changed in the 10-K, and does it matter?** Type a ticker. Six agents pull the company's two latest
annual reports from SEC EDGAR, align the Risk Factors and MD&A paragraph by paragraph, have Gemini classify
every material edit, and then **drop any claim that does not quote the filing verbatim**.

Built for the Zyrelyx Global AI Hackathon (December 1 to 7, 2026). All code in this repository was written during the sprint.

## Why

Analysts re-read 100+ pages every year to spot the three sentences that changed. Generic "chat with a PDF" tools
summarize a single document and can invent quotes. FilingDiff compares two documents deterministically first,
uses the LLM only to judge and explain the edits, and verifies every quote against the source text.

## Architecture

```
ticker
  │
  ▼
1 Fetcher    SEC EDGAR: company_tickers.json -> CIK, data.sec.gov submissions -> two latest 10-Ks,
             Archives -> primary HTML. Declared User-Agent, client-side limiter (8 req/s < SEC's 10),
             retries with backoff, on-disk cache.
  ▼
2 Extractor  Inline-XBRL HTML -> leaf text blocks (hidden XBRL header removed). Finds Item 1A and Item 7
             by trying every heading occurrence (the table of contents repeats them) and keeping the
             longest section. Re-joins paragraphs split by page breaks.
  ▼
3 Differ     Normalizes text (years masked; all numbers masked in MD&A), builds a full similarity matrix
             with rapidfuzz cdist, greedy one-to-one alignment so moved paragraphs still match.
             Classifies added / removed / modified, word-level diff, ranks by size of change x investor
             keyword boost, caps candidates (30 Risk Factors + 12 MD&A) to bound LLM cost.
  ▼
4 Analyst    Gemini with a JSON response schema (pydantic): material flag, category, severity 1-5,
             headline, takeaway, verbatim evidence quote. Batches of 6 in parallel (3 workers).
             Model fallback chain + circuit breaker for 503s, backoff for 429/5xx, 60 s timeouts,
             partial results kept if a batch fails.
  ▼
5 Verifier   Deterministic checks: change id exists, quote >= 6 words and found verbatim in the cited
             side, category consistent with the diff (e.g. REMOVED_RISK must cite removed text), quote
             must touch inserted words for edited paragraphs, immaterial/boilerplate dropped.
             Drop counts by reason are shown in the UI.
  ▼
6 Reporter   Report JSON cached per ticker, full agent trace rendered as a live timeline.
```

Typical run: about 12 to 30 seconds for a cold ticker (most of it is the Analyst agent), instant for cached tickers.

## Run locally

```bash
python -m venv .venv && .venv/Scripts/activate      # or source .venv/bin/activate
pip install -r requirements.txt
echo GEMINI_API_KEY=your_key > .env                  # free key from aistudio.google.com
uvicorn app.main:app --port 7860
```

Live: https://filingdiff.vercel.app (Vercel serverless; analysis runs synchronously there).
Tests (offline, no API key needed): `python -m unittest discover tests`

Open http://localhost:7860. API: `POST /api/analyze {"ticker":"NVDA"}`, `GET /api/jobs/{id}`, `GET /api/report/{ticker}`.

Environment variables: `GEMINI_API_KEY` (required), `GEMINI_MODELS` (comma-separated fallback chain),
`SEC_USER_AGENT`, `LLM_CONCURRENCY`, `LLM_BATCH_SIZE`, `MAX_CANDIDATES_RISK`, `MAX_CANDIDATES_MDA`.

## Limitations

- Compares 10-K to 10-K (Risk Factors and MD&A). Tables are skipped; 10-Q comparison is a next step.
- Severity is the model's judgment; quotes are verified, interpretations are not.
- Not investment advice.

## Third-party components (credits)

- [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) (public data)
- [Google Gemini API](https://ai.google.dev/) via the `google-genai` SDK
- [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), [Pydantic](https://docs.pydantic.dev/)
- [HTTPX](https://www.python-httpx.org/), [Beautiful Soup 4](https://www.crummy.com/software/BeautifulSoup/), [lxml](https://lxml.de/)
- [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz), [NumPy](https://numpy.org/), [python-dotenv](https://github.com/theskumar/python-dotenv)
- AI coding assistance was used during development.

License: MIT
