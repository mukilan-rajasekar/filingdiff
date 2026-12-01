"""BASELINE (original sprint version, kept unchanged for the planted-recall benchmark). Diff agent: aligns paragraphs year over year and surfaces added, removed and materially changed text.

Alignment uses a full similarity matrix (rapidfuzz.process.cdist) over normalized text, so a
paragraph that moved position still matches. Year references are masked before matching so a
"fiscal 2025" -> "fiscal 2026" roll-forward does not register as a change. In MD&A all numbers are
masked, because period-over-period figures always change and are not language changes.
Candidates are ranked by size of the language change plus an investor keyword boost and capped
to keep the LLM budget bounded.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz, process

MATCH_SAME = 96      # >= this score: unchanged
MATCH_MODIFIED = 62  # between this and MATCH_SAME: modified; below: no match (added/removed)

KEYWORDS = re.compile(
    r"\b(tariff|export control|china|sanction|litigation|investigation|material weakness|going concern|"
    r"restructur|impairment|layoff|guidance|outlook|demand|supply|shortage|capacity|customer concentration|"
    r"artificial intelligence|\bai\b|regulat|antitrust|cyber|breach|default|covenant|liquidity|recall|"
    r"competition|price|margin|inflation|interest rate|war|conflict|geopolit|government|subsid|"
    r"debt|dividend|repurchase|acquisition|divest|data center|energy|labor|union|strike)\w*",
    re.I,
)


@dataclass
class Change:
    id: str
    section: str          # risk_factors | mdna
    kind: str             # added | removed | modified
    old: str = ""
    new: str = ""
    similarity: float = 0.0
    words_changed: int = 0
    score: float = 0.0
    diff_ops: list[tuple[str, str]] = field(default_factory=list)  # (op, text) op in = - +


def _norm(s: str, mask_numbers: bool) -> str:
    s = s.lower()
    s = re.sub(r"\b(19|20)\d{2}\b", "Y", s)
    if mask_numbers:
        s = re.sub(r"\$?\d[\d,.]*%?", "N", s)
    return re.sub(r"\s+", " ", s).strip()


def word_diff(old: str, new: str) -> tuple[list[tuple[str, str]], int]:
    a, b = old.split(), new.split()
    ops: list[tuple[str, str]] = []
    changed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            ops.append(("=", " ".join(a[i1:i2])))
        else:
            if i2 > i1:
                ops.append(("-", " ".join(a[i1:i2])))
                changed += i2 - i1
            if j2 > j1:
                ops.append(("+", " ".join(b[j1:j2])))
                changed += j2 - j1
    return ops, changed


def diff_section(old: list[str], new: list[str], section: str) -> tuple[list[Change], dict]:
    mask = section == "mdna"
    on = [_norm(p, mask) for p in old]
    nn = [_norm(p, mask) for p in new]
    changes: list[Change] = []
    stats = {"old_paragraphs": len(old), "new_paragraphs": len(new), "unchanged": 0,
             "modified": 0, "added": 0, "removed": 0}
    if not old or not new:
        return changes, stats
    sim = process.cdist(nn, on, scorer=fuzz.ratio, workers=-1)  # rows: new, cols: old
    used_old: set[int] = set()
    # Greedy one-to-one assignment, best pairs first.
    pairs = sorted(((sim[i, j], i, j) for i in range(len(nn)) for j in [int(np.argmax(sim[i]))]), reverse=True)
    best_for_new: dict[int, tuple[int, float]] = {}
    for s, i, j in pairs:
        if s >= MATCH_MODIFIED and j not in used_old:
            best_for_new[i] = (j, s)
            used_old.add(j)
    # Second chance for new paragraphs whose best old match was taken.
    for i in range(len(nn)):
        if i in best_for_new:
            continue
        row = sim[i].copy()
        for j in used_old:
            row[j] = -1
        j = int(np.argmax(row))
        if row[j] >= MATCH_MODIFIED:
            best_for_new[i] = (j, float(row[j]))
            used_old.add(j)

    n = 0
    for i, p in enumerate(new):
        if i in best_for_new:
            j, s = best_for_new[i]
            if s >= MATCH_SAME or nn[i] == on[j]:
                stats["unchanged"] += 1
                continue
            ops, changed = word_diff(old[j], p)
            if mask:
                # Ignore edits that only touch numbers in MD&A.
                _, changed_masked = word_diff(on[j], nn[i])
                changed = changed_masked
            if changed < 4:
                stats["unchanged"] += 1
                continue
            stats["modified"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "modified", old[j], p, round(float(s), 1), changed, 0, ops))
        else:
            stats["added"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "added", "", p, 0, len(p.split())))
    for j, p in enumerate(old):
        if j not in used_old:
            stats["removed"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "removed", p, "", 0, len(p.split())))

    for c in changes:
        text = c.new or c.old
        kw = len(set(m.group(0).lower() for m in KEYWORDS.finditer(text)))
        base = c.words_changed * (0.8 if c.kind == "removed" else 1.0)
        c.score = round(min(base, 200) * (1 + 0.15 * min(kw, 6)), 1)
    changes.sort(key=lambda c: c.score, reverse=True)
    return changes, stats
