"""The chain: Bid Leveler -> Compliance on the chosen vendor's submittal -> Delivery Risk -> Award Memo.
Each step is its own run (own envelope, own holds). The chain envelope aggregates them and routes
hold-point answers back to the run that asked."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..ingest import ingest
from ..models import Envelope, Finding, HoldPoint, LevelerRequest, Metrics
from ..run import Holds, Run, load_envelope, now_iso
from ..scan import mentions

SPECIALIST = "chain"


def _sub_id(chain_id: str, prefix: str, n: int = 0) -> str:
    return f"{prefix}-{chain_id.split('-', 1)[1]}" + (f"-{n}" if n else "")


def _exists(run_id: str | None) -> Envelope | None:
    if not run_id:
        return None
    try:
        return load_envelope(run_id)
    except (FileNotFoundError, OSError):
        return None


def _merge_metrics(envs: list[Envelope]) -> Metrics:
    m = Metrics()
    for e in envs:
        x = e.metrics
        for k in ("seconds", "calls", "cache_hits", "retries", "failovers", "tokens_in", "tokens_out", "cost_usd",
                  "list_price_reference_usd", "rate_limit_waits_s"):
            setattr(m, k, round(getattr(m, k) + (getattr(x, k) or 0), 6))
        m.models = sorted(set(m.models) | set(x.models))
        m.list_price_reference_note = x.list_price_reference_note or m.list_price_reference_note
    return m


def _load_chain_file(path: str | Path) -> tuple[dict, Path]:
    p = Path(path)
    f = p / "chain.json" if p.is_dir() else p
    return json.loads(f.read_text(encoding="utf-8")), f.parent.resolve()


def _pick_submittals(paths: list[str], vendor: str | None) -> tuple[list[str], bool]:
    """Submittals that name the vendor (filename or text). Falls back to all of them, flagged."""
    if not vendor or len(paths) <= 1:
        ok = True
        if vendor and paths:
            d = ingest(paths[0], "probe")
            ok = mentions(vendor, Path(paths[0]).stem.replace("_", " ")) >= 80 or mentions(vendor, d.text) >= 80
        return paths, ok
    hits = []
    for p in paths:
        d = ingest(p, "probe")
        if mentions(vendor, Path(p).stem.replace("_", " ")) >= 80 or mentions(vendor, d.text) >= 80:
            hits.append(p)
    return (hits, True) if hits else (paths, False)


def _commitment(lev: Envelope, comp: Envelope | None, lreq: LevelerRequest) -> dict | None:
    rec = lev.result.get("recommendation", {}) or {}
    vendor, lt = rec.get("vendor"), rec.get("lead_time")
    if not vendor or not lt:
        return None
    lo, hi = float(lt["low"]), float(lt["high"])
    status, note = "", "Lead time counted from the as-of date, i.e. award and release today (assumption, not data)."
    if comp is not None and comp.status != "failed":
        s = comp.result.get("summary", {})
        dev, mis = s.get("deviates", 0), s.get("missing", 0)
        if dev or mis:
            status = f"Revise & resubmit (compliance check: {dev} deviation(s), {mis} missing)"
        else:
            status = "No exceptions found by compliance check"
    return {"key": f"award-{rec.get('bid_id') or 'top'}", "item": f"{lreq.package or 'Awarded package'} ({vendor}, proposed award)",
            "vendor": vendor, "lead_time_weeks": lo, "kind": "ship", "need_by_date": lreq.need_by_date,
            "submittal_status": status, "extra_days": [0, (hi - lo) * 7], "note": note,
            "receipts": (lt.get("receipts") or [])[:2]}


def _drive(state: dict, run: Run, provider: str | None, allow_llm: bool) -> Envelope:
    from .compliance import check_compliance
    from .delivery import assess_delivery_risk, recompute as delivery_recompute
    from .leveler import level_bids, request_from_path

    data, base = state["chain"], Path(state["base"])
    steps = state.setdefault("steps", {})
    skipped: list[str] = []
    chain_holds = Holds(SPECIALIST, run.load_state("resolutions") or {})

    # 1. leveler
    lreq, lbase = request_from_path(base / data.get("leveler_manifest", "manifest.json"))
    lev = _exists(steps.get("leveler"))
    if (lev is None or lev.status == "failed") and allow_llm:
        n = state.setdefault("attempts", {}).get("leveler", 0)
        steps["leveler"] = _sub_id(run.run_id, "bid", n)
        state["attempts"]["leveler"] = n + 1
        run.step("bid leveler", 1, 4)
        lev = level_bids(req=lreq, base=lbase, run_id=steps["leveler"], provider=provider)
    run.save_state("chain_state", state)
    rec = lev.result.get("recommendation", {}) if lev else {}
    vendor = rec.get("vendor")
    findings: list[Finding] = []
    findings.append(Finding(id="F-step-leveler", specialist=SPECIALIST, kind="handoff", subject="bid_leveler",
                            claim=(f"Bid Leveler: {rec.get('status', 'no result')}" + (f", {vendor}" if vendor else "") +
                                   (" (provisional: award is on hold)" if rec.get("status") == "held" and vendor else "") + "."),
                            status=lev.status if lev else "failed", values={"run_id": lev.run_id if lev else None}))
    for f in (lev.findings if lev else []):
        if f.kind == "recommendation":
            findings.append(f.model_copy(update={"specialist": "bid_leveler"}))

    # 2. compliance on the chosen vendor's submittal
    comp = None
    subs = [str((base / s).resolve()) for s in data.get("submittal_docs", [])]
    if vendor and subs:
        picked, named = _pick_submittals(subs, vendor)
        comp = _exists(steps.get("compliance"))
        stale = comp is not None and (comp.result.get("vendor") or "") != vendor
        if (comp is None or stale or comp.status == "failed") and allow_llm:
            n = state.setdefault("attempts", {}).get("compliance", 0)
            steps["compliance"] = _sub_id(run.run_id, "com", n)
            state["attempts"]["compliance"] = n + 1
            run.step("compliance", 2, 4)
            spec = [str((lbase / s).resolve()) if not Path(s).is_absolute() else s for s in lreq.spec_or_rfp_docs]
            comp = check_compliance(spec, picked, vendor=vendor, run_id=steps["compliance"], provider=provider,
                                    upstream_run_id=lev.run_id)
        elif stale:
            skipped.append(f"The award moved to {vendor}; the compliance check is still for {comp.result.get('vendor')}. "
                           f"Run `holdpoint resume {run.run_id}` to check {vendor}'s submittal.")
        if not named:
            h = chain_holds.open("chain:submittal-vendor", "disagreement",
                                 f"None of the submittals we were given name {vendor}, the bidder we'd award to. Is this the right submittal?",
                                 options=["Yes, it is theirs", "No, get the right submittal (keep held)"], blocking=["F-step-compliance"])
            findings.append(Finding(id="F-disagree-submittal", specialist=SPECIALIST, kind="disagreement", subject=vendor,
                                    claim=f"Submittal(s) checked don't mention {vendor}.", status="disagreement",
                                    hold_point_id=h.id))
        cs = comp.result.get("summary", {}) if comp else {}
        findings.append(Finding(id="F-step-compliance", specialist=SPECIALIST, kind="handoff", subject="compliance",
                                claim=(f"Compliance on {vendor}'s submittal: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in cs.items()) + ".")
                                if comp else "Compliance not run.", status=comp.status if comp else "failed",
                                values={"run_id": comp.run_id if comp else None, "resubmittal_needed": bool(comp and comp.result.get("resubmittal_needed"))}))
    else:
        skipped.append("Compliance skipped: " + ("no submittal given." if vendor else "no bidder to check yet."))

    # 3. delivery risk, with the proposed award added as a commitment
    dl = None
    if data.get("schedule_file") and data.get("po_file"):
        extra = [c for c in [_commitment(lev, comp, lreq)] if c] if lev else []
        as_of = data.get("as_of_date") or lreq.as_of_date or date.today().isoformat()
        dl = _exists(steps.get("delivery"))
        if dl is not None and dl.status != "failed":
            r = Run("delivery_risk", steps["delivery"])
            st = r.load_state("delivery_state")
            if st is not None and st["request"].get("extra_commitments") != extra:
                st["request"]["extra_commitments"] = extra
                r.save_state("delivery_state", st)
                dl = delivery_recompute(steps["delivery"])
        elif allow_llm:
            run.step("delivery risk", 3, 4)
            steps["delivery"] = _sub_id(run.run_id, "del")
            dl = assess_delivery_risk(str((base / data["schedule_file"]).resolve()), str((base / data["po_file"]).resolve()), as_of,
                                      run_id=steps["delivery"], provider=provider, extra_commitments=extra,
                                      upstream_run_id=lev.run_id if lev else None)
        if dl:
            s = dl.result.get("summary", {})
            mine = next((f for f in dl.findings if f.kind == "delivery_risk" and f.subject.startswith("award-")), None)
            findings.append(Finding(id="F-step-delivery", specialist=SPECIALIST, kind="handoff", subject="delivery_risk",
                                    claim=f"Delivery Risk: {s.get('items', 0)} items, {s.get('late', 0)} late, {s.get('at_risk', 0)} at risk."
                                          + (f" Proposed award: {mine.claim}" if mine else ""),
                                    status=dl.status, values={"run_id": dl.run_id}, receipts=mine.receipts if mine else []))
    else:
        skipped.append("Delivery Risk skipped: no schedule or PO log in chain.json.")
    run.save_state("chain_state", state)

    # 4. award memo
    subs_envs = [e for e in (lev, comp, dl) if e]
    outputs: dict[str, str] = {}
    if lev:
        from ..outputs import award_memo

        md, html_page = award_memo(lev, comp, dl, metrics=_merge_metrics(subs_envs))
        for k, name, txt in (("award_memo_md", "award_memo.md", md), ("award_memo_html", "award_memo.html", html_page)):
            run.output_path(name).write_text(txt, encoding="utf-8")
            outputs[k] = run.rel_output(name)
        outputs.update({k: v for k, v in lev.outputs.items() if not k.startswith("award_memo")})

    # aggregate holds; remember which run each came from so answers can be routed back
    hold_map: dict[str, list[str]] = {}
    holds: list[HoldPoint] = []
    seen = set()
    for e in subs_envs:
        for h in e.hold_points:
            hold_map.setdefault(h.id, []).append(e.run_id)
            if h.id not in seen:
                seen.add(h.id)
                holds.append(h)
    holds += chain_holds.all()
    state["hold_map"] = hold_map
    run.save_state("chain_state", state)

    open_n = sum(h.status == "open" for h in holds)
    if rec.get("status") in ("recommended", "chosen_by_human"):
        head = f"Award to {vendor}" + (" (chosen by a human)" if rec["status"] == "chosen_by_human" else "")
    elif vendor:
        head = f"Hold the award. Provisional: {vendor}"
    else:
        head = "No award yet"
    head += f". {open_n} hold point{'s' if open_n != 1 else ''} to clear before you sign." if open_n else ". Nothing open."
    env = Envelope(run_id=run.run_id, specialist=SPECIALIST, created_at=state.get("created_at") or now_iso(),
                   inputs=[i for e in subs_envs for i in e.inputs], findings=findings, hold_points=holds,
                   skipped=skipped + [f"{e.specialist}: {s}" for e in subs_envs for s in e.skipped],
                   result={"headline": head, "vendor": vendor, "recommendation_status": rec.get("status"),
                           "steps": [{"specialist": e.specialist, "run_id": e.run_id, "status": e.status,
                                      "open_holds": len(e.open_holds())} for e in subs_envs],
                           "award_memo": outputs.get("award_memo_html")},
                   outputs=outputs, upstream=[e.run_id for e in subs_envs], metrics=_merge_metrics(subs_envs))
    env.status = "failed" if not lev or lev.status == "failed" else ("partial" if any(e.status != "complete" for e in subs_envs) or skipped else "complete")
    return env


def run_chain(path: str | Path, provider: str | None = None, run_id: str | None = None) -> Envelope:
    data, base = _load_chain_file(path)
    run = Run(SPECIALIST, run_id, request={"path": str(Path(path).resolve()), "chain": data, "base": str(base)})
    state = run.load_state("chain_state") or {"chain": data, "base": str(base), "steps": {}, "created_at": now_iso()}
    run.save_state("chain_state", state)
    env = _drive(state, run, provider, allow_llm=True)
    m = env.metrics
    out = run.finish(env)
    out.metrics = m  # sub-runs did the work; keep their sum, not the chain wrapper's own clock
    (run.dir / "envelope.json").write_text(out.model_dump_json(indent=1), encoding="utf-8")
    return out


def recompute(run_id: str) -> Envelope:
    """Route new answers to the runs that asked, then rebuild the chain without new model calls."""
    from . import resolve_hold

    run = Run(SPECIALIST, run_id)
    state = run.load_state("chain_state")
    res = run.load_state("resolutions") or {}
    routed = state.setdefault("routed", {})
    for hid, r in res.items():
        if routed.get(hid) == r.get("at"):
            continue
        for sub in state.get("hold_map", {}).get(hid, []):
            resolve_hold(sub, hid, r["choice"], r.get("resolved_by", "human"), r.get("note"))
        routed[hid] = r.get("at")
    run.save_state("chain_state", state)
    env = _drive(state, run, None, allow_llm=False)
    (run.dir / "envelope.json").write_text(env.model_dump_json(indent=1), encoding="utf-8")
    run.audit("recomputed", open_holds=len(env.open_holds()))
    return env
