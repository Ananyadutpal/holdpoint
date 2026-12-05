"""Receipt verifier. No LLM. Re-opens the source and checks the quote is really there."""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from .config import trust
from .models import Document, Receipt
from .textnorm import key, numbers, trim_words

_ROW = re.compile(r"^\s*(?:(?P<sheet>[^!]+)!)?\s*R(?:ow)?\s*(?P<row>\d+)\s*$", re.I)
_PAGE = re.compile(r"^\s*(?:p(?:age)?\.?\s*)?(?P<page>\d+)\s*$", re.I)
_FUZZY_MIN_CHARS = 20


def match_score(quote: str, text: str) -> float:
    """0-100. Exact (normalised) substring = 100. Fuzzy only for quotes of 20+ chars,
    and every number in the quote must appear in the matched span."""
    qk, tk = key(quote), key(text)
    if not qk or not tk:
        return 0.0
    if qk in tk:
        return 100.0
    if len(qk) < _FUZZY_MIN_CHARS:
        return 0.0
    al = fuzz.partial_ratio_alignment(qk, tk)
    score = float(al.score)
    span = tk[max(0, al.dest_start - 5) : al.dest_end + 5]
    span_nums = set(numbers(span))
    if any(n not in span_nums for n in numbers(qk)):
        score = min(score, 80.0)  # a changed number is never a match
    return score


def _num_eq(v: float, cell_key: str) -> bool:
    try:
        return abs(float(cell_key.replace("$", "").replace("%", "")) - v) < 0.005
    except ValueError:
        return False


def _row_score(quote: str, cells: list[str]) -> float:
    parts = [p for p in (x.strip() for x in quote.split("|")) if p]
    if not parts:
        return 0.0
    cell_keys = [key(c) for c in cells]
    joined = " ".join(cell_keys)
    hit = 0
    for part in parts:
        pk = key(part)
        if not pk:
            hit += 1
            continue
        if any(pk == ck or (len(pk) >= 4 and pk in ck) for ck in cell_keys) or (len(pk) >= 4 and pk in joined):
            hit += 1
            continue
        try:  # numeric equality: "589750" vs "589750.0"
            pv = float(pk.replace("$", "").replace("%", "").replace(" ", ""))
            if any(_num_eq(pv, ck) for ck in cell_keys):
                hit += 1
                continue
        except ValueError:
            pass
        if len(pk) >= _FUZZY_MIN_CHARS and max((fuzz.partial_ratio(pk, ck) for ck in cell_keys), default=0) >= trust("receipt_min_score"):
            if not any(n not in set(numbers(joined)) for n in numbers(pk)):
                hit += 1
    return 100.0 * hit / len(parts)


def verify(r: Receipt, docs: dict[str, Document]) -> Receipt:
    """Return a copy of the receipt with verified / match_score / corrected location set."""
    out = r.model_copy()
    out.quote = out.quote.strip().strip('"').strip()
    min_score = trust("receipt_min_score")
    doc = docs.get(out.doc_id) or next((d for d in docs.values() if d.filename == out.doc_id), None)
    if doc is None:
        out.verified, out.match_score, out.note = False, 0.0, f"unknown document '{out.doc_id}'"
        return out
    out.doc_id = doc.id

    m_row = _ROW.match(out.page_or_row or "")
    if (m_row or "|" in out.quote) and doc.tables:
        res = _verify_row(out, doc, m_row)
        if res.verified:
            res.quote = trim_words(res.quote)
            return res
    m_page = _PAGE.match(out.page_or_row or "")
    cited = int(m_page.group("page")) if m_page else None
    best_page, best = None, 0.0
    if cited is not None and doc.page(cited):
        best, best_page = match_score(out.quote, doc.page(cited).text), cited
    if best < min_score:
        for pg in doc.pages:
            if pg.n == cited:
                continue
            s = match_score(out.quote, pg.text)
            if s > best:
                best, best_page = s, pg.n
    out.match_score = round(best, 1)
    if best >= min_score and best_page is not None:
        out.verified = True
        if cited != best_page:
            out.note = f"page corrected from {out.page_or_row or '?'} to {best_page}"
        out.page_or_row = str(best_page)
        out.quote = trim_words(out.quote)
    else:
        out.verified = False
        out.note = f"quote not found in {doc.filename} (best match {best:.0f}/100)"
    return out


def _verify_row(r: Receipt, doc: Document, m) -> Receipt:
    out = r.model_copy()
    sheet = (m.group("sheet") if m else None) or (doc.tables[0].name if len(doc.tables) == 1 else None)
    row_n = int(m.group("row")) if m else None
    tables = [doc.table(sheet)] if sheet and doc.table(sheet) else doc.tables
    best, best_loc = 0.0, None
    for t in tables:
        if row_n is not None:
            cells = t.row_by_number(row_n)
            if cells is not None:
                s = _row_score(out.quote, cells)
                if s > best:
                    best, best_loc = s, (t.name, row_n)
        if best < 100:
            for rn, cells in zip(t.row_numbers, t.rows):
                s = _row_score(out.quote, cells)
                if s > best:
                    best, best_loc = s, (t.name, rn)
    out.match_score = round(best, 1)
    if best >= 100 and best_loc:
        new = f"{best_loc[0]}!R{best_loc[1]}"
        if r.page_or_row and key(r.page_or_row) != key(new):
            out.note = f"row corrected from {r.page_or_row} to {new}"
        out.page_or_row = new
        out.verified = True
    else:
        out.verified = False
        out.note = f"cell values not found in the cited row (best {best:.0f}/100)"
    return out


def verify_all(receipts: list[Receipt], docs: dict[str, Document]) -> list[Receipt]:
    return [verify(r, docs) for r in receipts]


def page_text_for(r: Receipt, docs: dict[str, Document]) -> tuple[int | None, str]:
    """The page (or sheet page) a receipt points at, for the source viewer."""
    doc = docs.get(r.doc_id)
    if not doc:
        return None, ""
    m_row = _ROW.match(r.page_or_row or "")
    if m_row:
        sheet = m_row.group("sheet")
        for pg in doc.pages:
            if sheet is None or (pg.label or "").lower() == sheet.lower():
                return pg.n, pg.text
    m_page = _PAGE.match(r.page_or_row or "")
    if m_page and doc.page(int(m_page.group("page"))):
        pg = doc.page(int(m_page.group("page")))
        return pg.n, pg.text
    return (doc.pages[0].n, doc.pages[0].text) if doc.pages else (None, "")
