"""Verifier agent: deterministic grounding checks on every Analyst finding.

A finding survives only if
  1. its change_id refers to a real diff candidate,
  2. its evidence quote appears verbatim (whitespace and quote-style normalized) in the cited side
     of that change, and is at least 6 words long,
  3. its category is consistent with the diff evidence (e.g. REMOVED_RISK must cite removed text),
  4. it is flagged material and not BOILERPLATE.
Everything dropped is counted by reason so the UI can show how much was filtered.
"""
from __future__ import annotations

import re
from collections import Counter

from .differ import Change


def _n(s: str) -> str:
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    return re.sub(r"\s+", " ", s).strip().strip('."\' ').lower()


def verify(findings: list[dict], changes: dict[str, Change]) -> tuple[list[dict], dict]:
    kept: list[dict] = []
    dropped: Counter = Counter()
    seen: set[str] = set()
    for f in findings:
        cid = f.get("change_id", "")
        c = changes.get(cid)
        if c is None:
            dropped["unknown change id"] += 1
            continue
        if cid in seen:
            dropped["duplicate"] += 1
            continue
        if not f.get("material") or f.get("category") == "BOILERPLATE":
            dropped["immaterial (analyst)"] += 1
            continue
        side = (f.get("evidence_side") or "new").lower()
        quote = _n(f.get("evidence_quote", ""))
        hay_new, hay_old = _n(c.new), _n(c.old)
        if len(quote.split()) < 6:
            dropped["quote too short"] += 1
            continue
        if side == "new" and quote in hay_new:
            pass
        elif side == "old" and quote in hay_old:
            pass
        elif quote in hay_new:
            side = "new"
        elif quote in hay_old:
            side = "old"
        else:
            dropped["quote not found verbatim (hallucination guard)"] += 1
            continue
        cat = f.get("category")
        if cat == "REMOVED_RISK" and c.kind != "removed" and side != "old":
            dropped["category contradicts diff"] += 1
            continue
        if cat == "NEW_RISK" and c.kind == "removed":
            dropped["category contradicts diff"] += 1
            continue
        if c.kind == "modified" and side == "new":
            # For edited paragraphs the quote must touch inserted words, not only unchanged text.
            inserted = " ".join(t for op, t in c.diff_ops if op == "+")
            ins_words = {w for w in _n(inserted).split() if len(w) > 3}
            if ins_words and not {w for w in quote.split() if len(w) > 3} & ins_words:
                dropped["quote cites unchanged text"] += 1
                continue
        seen.add(cid)
        sev = max(1, min(5, int(f.get("severity") or 1)))
        kept.append({
            **f,
            "severity": sev,
            "evidence_side": side,
            "section": c.section,
            "kind": c.kind,
            "old": c.old,
            "new": c.new,
            "diff_ops": c.diff_ops,
            "verified": True,
        })
    kept.sort(key=lambda x: (-x["severity"], x["section"] != "risk_factors"))
    return kept, {"checked": len(findings), "kept": len(kept), "dropped": sum(dropped.values()),
                  "dropped_by_reason": dict(dropped)}
