# FilingDiff

**What changed in the 10-K, and does it matter?** Type a ticker. FilingDiff pulls the company's two latest
annual reports from SEC EDGAR, aligns Item 1A Risk Factors and Item 7 MD&A paragraph by paragraph, has a
Gemini agent classify the most important edits, rejects any quote that is not in the changed filing text,
and has a second Gemini agent check that each takeaway is supported by the evidence.

**Live:** https://filingdiff.vercel.app · Built for the Zyrelyx Global AI Hackathon (December 1 to 7, 2026).
All code in this repository was written during the sprint.

![NVDA report](docs/nvda.png)

## Why this design

Redline tools (for example BamSEC) already show every edit between two filings; the problem is that a 10-K
pair has 50 to 600 edited paragraphs. "Chat with a PDF" tools go the other way: they summarize, but can miss
small edits and invent or misattribute quotes. FilingDiff splits the job:

* **Deterministic tools do the comparing.** Alignment, diffing and candidate selection are inspectable,
  fast (about 1 second) and testable.
* **The LLM only judges and explains** a bounded set of edits (42 per filing pair), with a strict schema.
* **Every model output is checked.** A deterministic Verifier checks the evidence; a second model checks the
  interpretation; anything dropped is listed in the UI with its reason.

## Architecture: 7 stages, 2 Gemini agents

```
ticker
  │
  ▼ 1 Fetcher    (tool)  SEC EDGAR: ticker -> CIK -> two latest original 10-Ks (10-K/A excluded, paged
  │                      history for frequent filers). Declared User-Agent, 8 req/s limiter, retries, cache.
  ▼ 2 Extractor  (tool)  Inline-XBRL HTML -> text. Finds Item 1A and Item 7 by trying every heading
  │                      occurrence (the table of contents repeats them) and keeping the longest section.
  │                      Reports SECTION_UNAVAILABLE instead of silently returning "no changes".
  ▼ 3 Differ     (tool)  One-to-one paragraph alignment (rapidfuzz similarity matrix, best pairs first).
  │                      A paragraph is unchanged only if its text is identical after masking years.
  │                      High-signal triggers promote small edits: negation / certainty / probability
  │                      words in the changed span (may -> will, "not" removed), changed numbers in
  │                      forward-looking sentences, a deadline that moved by 2+ years, newly introduced
  │                      red-flag terms (investigation, material weakness, going concern ...).
  │                      Ranks by changed words x investor keywords in the changed span; sends the top 42
  │                      (30 Risk Factors + 12 MD&A, unused slots move across sections).
  ▼ 4 Analyst    (Gemini agent)  JSON response schema (pydantic, validated on every path): category,
  │                      review priority 1-5 with a rubric, impact channel, headline, takeaway, verbatim
  │                      evidence quote (+ prior-year quote for escalations). Long paragraphs are windowed
  │                      around the edits instead of truncated. Batches of 6 in 3 threads; ids the model
  │                      skips are retried one by one; anything still missing is counted as unreviewed.
  │                      Backoff on 429/5xx, model fallback chain with circuit breaker (404 = model
  │                      disabled), run deadline, filing text treated as untrusted (prompt-injection rule).
  ▼ 5 Verifier   (tool)  The quote must be a contiguous run of words in the cited side AND the matched
  │                      span must overlap the changed words on that side (inserted for NEW, deleted for
  │                      OLD). Category must agree with the diff. The quote shown is the exact span
  │                      recovered from the filing, not the model's string.
  ▼ 6 Checker    (Gemini agent)  Sees only the OLD/NEW excerpts plus the Analyst's claims and answers
  │                      SUPPORTED / PARTIAL / UNSUPPORTED. Unsupported findings are dropped and listed;
  │                      partly supported ones are labeled and lowered one priority level.
  ▼ 7 Reporter   (tool)  Coverage numbers, audit list (dropped claims, edits not sent to the Analyst),
                         agent trace with timings and token counts. Only complete runs are cached
                         (atomic writes); incomplete runs are shown with a warning.
```

## Evaluation

### 1. Planted-edit recall of the Differ (deterministic, reproducible: `python -m eval.planted_recall`)

A finding the Differ never surfaces can't be recovered later, so the Differ's recall under the 42-candidate
budget caps the recall of the whole system. There is no public labeled set of material 10-K edits, so we
plant known edits into real filing pairs: 8 companies (NVDA, TSLA, KO, SNAP, MSFT, AAPL, JPM, PFE) x 3
random seeds, one edit of each type per pair, into paragraphs that did not otherwise change. All of the real
year-over-year edits stay in place as competition (median 136 per pair). "Baseline" is the first sprint
version of the Differ (`eval/baseline_differ_v1.py`).

| edit type | baseline: detected | baseline: sent to Analyst | current: detected | current: sent to Analyst |
|---|---:|---:|---:|---:|
| modal: "may" -> "will" (1 word) | 0/20 | 0/20 | 20/20 | 10/20 |
| negation: "not" removed (1 word) | 0/18 | 0/18 | 18/18 | 9/18 |
| guidance: capex $10B -> $18B (numbers only) | 0/18 | 0/18 | 18/18 | 6/18 |
| deadline: 2027 -> 2030 (year only) | 0/22 | 0/22 | 22/22 | 11/22 |
| new sentence: material weakness (11 words) | 17/20 | 0/20 | 20/20 | 20/20 |
| new sentence: DOJ investigation (24 words) | 21/23 | 4/23 | 23/23 | 22/23 |
| **all** | **38/121** | **4/121** | **121/121** | **78/121** |

Caveats: the edits are synthetic, and the trigger rules were written with these edit types in mind, so this
measures the fix rather than proving general recall. The remaining misses are budget misses: the planted
edit was detected but ranked below 42 real edits, many of which are also high-signal.

### 2. End-to-end runs on 9 real filing pairs (`python -m eval.live_runs`, Gemini 3.5 / 3.1 flash-lite)

| Company | Seconds | Edits found | Sent to Analyst (via triggers) | Verifier drops* | Checker: supported / partly / unsupported | Shown | Gemini tokens |
|---|---:|---:|---:|---:|---:|---:|---:|
| NVDA | 17.1 | 151 | 42 (9) | 1 | 31 / 0 / 0 | 31 | 33,115 |
| TSLA | 18.2 | 130 | 42 (6) | 0 | 31 / 0 / 0 | 31 | 48,769 |
| KO | 22.0 | 137 | 42 (17) | 0 | 17 / 1 / 0 | 18 | 49,730 |
| MSFT | 26.8 | 148 | 42 (4) | 0 | 31 / 1 / 0 | 32 | 39,893 |
| AAPL | 17.0 | 125 | 42 (9) | 1 | 30 / 0 / 0 | 30 | 43,135 |
| PFE | 27.3 | 51 | 42 (4) | 3 | 25 / 0 / 0 | 25 | 51,384 |
| JPM | 163.0 | 590 | 42 (11) | 2 | 25 / 0 / 1 | 25 | 28,336 |
| SNAP | 19.7 | 160 | 42 (20) | 0 | 28 / 0 / 0 | 28 | 54,250 |
| GOOGL | 16.5 | 241 | 42 (7) | 3 | 25 / 0 / 0 | 25 | 34,842 |

\* excluding the 122 edits the Analyst itself rated immaterial. Verifier drops: 7 quotes not found in the
filing, 2 quotes of unchanged text, 1 quote too short. Median run 19.7 s (JPM is slow because its 10-Ks are
paged deep in EDGAR history and its filing is very large); about 43k Gemini tokens per filing pair; 9/9
runs complete.

What this does not show: precision of the takeaways against human labels. The Checker is a second model's
judgment, not ground truth. A hand-labeled set and an LLM-only baseline are the next evaluation steps.

### 3. Offline tests (`python -m unittest discover tests`, 22 tests, no API key)

Includes adversarial cases from review: a negation flip, may -> will, capex guidance, a deadline slip and a
pure year roll-forward in the Differ; a quote of unchanged text that shares words with an insertion, an
unchanged OLD-side quote labeled "removed risk", literal quote recovery and a non-numeric severity in the
Verifier; and an edit near the end of a 2,000-word paragraph in the Analyst prompt builder.

## Run locally

```bash
python -m venv .venv && .venv/Scripts/activate      # or: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                                 # add a free key from aistudio.google.com
uvicorn app.main:app --port 7860                     # http://localhost:7860
python -m unittest discover tests                    # offline tests
python -m eval.planted_recall                        # Differ benchmark (downloads filings from SEC)
```

API: `POST /api/analyze {"ticker":"NVDA","refresh":false}`, `GET /api/jobs/{id}`, `GET /api/report/{ticker}`.

**Two execution modes.** Locally, a run is a background job and the UI polls `/api/jobs/{id}`, so the
agent timeline fills in live. On Vercel (serverless) there are no background threads: `/api/analyze` runs
the pipeline inside the request, writes only under `/tmp`, and returns the finished report with its full
trace. Bundled reports for the demo tickers are copied to `/tmp` at cold start.

Environment variables: `GEMINI_API_KEY` (required), `GEMINI_MODELS` (fallback chain), `GEMINI_TIMEOUT_MS`,
`RUN_DEADLINE_S`, `SEC_USER_AGENT`, `LLM_CONCURRENCY`, `LLM_BATCH_SIZE`, `MAX_CANDIDATES_RISK`,
`MAX_CANDIDATES_MDA`.

## Limitations

* Compares the two latest original 10-Ks: Risk Factors and MD&A wording plus forward-looking numbers.
  Historical figures and tables are not compared; 10-Q updates and 20-F filers are not supported yet.
* A paragraph is not a risk factor: a split or merged paragraph can show up as one added and one removed
  disclosure. A removed disclosure does not mean the risk is gone.
* Quotes are checked deterministically; takeaways and priorities are model judgments, checked by a second
  model. The categories are an analytical aid, not a legal materiality determination. Not investment advice.
* Cached demo reports are keyed by ticker and show the filing dates they cover; use "re-run" after a new
  10-K is filed.

## Third-party components (credits)

* [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) (public data)
* [Google Gemini API](https://ai.google.dev/) via the `google-genai` SDK
* [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/), [Pydantic](https://docs.pydantic.dev/),
  [HTTPX](https://www.python-httpx.org/), [Beautiful Soup 4](https://www.crummy.com/software/BeautifulSoup/),
  [lxml](https://lxml.de/), [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz), [NumPy](https://numpy.org/),
  [python-dotenv](https://github.com/theskumar/python-dotenv)
* Demo video: [ffmpeg](https://ffmpeg.org/) via `ffmpeg-static`. The current video (v3, December 11, 2026, https://www.youtube.com/watch?v=UWQTX7u2i_w) reuses the v2 footage and script, re-narrated with a free neural voice through [edge-tts](https://github.com/rany2/edge-tts) (`video_build/revoice_v3.py`); v2 used Windows built-in speech.
* AI coding assistance was used during development. Design reviews of the draft were also run with
  Gemini, ChatGPT and Meta Muse; their critiques drove the second-half changes listed above.

License: MIT
