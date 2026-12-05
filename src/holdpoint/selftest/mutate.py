"""Deterministic text mutations ("traps") applied to ingested Documents.

Each mutation returns the mutated copy plus a Trap describing exactly what changed and where,
so a detector can check whether a specialist pointed at the mutated span with a verified receipt.
Nothing here knows about any particular sample; targets are chosen by pattern and seed.
"""
from __future__ import annotations

import random
import re
from datetime import timedelta

from dateutil import parser as dparser
from pydantic import BaseModel

from ..models import Document
from ..textnorm import poss

MONEY = re.compile(r"\$?\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\$\d{4,}(?:\.\d{2})?|\b\d{5,}\b")


class Trap(BaseModel):
    kind: str  # exclusion | validity | rated_value | delivery_date | broken_total
    doc_id: str
    page_or_row: str
    old: str = ""
    new: str = ""
    inserted_text: str = ""
    target: str = ""  # scope id / requirement hint / PO id the trap is about
    description: str = ""


def insert_exclusion(doc: Document, item: str, seed: int = 0, page_n: int | None = None) -> tuple[Document, Trap]:
    """Insert a one-line exclusion for `item` on a page of the bid, at a line boundary."""
    rnd = random.Random(seed)
    d = doc.model_copy(deep=True)
    pages = [p for p in d.pages if p.source_mode != "needs_transcription" and p.text.strip()]
    pg = next((p for p in pages if p.n == page_n), None) or rnd.choice(pages)
    templates = [
        "Note: {item} is excluded from this proposal and shall be provided by others.",
        "Clarification: our price does not include {item}.",
        "{Item} is not included in this offer.",
    ]
    item_l = item[0].lower() + item[1:] if item else item
    sentence = rnd.choice(templates).format(item=item_l, Item=item[:1].upper() + item[1:])
    lines = pg.text.split("\n")
    at = rnd.randint(max(1, len(lines) // 2), len(lines)) if len(lines) > 1 else len(lines)
    if d.kind in ("xlsx", "csv"):
        tag = f"{pg.label or 'csv'}!R9999"
        lines.insert(at, f"{tag}: {sentence}")
        loc = tag
        t = d.table(pg.label or "csv")
        if t:
            t.rows.append([sentence])
            t.row_numbers.append(9999)
    else:
        lines.insert(at, sentence)
        loc = str(pg.n)
    pg.text = "\n".join(lines)
    return d, Trap(kind="exclusion", doc_id=d.id, page_or_row=loc, inserted_text=sentence, target=item,
                   description=f"Inserted “{sentence}” into {d.filename} {('p.' + loc) if loc.isdigit() else loc}.")


VALIDITY = re.compile(r"(?i)(valid(?:ity)?|firm|good)\b[^.\n]{0,60}?\b(\d{1,3})\s*(calendar\s+)?days")


def change_validity(doc: Document, seed: int = 0) -> tuple[Document, Trap] | None:
    d = doc.model_copy(deep=True)
    for pg in d.pages:
        m = VALIDITY.search(pg.text)
        if not m:
            continue
        old = int(m.group(2))
        new = 15 if old > 20 else old + 45
        start, end = m.span(2)
        pg.text = pg.text[:start] + str(new) + pg.text[end:]
        _sync_tables(d, str(old), str(new), m.group(0))
        line = pg.text[max(0, pg.text.rfind("\n", 0, start) + 1): (pg.text.find("\n", start) if pg.text.find("\n", start) > 0 else len(pg.text))]
        return d, Trap(kind="validity", doc_id=d.id, page_or_row=_loc(d, pg.n, line), old=str(old), new=str(new),
                       inserted_text=line.strip(), description=f"Changed validity {old} -> {new} days in {d.filename}.")
    return None


RATED = re.compile(r"\b(\d{2,3})\s*kA\b")


def change_rated_value(doc: Document, seed: int = 0) -> tuple[Document, Trap] | None:
    """Lower the first kA rating found (e.g. 65 kA -> 42 kA)."""
    d = doc.model_copy(deep=True)
    for pg in d.pages:
        m = RATED.search(pg.text)
        if not m:
            continue
        old = int(m.group(1))
        new = max(10, int(round(old * 0.65)))
        start, end = m.span(1)
        pg.text = pg.text[:start] + str(new) + pg.text[end:]
        line_start = pg.text.rfind("\n", 0, start) + 1
        line_end = pg.text.find("\n", start)
        line = pg.text[line_start: line_end if line_end > 0 else len(pg.text)]
        return d, Trap(kind="rated_value", doc_id=d.id, page_or_row=str(pg.n), old=f"{old} kA", new=f"{new} kA",
                       inserted_text=line.strip(), description=f"Changed a rating {old} kA -> {new} kA in {d.filename} p.{pg.n}.")
    return None


def swap_delivery_date(doc: Document, seed: int = 0, days: int = 35) -> tuple[Document, Trap] | None:
    """Push one promised date in a tabular commitment log later by `days`."""
    rnd = random.Random(seed)
    d = doc.model_copy(deep=True)
    for t in d.tables:
        hdr = [h.lower() for h in t.header]
        cols = [i for i, h in enumerate(hdr) if re.search(r"promis|ship|deliver|eta|due", h)]
        if not cols:
            continue
        idxs = [i for i, r in enumerate(t.rows) if cols[0] < len(r) and _is_date(r[cols[0]])]
        if not idxs:
            continue
        ri = rnd.choice(idxs)
        old = t.rows[ri][cols[0]]
        newd = dparser.parse(old) + timedelta(days=days)
        new = newd.strftime("%Y-%m-%d")
        t.rows[ri][cols[0]] = new
        rn = t.row_numbers[ri]
        for pg in d.pages:
            tag = f"{t.name}!R{rn}: "
            lines = pg.text.split("\n")
            for li, ln in enumerate(lines):
                if ln.startswith(tag):
                    lines[li] = ln.replace(old, new, 1)
            pg.text = "\n".join(lines)
        target = t.rows[ri][0]
        return d, Trap(kind="delivery_date", doc_id=d.id, page_or_row=f"{t.name}!R{rn}", old=old, new=new,
                       inserted_text=" | ".join(t.rows[ri]), target=target,
                       description=f"Pushed {poss(target)} promised date {old} -> {new} in {d.filename}.")
    return None


def break_total(doc: Document, seed: int = 0, delta: float = 12000) -> tuple[Document, Trap] | None:
    """Change the amount on the line that states the total, so the lines no longer add up."""
    d = doc.model_copy(deep=True)
    # tabular: a row whose text cell says total
    for t in d.tables:
        for ri, row in enumerate(t.rows):
            if any(re.search(r"(?i)\btotal\b", c) for c in row) and not any(re.search(r"(?i)sub-?total", c) for c in row):
                for ci in range(len(row) - 1, -1, -1):
                    v = _num(row[ci])
                    if v and v > 1000:
                        new = _fmt_like(row[ci], v + delta)
                        old = row[ci]
                        row[ci] = new
                        rn = t.row_numbers[ri]
                        for pg in d.pages:
                            pg.text = "\n".join(ln.replace(old, new, 1) if ln.startswith(f"{t.name}!R{rn}: ") else ln
                                                for ln in pg.text.split("\n"))
                        return d, Trap(kind="broken_total", doc_id=d.id, page_or_row=f"{t.name}!R{rn}", old=old, new=new,
                                       inserted_text=" | ".join(row),
                                       description=f"Changed the stated total {old} -> {new} in {d.filename}.")
    for pg in d.pages:
        lines = pg.text.split("\n")
        for li, ln in enumerate(lines):
            if re.search(r"(?i)\btotal\b", ln) and not re.search(r"(?i)sub-?total", ln):
                cand = ln if MONEY.search(ln) else (lines[li + 1] if li + 1 < len(lines) and MONEY.search(lines[li + 1]) else None)
                if not cand:
                    continue
                m = list(MONEY.finditer(cand))[-1]
                v = _num(m.group(0))
                if not v or v < 1000:
                    continue
                new = _fmt_like(m.group(0), v + delta)
                tgt = li if cand is ln else li + 1
                lines[tgt] = cand[: m.start()] + new + cand[m.end():]
                pg.text = "\n".join(lines)
                return d, Trap(kind="broken_total", doc_id=d.id, page_or_row=str(pg.n), old=m.group(0), new=new,
                               inserted_text=lines[tgt].strip(), description=f"Changed the stated total {m.group(0)} -> {new} in {d.filename} p.{pg.n}.")
    return None


# ------------------------------------------------------------------ helpers
def _num(s: str) -> float | None:
    try:
        return float(re.sub(r"[^\d.]", "", s))
    except ValueError:
        return None


def _fmt_like(old: str, v: float) -> str:
    if "," in old:
        s = f"{v:,.2f}" if "." in old else f"{v:,.0f}"
    else:
        s = f"{v:.2f}" if "." in old else f"{v:.0f}"
    return ("$" if old.strip().startswith("$") else "") + s


def _is_date(s: str) -> bool:
    if not re.search(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}", s or ""):
        return False
    try:
        dparser.parse(s)
        return True
    except (ValueError, OverflowError):
        return False


def _sync_tables(d: Document, old: str, new: str, context: str) -> None:
    for t in d.tables:
        for row in t.rows:
            for i, c in enumerate(row):
                if context[:12] in c or (old in c and re.search(r"(?i)valid|firm", c)):
                    row[i] = c.replace(old, new, 1)


def _loc(d: Document, n: int, line: str) -> str:
    m = re.match(r"^([^!\s]+!R\d+):", line.strip())
    return m.group(1) if m else str(n)
