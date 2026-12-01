"""FastAPI entry point: JSON API + static single-page UI."""
from __future__ import annotations

import re

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, pipeline

app = FastAPI(title="FilingDiff", version="1.0")
STATIC = config.ROOT / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class AnalyzeRequest(BaseModel):
    ticker: str
    refresh: bool = False


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "models": config.GEMINI_MODELS, "llm_key_configured": bool(config.GEMINI_API_KEY)}


@app.get("/api/reports")
def reports():
    return {"reports": pipeline.list_cached(), "demo_tickers": config.DEMO_TICKERS}


@app.get("/api/report/{ticker}")
def report(ticker: str):
    r = pipeline.cached_report(ticker)
    if not r:
        raise HTTPException(404, "No cached report; POST /api/analyze to run the agents")
    return r


@app.post("/api/analyze")
def analyze(req: AnalyzeRequest):
    t = req.ticker.upper().strip()
    if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t):
        raise HTTPException(400, "Invalid ticker")
    if not req.refresh:
        cached = pipeline.cached_report(t)
        if cached:
            return {"cached": True, "report": cached}
    if config.SERVERLESS:
        # No background threads on serverless: run the agents inside the request.
        from .trace import Trace
        try:
            return {"cached": False, "report": pipeline.run(t, {"trace": Trace()})}
        except Exception as e:
            raise HTTPException(500, f"{type(e).__name__}: {e}"[:300])
    running = [j for j in pipeline.JOBS.values() if j["status"] == "running"]
    if len(running) >= 3:
        raise HTTPException(429, "Too many analyses running, try again in a minute")
    return {"cached": False, "job_id": pipeline.start_job(t)}


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    v = pipeline.job_view(job_id)
    if not v:
        raise HTTPException(404, "Unknown job")
    return v
