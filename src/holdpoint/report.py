"""Plain-text report of an envelope, in the voice of a dry estimator."""
from __future__ import annotations

from .models import Envelope


def status_counts(env: Envelope) -> dict:
    """Receipts, skeptic and hold counts. A chain counts its steps' findings: its own are hand-offs with no receipts."""
    findings = list(env.findings)
    if env.specialist == "chain":
        from .run import load_envelope

        for rid in env.upstream:
            try:
                findings += load_envelope(rid).findings
            except FileNotFoundError:
                pass
    recs = [r for f in findings for r in f.receipts]
    return {"receipts_verified": sum(r.verified for r in recs), "receipts": len(recs),
            "skeptic_ran": any(f.skeptic != "not_run" for f in findings),
            "skeptic_objected": sum(f.skeptic in ("objects", "objection_unproven") for f in findings),
            "skeptic_upheld": sum(f.skeptic == "objects" for f in findings),
            "open_holds": len(env.open_holds())}


def status_line(env: Envelope) -> str:
    c = status_counts(env)
    rec = f"Receipts {c['receipts_verified']}/{c['receipts']} verified." if c["receipts"] else "Receipts: none."
    sk = ("Skeptic: off." if not c["skeptic_ran"] else "Skeptic: no objections." if not c["skeptic_objected"]
          else f"Skeptic objected to {c['skeptic_objected']}, upheld {c['skeptic_upheld']}.")
    n = c["open_holds"]
    return f"{rec} {sk} {n} hold point{'s' if n != 1 else ''} open."


def text_report(env: Envelope) -> str:
    m = env.metrics
    lines = [f"{env.specialist.upper()}  run {env.run_id}  [{env.status}]", status_line(env), ""]
    res = env.result
    if env.specialist == "bid_leveler" and res.get("recommendation"):
        rec = res["recommendation"]
        if rec["status"] in ("recommended", "chosen_by_human"):
            lines.append(f"AWARD: {rec['vendor']} ({rec['status'].replace('_', ' ')})")
        else:
            lines.append("AWARD: held. " + " ".join(rec.get("reasons", [])[:3]))
        for r in rec.get("ranking", []):
            lo, hi = r["leveled_low"], r["leveled_high"]
            rng = f"${lo:,.0f}" if lo == hi else f"${lo:,.0f}-${hi:,.0f}"
            lines.append(f"  {r['rank']}. {r['vendor']:<34} {rng:>22}  unpriced gaps: {len(r['unpriced_gaps'])}")
        lines.append("")
    if res.get("summary"):
        lines.append("  " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in res["summary"].items()))
        lines.append("")
    shown = [f for f in env.findings if f.hold_point_id or f.kind in ("recommendation", "arithmetic", "delivery_risk")
             or f.status in ("excluded", "by_others", "deviates", "missing", "mismatch", "at_risk", "late")]
    for f in shown[:40]:
        src = ""
        if f.receipts:
            r = f.receipts[0]
            src = f"  [{r.doc_id} {'p.' + r.page_or_row if '!' not in r.page_or_row else r.page_or_row}{'' if r.verified else ' UNVERIFIED'}]"
        lines.append(f"- {f.claim}{src}  ({f.confidence:.2f})")
    if env.open_holds():
        lines += ["", "HOLD POINTS"]
        for h in env.open_holds():
            lines.append(f"  {h.id} {h.reason_code}: {h.question_for_human}")
            lines.append(f"      -> holdpoint resolve {env.run_id} {h.id} \"{h.options[0] if h.options else 'Accept as read'}\"")
    if env.skipped:
        lines += ["", "NOT READ"] + [f"  {s}" for s in env.skipped]
    if env.outputs:
        lines += ["", "FILES"] + [f"  {k}: {v}" for k, v in env.outputs.items()]
    lines += ["", f"Models: {', '.join(m.models) or 'none'} | calls {m.calls} (+{m.cache_hits} cached, {m.retries} retries, "
                  f"{m.failovers} failovers) | tokens {m.tokens_in:,} in / {m.tokens_out:,} out | {m.seconds:.1f}s | "
                  f"paid ${m.cost_usd:.2f} | list-price reference ${m.list_price_reference_usd:.4f} (not paid)"]
    return "\n".join(lines)
