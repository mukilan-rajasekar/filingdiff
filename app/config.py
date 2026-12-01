"""Runtime configuration. All values come from environment variables (.env locally, Space secrets in prod)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
# Ordered fallback chain: the first model that answers wins. Overloaded (503) or
# rate-limited (429) models are retried with backoff, then the next model is tried.
GEMINI_MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash"
).split(",") if m.strip()]
GEMINI_TIMEOUT_MS = int(os.environ.get("GEMINI_TIMEOUT_MS", "30000"))
LLM_CONCURRENCY = int(os.environ.get("LLM_CONCURRENCY", "3"))
LLM_BATCH_SIZE = int(os.environ.get("LLM_BATCH_SIZE", "6"))

SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "FilingDiff research mukilan.rajasekar@gmail.com")
SEC_MAX_RPS = 8  # SEC fair-access limit is 10 requests/second; stay under it.

# Serverless hosts (Vercel) only allow writes under /tmp, and cannot keep background jobs alive
# between requests, so analysis runs synchronously there.
SERVERLESS = bool(os.environ.get("VERCEL"))
BUNDLED_REPORTS = ROOT / "cache" / "reports"
CACHE_DIR = Path(os.environ.get("CACHE_DIR", "/tmp/filingdiff-cache" if SERVERLESS else ROOT / "cache"))
RAW_DIR = CACHE_DIR / "raw"
REPORT_DIR = CACHE_DIR / "reports"
for d in (RAW_DIR, REPORT_DIR):
    d.mkdir(parents=True, exist_ok=True)
if REPORT_DIR != BUNDLED_REPORTS and BUNDLED_REPORTS.exists():
    import shutil
    for p in BUNDLED_REPORTS.glob("*.json"):
        if not (REPORT_DIR / p.name).exists():
            shutil.copy(p, REPORT_DIR / p.name)

# How many diff candidates are sent to the Analyst agent (token budget control).
MAX_CANDIDATES_RISK = int(os.environ.get("MAX_CANDIDATES_RISK", "30"))
MAX_CANDIDATES_MDA = int(os.environ.get("MAX_CANDIDATES_MDA", "12"))
DEMO_TICKERS = ["NVDA", "TSLA", "KO", "SNAP"]
# Whole-run budget: batches not started before this are reported as unreviewed, not silently lost.
RUN_DEADLINE_S = float(os.environ.get("RUN_DEADLINE_S", "240"))
