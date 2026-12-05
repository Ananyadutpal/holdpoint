"""Regex scans for exclusions and conditions. They don't decide anything. They make sure the fine print
reaches the model, and they flag sentences the model skipped."""
from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from .models import Document
from .textnorm import key, sentences

EXCLUSION_RE = re.compile(
    r"\b(exclud\w*|not\s+included|not\s+part\s+of|by\s+others|furnished\s+by\s+(?:the\s+)?(?:owner|others)|"
    r"n\.?i\.?c\.?|not\s+in\s+contract|no\s+allowance|owner\s+to\s+(?:provide|furnish)|"
    r"(?:is|are)\s+not\s+(?:provided|supplied|offered|covered)|optional|on\s+a\s+time[- ]and[- ]materials?)\b",
    re.I,
)
CONDITION_RES: dict[str, re.Pattern] = {
    "validity": re.compile(r"\b(valid(?:ity)?|firm\s+for|good\s+for|expires?|acceptance\s+within)\b", re.I),
    "payment": re.compile(r"\b(payment|net\s?\d{2}|progress\s+billing|retention|deposit|with\s+order)\b", re.I),
    "escalation": re.compile(r"\b(escalat\w*|price\s+adjust\w*|subject\s+to\s+(?:change|increase)|surcharge|tariff)\b", re.I),
    "freight": re.compile(r"\b(freight|f\.?o\.?b\.?|dap|ddp|exw|ex[- ]works|incoterms?|shipping|delivered|curbside)\b", re.I),
    "lead_time": re.compile(r"\b(lead\s*time|weeks?\s+(?:aro|after)|aro\b|ship(?:ment)?\s+in|delivery\s+in)\b", re.I),
    "warranty": re.compile(r"\b(warrant\w*|guarantee)\b", re.I),
    "liquidated_damages": re.compile(r"\b(liquidated\s+damages|ld'?s|consequential)\b", re.I),
    "taxes": re.compile(r"\b(tax(?:es)?|gst|vat|duties)\b", re.I),
    "bonds": re.compile(r"\b(bond|bonding|letter\s+of\s+credit)\b", re.I),
}


@dataclass
class Flag:
    doc_id: str
    page: int
    kind: str  # "exclusion" or a condition type
    text: str


def page_label(doc: Document, n: int) -> str:
    pg = doc.page(n)
    if pg and pg.label and doc.kind in ("xlsx", "csv"):
        return pg.label
    return str(n)


def scan(doc: Document) -> list[Flag]:
    flags: list[Flag] = []
    for pg in doc.pages:
        if pg.source_mode == "needs_transcription":
            continue
        for s in sentences(pg.text):
            if len(s) > 400:
                s = s[:400]
            if EXCLUSION_RE.search(s):
                flags.append(Flag(doc.id, pg.n, "exclusion", s))
                continue
            for k, rx in CONDITION_RES.items():
                if rx.search(s):
                    flags.append(Flag(doc.id, pg.n, k, s))
                    break
    return flags


def hints_text(flags: list[Flag], limit: int = 40) -> str:
    rows = [f"- [{f.kind}] doc={f.doc_id} page={f.page}: {f.text[:220]}" for f in flags[:limit]]
    more = f"\n(+{len(flags) - limit} more not shown)" if len(flags) > limit else ""
    return "\n".join(rows) + more if rows else "(none found)"


_STOP = set("the and for of to in on at a an by with from per or all any shall be is are as each one main site field".split())


def topic_words(name: str) -> list[str]:
    return [w for w in key(name).split() if len(w) > 2 and w not in _STOP]


def mentions(name: str, text: str) -> float:
    """How strongly a text mentions a scope item (0-100). Used for absence checks and mapping."""
    words = topic_words(name)
    if not words:
        return 0.0
    tk = key(text)
    hits = sum(1 for w in words if re.search(rf"\b{re.escape(w[:max(4, len(w) - 3)])}", tk))
    frac = hits / len(words)
    return max(100.0 * frac, float(fuzz.token_set_ratio(" ".join(words), tk)) if len(tk) < 300 else 0.0)
