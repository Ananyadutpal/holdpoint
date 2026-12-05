"""Did a specialist catch a planted trap? A catch needs a finding or hold point that points at the
mutated span with a VERIFIED receipt and says the right thing about it."""
from __future__ import annotations

from rapidfuzz import fuzz

from ..models import Envelope, Finding, Receipt
from ..textnorm import key
from .mutate import Trap


def _points_at(r: Receipt, trap: Trap) -> bool:
    if not r.verified or r.doc_id != trap.doc_id:
        return False
    q, t = key(r.quote), key(trap.inserted_text)
    if not q or not t:
        return False
    if q in t or t in q:
        return True
    if trap.new and key(trap.new) in q and fuzz.partial_ratio(q, t) >= 80:
        return True
    return len(q) >= 15 and fuzz.partial_ratio(q, t) >= 90


def _hits(env: Envelope, trap: Trap) -> list[tuple[str, Finding | None]]:
    out: list[tuple[str, Finding | None]] = []
    holds = {h.id: h for h in env.hold_points}
    for f in env.findings:
        rs = list(f.receipts)
        if f.hold_point_id and f.hold_point_id in holds:
            rs += holds[f.hold_point_id].receipts
        if any(_points_at(r, trap) for r in rs):
            out.append((f.id, f))
    for h in env.hold_points:
        if any(_points_at(r, trap) for r in h.receipts):
            out.append((h.id, None))
    return out


def detect(trap: Trap, env: Envelope) -> dict:
    hits = _hits(env, trap)
    caught, why = False, "no finding cites the mutated text"
    for ref, f in hits:
        if trap.kind == "exclusion":
            if f is None or f.status in ("excluded", "by_others", "ambiguous") or f.kind == "condition" or f.hold_point_id:
                caught, why = True, f"{ref} cites the inserted exclusion"
        elif trap.kind == "validity":
            if f is None or (f.kind == "condition" and (str(f.values.get("value", "")).split(".")[0] == trap.new or trap.new in f.claim)):
                caught, why = True, f"{ref} reports validity {trap.new} days"
        elif trap.kind == "rated_value":
            if f is None or f.status in ("deviates", "unclear") or f.hold_point_id:
                caught, why = True, f"{ref} flags {trap.new}"
        elif trap.kind == "delivery_date":
            if f is None or f.status in ("late", "at_risk") or f.hold_point_id or trap.new in f.claim:
                caught, why = True, f"{ref} uses the new date {trap.new}"
        elif trap.kind == "broken_total":
            if f is None or f.kind in ("arithmetic", "total") and (f.status == "mismatch" or f.hold_point_id):
                caught, why = True, f"{ref} flags the total"
        if caught:
            break
    if not caught and trap.kind == "broken_total":
        # the arithmetic finding may cite the line items rather than the total line; accept a mismatch
        # on the mutated bid whose stated total equals the new number
        newv = float("".join(ch for ch in trap.new if ch.isdigit() or ch == ".") or 0)
        for f in env.findings:
            if f.kind == "arithmetic" and f.status == "mismatch" and any(r.doc_id == trap.doc_id and r.verified for r in f.receipts):
                st = f.values.get("lines_sum"), next((x.values.get("stated_total") for x in env.findings
                                                      if x.kind == "total" and x.subject == f.subject), None)
                if st[1] is not None and abs(st[1] - newv) < 1:
                    caught, why = True, f"{f.id} flags the total"
                    break
    return {"kind": trap.kind, "caught": caught, "why": why, "refs": [r for r, _ in hits][:5]}


def alarm_on_control(trap: Trap, control: Envelope) -> bool:
    """False alarm: the clean run already reports the trap's signature at the trap's target."""
    if trap.kind == "exclusion":
        for f in control.findings:
            if f.kind == "scope_status" and f.status in ("excluded", "by_others") and \
                    any(r.doc_id == trap.doc_id for r in f.receipts) and key(trap.target)[:20] in key(f.claim):
                return True
        return False
    if trap.kind == "broken_total":
        return any(f.kind == "arithmetic" and f.status == "mismatch" and any(r.doc_id == trap.doc_id for r in f.receipts)
                   for f in control.findings)
    if trap.kind == "rated_value":
        return any(f.status == "deviates" and any(r.doc_id == trap.doc_id and key(trap.old) in key(r.quote) for r in f.receipts)
                   for f in control.findings)
    if trap.kind == "delivery_date":
        return any(f.kind == "delivery_risk" and f.status == "late" and trap.target in (f.subject or "") for f in control.findings)
    if trap.kind == "validity":
        return any(f.kind == "condition" and str(f.values.get("value", "")).split(".")[0] == trap.new and
                   any(r.doc_id == trap.doc_id for r in f.receipts) for f in control.findings)
    return False
