"""Verifier (deterministic tool): evidence checks on every Analyst finding.

A finding survives only if
  1. its change_id refers to a real diff candidate (and is not a duplicate),
  2. the Analyst marked it material and not BOILERPLATE,
  3. its evidence quote (>= 6 words) is found as a contiguous run of words in the cited side of
     that change (case, whitespace, curly quotes and edge punctuation normalized),
  4. for edited paragraphs, the matched span itself overlaps the changed words on that side:
     inserted words for a NEW-side quote, deleted words for an OLD-side quote. A quote of
     unchanged text is rejected even if some other part of the paragraph changed,
  5. its category agrees with the diff (a REMOVED_RISK must cite removed or deleted text,
     a NEW_RISK must cite added or inserted text).
The quote shown to the user is the exact span recovered from the filing text, not the model's
string. Dropped findings are kept with their reason so the UI can show an audit list.
This checks the evidence, not the interpretation; the Checker agent reviews the takeaway.
"""
from __future__ import annotations

from collections import Counter

from .differ import Change

_PUNCT = ".,;:()[]\"'\u201c\u201d\u2018\u2019*-\u2014\u2013"


def _tok(w: str) -> str:
    w = w.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return w.strip(_PUNCT).lower()


def side_tokens(c: Change, side: str) -> list[tuple[str, bool, str]]:
    """(normalized word, is_changed, original word) for one side of a change."""
    if c.kind == "added":
        return [(_tok(w), True, w) for w in c.new.split()] if side == "new" else []
    if c.kind == "removed":
        return [(_tok(w), True, w) for w in c.old.split()] if side == "old" else []
    out: list[tuple[str, bool, str]] = []
    for op, t in c.diff_ops:
        if op == "=" or (op == "+" and side == "new") or (op == "-" and side == "old"):
            out += [(_tok(w), op != "=", w) for w in t.split()]
    return out


def find_span(tokens: list[tuple[str, bool, str]], quote: str) -> tuple[int, int] | None:
    q = [t for t in (_tok(w) for w in quote.split()) if t]
    if not q:
        return None
    # Tokens that are pure punctuation normalize to "" in both lists; skip them when matching.
    idx = [i for i, (w, _, _) in enumerate(tokens) if w]
    flat = [tokens[i][0] for i in idx]
    n = len(q)
    for s in range(0, len(flat) - n + 1):
        if flat[s:s + n] == q:
            return idx[s], idx[s + n - 1] + 1
    return None


def _check_quote(c: Change, side: str, quote: str) -> tuple[str | None, str, tuple[int, int] | None]:
    """Returns (error, side_used, span). Tries the cited side first, then the other side."""
    for s in (side, "old" if side == "new" else "new"):
        toks = side_tokens(c, s)
        span = find_span(toks, quote)
        if span:
            if c.kind == "modified" and not any(ch for _, ch, _ in toks[span[0]:span[1]]):
                return "quote cites unchanged text", s, span
            return None, s, span
    return "quote not found verbatim (hallucination guard)", side, None


def verify(findings: list[dict], changes: dict[str, Change]) -> tuple[list[dict], dict]:
    kept: list[dict] = []
    dropped_items: list[dict] = []
    dropped: Counter = Counter()
    side_corrected = 0
    seen: set[str] = set()

    def drop(f: dict, reason: str) -> None:
        dropped[reason] += 1
        dropped_items.append({"change_id": f.get("change_id"), "headline": f.get("headline", ""),
                              "category": f.get("category"), "reason": reason,
                              "quote": (f.get("evidence_quote") or "")[:300]})

    for f in findings:
        cid = f.get("change_id", "")
        c = changes.get(cid)
        if c is None:
            drop(f, "unknown change id")
            continue
        if cid in seen:
            drop(f, "duplicate")
            continue
        if not f.get("material") or f.get("category") == "BOILERPLATE":
            dropped["immaterial (analyst)"] += 1  # routine; counted but not listed one by one
            continue
        quote = f.get("evidence_quote") or ""
        if len([w for w in quote.split() if _tok(w)]) < 6:
            drop(f, "quote too short")
            continue
        cited = (f.get("evidence_side") or "new").lower()
        cited = cited if cited in ("new", "old") else "new"
        err, side, span = _check_quote(c, cited, quote)
        if err:
            drop(f, err)
            continue
        if side != cited:
            side_corrected += 1
        cat = f.get("category")
        if cat == "REMOVED_RISK" and side != "old":
            drop(f, "category contradicts diff")
            continue
        if cat == "NEW_RISK" and side != "new":
            drop(f, "category contradicts diff")
            continue
        toks = side_tokens(c, side)
        literal = " ".join(w for _, _, w in toks[span[0]:span[1]])
        before = ""
        oq = f.get("old_quote") or ""
        if c.kind == "modified" and len(oq.split()) >= 6:
            oerr, oside, ospan = _check_quote(c, "old", oq)
            if not oerr and oside == "old":
                before = " ".join(w for _, _, w in side_tokens(c, "old")[ospan[0]:ospan[1]])
        try:
            sev = max(1, min(5, int(f.get("severity") or 1)))
        except (TypeError, ValueError):
            sev = 1
        seen.add(cid)
        kept.append({
            **f,
            "severity": sev,
            "evidence_quote": literal,
            "evidence_side": side,
            "old_quote": before,
            "section": c.section,
            "kind": c.kind,
            "flags": c.flags,
            "old": c.old,
            "new": c.new,
            "diff_ops": c.diff_ops,
            "verified": True,
        })
    kept.sort(key=lambda x: (-x["severity"], x["section"] != "risk_factors"))
    return kept, {"checked": len(findings), "kept": len(kept), "dropped": sum(dropped.values()),
                  "dropped_by_reason": dict(dropped), "side_corrected": side_corrected,
                  "dropped_items": dropped_items}
