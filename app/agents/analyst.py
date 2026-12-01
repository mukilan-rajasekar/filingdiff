"""Analyst agent: classifies each diff candidate with Gemini using a strict JSON response schema.

Candidates are sent in small batches, in parallel (bounded concurrency). Each finding must carry a
verbatim evidence quote, which the Verifier agent later checks against the filing text.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from typing import Callable

from pydantic import BaseModel, Field

from .. import config, llm
from .differ import Change


class Category(str, Enum):
    NEW_RISK = "NEW_RISK"
    REMOVED_RISK = "REMOVED_RISK"
    ESCALATED = "ESCALATED"
    SOFTENED = "SOFTENED"
    GUIDANCE_CHANGE = "GUIDANCE_CHANGE"
    BUSINESS_UPDATE = "BUSINESS_UPDATE"
    BOILERPLATE = "BOILERPLATE"


class Finding(BaseModel):
    change_id: str
    material: bool = Field(description="True only if an investor would care. False for rewording, renumbering, date roll-forwards or boilerplate.")
    category: Category
    severity: int = Field(description="1 (minor) to 5 (thesis-changing)")
    headline: str = Field(description="At most 12 words, plain English, no hype")
    takeaway: str = Field(description="One sentence: what changed and why an investor should care")
    evidence_quote: str = Field(description="8-40 consecutive words copied EXACTLY, character for character, from the NEW text (or from the OLD text when the change is a removal)")
    evidence_side: str = Field(description="'new' or 'old'")


class Batch(BaseModel):
    findings: list[Finding]


SYSTEM = (
    "You are a sell-side equity analyst comparing two consecutive annual reports (10-K) of the same company. "
    "For each change you receive, decide whether it is material to an investor and classify it. "
    "ESCALATED = existing risk described as more severe, more likely, or already happening. "
    "SOFTENED = risk language weakened or hedged. NEW_RISK = a risk not discussed before. "
    "REMOVED_RISK = a risk dropped. GUIDANCE_CHANGE = outlook, targets, capital return or spending plans changed. "
    "BUSINESS_UPDATE = factual business change (products, customers, segments, legal outcomes). "
    "BOILERPLATE = immaterial edit. Be skeptical: most edits are immaterial. "
    "The evidence_quote must be copied verbatim from the provided text; never paraphrase it, never join two separate passages. "
    "Return exactly one finding per change_id."
)


def _fmt(c: Change, limit: int = 1400) -> str:
    sec = "Risk Factors" if c.section == "risk_factors" else "MD&A"
    if c.kind == "added":
        body = f"NEW text (paragraph added this year):\n{c.new[:limit]}"
    elif c.kind == "removed":
        body = f"OLD text (paragraph removed this year):\n{c.old[:limit]}"
    else:
        marked = " ".join(t if op == "=" else (f"[-{t}-]" if op == "-" else f"{{+{t}+}}") for op, t in c.diff_ops)
        body = (f"Word diff ([-deleted-] {{+inserted+}}):\n{marked[:limit]}\n\n"
                f"NEW text:\n{c.new[:limit]}")
    return f"### change_id: {c.id} | section: {sec} | type: {c.kind}\n{body}"


def analyze(company: str, changes: list[Change], log: Callable[[str], None]) -> tuple[list[dict], dict]:
    size = config.LLM_BATCH_SIZE
    batches = [changes[i:i + size] for i in range(0, len(changes), size)]
    stats = {"batches": len(batches), "failed_batches": 0, "models": {}}

    def run(batch: list[Change]) -> list[dict]:
        prompt = f"Company: {company}\n\n" + "\n\n".join(_fmt(c) for c in batch)
        try:
            data, model = llm.generate_json(prompt, Batch, SYSTEM, max_tokens=900 * len(batch), log=log)
        except Exception as e:
            stats["failed_batches"] += 1
            log(f"batch {batch[0].id}..{batch[-1].id} failed: {str(e)[:120]}")
            return []
        stats["models"][model] = stats["models"].get(model, 0) + 1
        log(f"batch {batch[0].id}..{batch[-1].id}: {len(data.get('findings', []))} findings via {model}")
        return data.get("findings", [])

    out: list[dict] = []
    with ThreadPoolExecutor(max_workers=config.LLM_CONCURRENCY) as ex:
        for res in ex.map(run, batches):
            out.extend(res)
    for f in out:  # enums -> plain strings for JSON
        if hasattr(f.get("category"), "value"):
            f["category"] = f["category"].value
    return out, stats
