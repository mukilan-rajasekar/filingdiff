"""Differ (deterministic tool): aligns paragraphs year over year and surfaces added, removed and
changed text, including small edits that carry a lot of signal.

Alignment uses a full similarity matrix (rapidfuzz.process.cdist) over normalized text, so a
paragraph that moved position still matches. Similarity is only used to decide which paragraphs
correspond; it is never used to decide that a paragraph is unchanged. A paragraph counts as
unchanged only when its normalized text is identical (years masked, so "fiscal 2025" -> "fiscal
2026" roll-forwards do not count).

For every corresponding pair the word-level diff is inspected, and three high-signal triggers
promote an edit even when only one to three words changed:
  * modal / negation / probability / distress words inside the changed spans
    ("may" -> "will", "not" removed, "unlikely" -> "probable", "going concern", "foreclosed" ...)
  * changed numbers inside a forward-looking sentence (guidance, targets, planned spending)
  * a year that moved by more than a normal one-year roll-forward (a deadline or maturity slip)
In MD&A, plain period-over-period figures ("revenue was $X") are not counted as language changes.

Candidates are ranked by changed words (not paragraph length), investor keywords inside the
changed spans, and the triggers above. The orchestrator then takes the top candidates per section
under a fixed budget, handing unused slots from one section to the other.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz, process

MATCH_MODIFIED = 62  # >= this similarity: same paragraph (possibly edited); below: added/removed

KEYWORDS = re.compile(
    r"\b(tariff|export control|china|sanction|litigation|investigation|material weakness|going concern|"
    r"restructur|impairment|layoff|guidance|outlook|demand|supply|shortage|capacity|customer concentration|"
    r"artificial intelligence|\bai\b|regulat|antitrust|cyber|breach|default|covenant|liquidity|recall|"
    r"competition|price|margin|inflation|interest rate|war|conflict|geopolit|government|subsid|"
    r"debt|dividend|repurchase|acquisition|divest|data center|energy|labor|union|strike|justice|subpoena|"
    r"lawsuit|class action|whistleblower|fine|penalt|settlement|downgrade|rating)\w*",
    re.I,
)

# Words whose appearance or disappearance flips the meaning of a disclosure: negation, certainty
# (may -> will), probability (remote -> probable) and distress terms. Only small edits (<= 12 changed
# words) can be flagged by these, because size-based ranking already surfaces large edits.
SIGNAL_WORDS = re.compile(
    r"^(not|no|never|none|nor|cannot|unable|longer|will|would|must|shall|may|might|could|likely|unlikely|"
    r"probable|probably|possible|remote|already|foreclosed|prohibit\w*|banned|terminat\w*|suspend\w*|"
    r"default\w*|breach\w*|doubt|concern|weakness|weaknesses|restat\w*|delist\w*|insolven\w*|bankrupt\w*)$",
    re.I,
)
SMALL_EDIT_WORDS = 12
# Red-flag terms: when one of these appears in new or inserted text and was absent from the prior
# paragraph, the edit is promoted regardless of size.
RED_FLAGS = re.compile(
    r"\b(investigation|subpoena|department of justice|securities and exchange commission inquiry|wells notice|"
    r"going concern|substantial doubt|material weakness|restatement|restate|default|bankruptcy|insolven\w*|"
    r"delist\w*|class action|indictment|consent decree|export ban|foreclosed)\b",
    re.I,
)
FORWARD = re.compile(r"\b(expect|anticipate|plan|intend|guidance|outlook|target|forecast|project|"
                     r"will|commit|budget)\w*", re.I)
NUM = re.compile(r"\$?\d[\d,.]*%?")
YEAR = re.compile(r"\b(19|20)\d{2}\b")
WORD = re.compile(r"[\w$%.,'-]+")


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
    flags: list[str] = field(default_factory=list)  # signal | numeric_guidance | date_shift | red_flag


def _norm(s: str, mask_numbers: bool = False) -> str:
    s = s.lower()
    s = YEAR.sub("Y", s)
    if mask_numbers:
        s = NUM.sub("N", s)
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


def _clean(w: str) -> str:
    return w.strip(".,;:()\"'\u201c\u201d\u2019").lower()


def _sentences_with(text: str, needles: set[str]) -> list[str]:
    out = []
    for s in re.split(r"(?<=[.;:])\s+", text):
        if any(n in s for n in needles):
            out.append(s)
    return out


def signal_flags(old: str, new: str, ops: list[tuple[str, str]]) -> list[str]:
    """High-signal triggers computed on the changed spans only."""
    flags: list[str] = []
    removed = " ".join(t for op, t in ops if op == "-")
    added = " ".join(t for op, t in ops if op == "+")
    changed_words = [_clean(w) for w in (removed + " " + added).split()]
    lang_words = [w for w in changed_words if w and not YEAR.fullmatch(w)]
    if len(lang_words) <= SMALL_EDIT_WORDS and any(SIGNAL_WORDS.match(w) for w in lang_words):
        flags.append("signal")
    # Changed numbers inside forward-looking sentences (guidance, targets, planned spending).
    nums_new = {m.group(0).rstrip(".,") for m in NUM.finditer(added) if not YEAR.fullmatch(m.group(0).rstrip(".,"))}
    nums_old = {m.group(0).rstrip(".,") for m in NUM.finditer(removed) if not YEAR.fullmatch(m.group(0).rstrip(".,"))}
    if nums_new and nums_new != nums_old:
        if any(FORWARD.search(s) for s in _sentences_with(new, nums_new)):
            flags.append("numeric_guidance")
    # A red-flag legal or distress term that the prior paragraph did not contain.
    new_terms = {m.group(0).lower() for m in RED_FLAGS.finditer(added)}
    if new_terms - {m.group(0).lower() for m in RED_FLAGS.finditer(old)}:
        flags.append("red_flag")
    # A year that moved by something other than a routine one-year roll-forward.
    y_old = sorted(int(y.group(0)) for y in YEAR.finditer(removed))
    y_new = sorted(int(y.group(0)) for y in YEAR.finditer(added))
    if y_old and y_new and any(abs(b - a) >= 2 for a, b in zip(y_old, y_new)):
        flags.append("date_shift")
    return flags


def _changed_text(c: Change) -> str:
    if c.kind != "modified":
        return c.new or c.old
    return " ".join(t for op, t in c.diff_ops if op in "+-")


def score_change(c: Change) -> float:
    text = _changed_text(c)
    kw = len(set(m.group(0).lower() for m in KEYWORDS.finditer(text)))
    # Size of the language change (capped so one long boilerplate addition cannot dominate), scaled by
    # investor keywords inside the changed words; triggered small edits get a fixed priority because
    # size-based ranking can never surface a one-word "may" -> "will".
    base = min(c.words_changed, 80) * (0.8 if c.kind == "removed" else 1.0)
    bonus = 120 * sum(f in c.flags for f in ("signal", "numeric_guidance", "date_shift", "red_flag"))
    return round(base * (1 + 0.35 * min(kw, 6)) + bonus, 1)


def diff_section(old: list[str], new: list[str], section: str) -> tuple[list[Change], dict]:
    mdna = section == "mdna"
    on = [_norm(p) for p in old]
    nn = [_norm(p) for p in new]
    changes: list[Change] = []
    stats = {"old_paragraphs": len(old), "new_paragraphs": len(new), "unchanged": 0,
             "modified": 0, "added": 0, "removed": 0, "flagged_small_edits": 0,
             "section_found": bool(old) and bool(new)}
    if not old or not new:
        return changes, stats
    sim = process.cdist(nn, on, scorer=fuzz.ratio, workers=1)  # rows: new, cols: old
    # Greedy one-to-one assignment over all pairs, best similarity first.
    cand = np.argwhere(sim >= MATCH_MODIFIED)
    order = sorted(((float(sim[i, j]), int(i), int(j)) for i, j in cand), reverse=True)
    best_for_new: dict[int, tuple[int, float]] = {}
    used_old: set[int] = set()
    for s, i, j in order:
        if i in best_for_new or j in used_old:
            continue
        best_for_new[i] = (j, s)
        used_old.add(j)

    n = 0
    for i, p in enumerate(new):
        if i in best_for_new:
            j, s = best_for_new[i]
            if nn[i] == on[j]:
                # Only years differ. A routine one-year roll-forward is not a change; a slip is.
                ops, _ = word_diff(old[j], p)
                if old[j] == p or "date_shift" not in signal_flags(old[j], p, ops):
                    stats["unchanged"] += 1
                    continue
            ops, changed = word_diff(old[j], p)
            if mdna:
                # Period-over-period figures always change in MD&A; count only language changes there.
                _, changed = word_diff(_norm(old[j], True), _norm(p, True))
            else:
                _, changed = word_diff(on[j], nn[i])  # ignore pure year roll-forwards
            flags = signal_flags(old[j], p, ops)
            if changed < 4 and not flags:
                stats["unchanged"] += 1
                continue
            if changed < 4:
                stats["flagged_small_edits"] += 1
            stats["modified"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "modified", old[j], p, round(s, 1),
                                  max(changed, 1), 0, ops, flags))
        else:
            stats["added"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "added", "", p, 0, len(p.split()),
                                  flags=["red_flag"] if RED_FLAGS.search(p) else []))
    for j, p in enumerate(old):
        if j not in used_old:
            stats["removed"] += 1
            n += 1
            changes.append(Change(f"{section[:2]}{n}", section, "removed", p, "", 0, len(p.split())))

    for c in changes:
        c.score = score_change(c)
    changes.sort(key=lambda c: c.score, reverse=True)
    return changes, stats


def select_candidates(by_section: dict[str, list[Change]], caps: dict[str, int]) -> list[Change]:
    """Top candidates per section under a fixed total budget; unused slots move to the other section."""
    total = sum(caps.values())
    take = {s: min(caps[s], len(by_section.get(s, []))) for s in caps}
    spare = total - sum(take.values())
    for s in sorted(caps, key=lambda s: -len(by_section.get(s, []))):
        extra = min(spare, len(by_section.get(s, [])) - take[s])
        if extra > 0:
            take[s] += extra
            spare -= extra
    out: list[Change] = []
    for s in caps:
        out.extend(by_section.get(s, [])[:take[s]])
    return out
