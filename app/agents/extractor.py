"""Section extractor agent: turns an EDGAR inline-XBRL HTML filing into clean paragraphs and isolates
Item 1A (Risk Factors) and Item 7 (MD&A).

Filings repeat the item headings in the table of contents, so for each item we try every heading
occurrence and keep the one that yields the longest section before the next item heading.
"""
from __future__ import annotations

import re
import unicodedata

import warnings

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

BLOCK_TAGS = ["p", "div", "li", "td", "h1", "h2", "h3", "h4", "h5", "h6"]
NESTED_BLOCKS = ["p", "div", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6"]

SECTIONS = {
    "risk_factors": (re.compile(r"^item\s*1a\b", re.I), re.compile(r"^item\s*(1b|1c|2)\b", re.I)),
    "mdna": (re.compile(r"^item\s*7\b(?!\s*a)", re.I), re.compile(r"^item\s*(7a|8)\b", re.I)),
}


def clean(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2014", "-").replace("\u2013", "-").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def html_to_blocks(html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style", "ix:header"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display:\s*none", re.I)):
        tag.decompose()
    blocks: list[str] = []
    for el in soup.find_all(BLOCK_TAGS):
        if el.find(NESTED_BLOCKS):
            continue  # only leaf blocks; parents would duplicate their children's text
        if el.find_parent("table") and el.name != "td":
            continue
        txt = clean(el.get_text(""))
        if not txt:
            continue
        if el.name == "td":
            # Keep table cells only when they hold an item heading (some filers put headings in tables).
            if not re.match(r"^item\s*\d", txt, re.I) or len(txt) > 120:
                continue
        blocks.append(txt)
    # Merge "Item 1A." + "Risk Factors" headings split across two blocks.
    merged: list[str] = []
    for b in blocks:
        if merged and re.fullmatch(r"item\s*\d+[a-c]?\.?", merged[-1], re.I) and len(b) < 120:
            merged[-1] = merged[-1] + " " + b
        else:
            merged.append(b)
    return merged


def extract_section(blocks: list[str], name: str) -> list[str]:
    start_re, end_re = SECTIONS[name]
    best: list[str] = []
    for i, b in enumerate(blocks):
        if len(b) > 200 or not start_re.match(b):
            continue
        j = i + 1
        while j < len(blocks) and not (len(blocks[j]) <= 200 and end_re.match(blocks[j])):
            j += 1
        sec = blocks[i + 1:j]
        if sum(map(len, sec)) > sum(map(len, best)):
            best = sec
    return best


def paragraphs(section: list[str], min_len: int = 40) -> list[str]:
    out: list[str] = []
    for b in section:
        if re.fullmatch(r"(table of contents|page \d+|\d+|[ivx]+)", b, re.I):
            continue  # page furniture between page breaks
        # A block starting in lower case continues the previous paragraph across a page break.
        if out and b[:1].islower() and not out[-1].endswith((".", ":", ";")):
            out[-1] = out[-1] + " " + b
            continue
        out.append(b)
    return [p for p in out if len(p) >= min_len]


def extract(html: str) -> dict[str, list[str]]:
    blocks = html_to_blocks(html)
    return {name: paragraphs(extract_section(blocks, name)) for name in SECTIONS}
