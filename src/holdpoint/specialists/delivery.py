"""Delivery Risk. Python computes buffer = need-by - (promised + transit) as a range; the model maps
column headers (checked against a fuzzy matcher) and writes suggested actions, nothing else."""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from dateutil import parser as dparser
from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from ..config import trust
from ..entities import EntityGuard
from ..llm import LLMClient
from ..models import Assumption, DeliveryRequest, Document, Envelope, Finding, Receipt, Table
from ..pipeline import RECEIPT_RULES, RawReceipt, attach_resolutions, check_receipts, guard_findings, load_docs, prepare_docs
from ..run import Holds, Run, now_iso
from ..textnorm import key

SPECIALIST = "delivery_risk"

SCHEDULE_FIELDS = {
    "activity_id": ["activity id", "act id", "task id", "id", "wbs code", "activity code"],
    "activity_name": ["activity name", "activity description", "description", "task name", "task", "activity"],
    "start_date": ["start", "early start", "planned start", "start date", "es", "need by", "required on site", "ros date"],
    "finish_date": ["finish", "early finish", "planned finish", "finish date", "ef"],
    "total_float": ["total float", "tf", "float", "total slack", "tf days"],
    "critical": ["critical", "crit", "on critical path", "driving", "critical path"],
}
PO_FIELDS = {
    "po_number": ["po", "po number", "po no", "purchase order", "order no", "commitment"],
    "item": ["description", "item", "line desc", "equipment", "material", "line description"],
    "vendor": ["vendor", "supplier", "manufacturer", "subcontractor"],
    "promised_date": ["promised", "vendor promise", "promise date", "ship date", "promised ship", "delivery date", "eta", "expected delivery", "due date"],
    "submittal_status": ["submittal status", "sub status", "submittal", "approval status", "sub. status"],
    "activity_ref": ["sched ref", "activity id", "activity", "schedule activity", "linked activity", "act id"],
    "slip_history": ["prior slips", "slips", "slip history", "delays", "date changes"],
    "need_by_date": ["need by", "required on site", "ros", "required date"],
}
REQUIRED = {"schedule": ["start_date"], "po": ["item", "promised_date"]}


class FieldMap(BaseModel):
    field: str
    header: str | None = None
    confidence: float = 0.5


class MapOut(BaseModel):
    schedule: list[FieldMap] = []
    po: list[FieldMap] = []


class ActionRaw(BaseModel):
    key: str = Field(description="the item key given")
    action: str
    receipt: RawReceipt | None = None


class ActionsOut(BaseModel):
    actions: list[ActionRaw] = []


# ----------------------------------------------------------- header mapping
def header_score(header: str, synonym: str) -> float:
    """0-1. Exact = 1. A synonym that covers only part of the header scores lower, so
    'Vendor Promise (Ship)' is a better promised date than it is a vendor."""
    hk, sk = key(header), key(synonym)
    if not hk or not sk:
        return 0.0
    if hk == sk:
        return 1.0
    ht, st_ = hk.split(), set(sk.split())
    covered = sum(1 for t in ht if t in st_) / len(ht)
    return round(max(fuzz.ratio(hk, sk) / 100.0, fuzz.token_set_ratio(hk, sk) / 100.0 * (0.6 + 0.4 * covered)), 3)


def fuzzy_map(headers: list[str], fields: dict[str, list[str]]) -> dict[str, tuple[str | None, float]]:
    """Deterministic header matcher. Returns {field: (header, score 0-1)}; each header used once."""
    scores = []
    for f, syns in fields.items():
        for h in headers:
            if not key(h):
                continue
            scores.append((max(header_score(h, x) for x in syns), f, h))
    out: dict[str, tuple[str | None, float]] = {f: (None, 0.0) for f in fields}
    used: set[str] = set()
    for s, f, h in sorted(scores, reverse=True):
        if out[f][0] is None and h not in used and s >= 0.7:
            out[f] = (h, s)
            used.add(h)
    return out


def combine_maps(fuzzy: dict, llm: dict[str, FieldMap]) -> dict[str, dict]:
    out = {}
    for f, (fh, fs) in fuzzy.items():
        lm = llm.get(f)
        lh, lc = (lm.header, lm.confidence) if lm else (None, 0.0)
        if lh and fh and key(lh) == key(fh):
            out[f] = {"header": fh, "confidence": round(max(fs, lc, 0.9), 2), "basis": "model and matcher agree"}
        elif lh and fh:
            out[f] = {"header": lh if lc >= fs else fh, "confidence": round(min(0.6, max(lc, fs)), 2),
                      "basis": f"disagree: model '{lh}', matcher '{fh}'", "alternatives": [lh, fh]}
        elif lh or fh:
            h, c = (lh, lc * 0.8) if lh else (fh, 0.9 if fs >= 1.0 else fs * 0.8)
            out[f] = {"header": h, "confidence": round(c, 2), "basis": "model only" if lh else "matcher only"}
        else:
            out[f] = {"header": None, "confidence": 0.0, "basis": "not found"}
    return out


# ------------------------------------------------------------------ dates
def parse_date(s: str | None) -> date | None:
    if not s or not re.search(r"\d", str(s)):
        return None
    try:
        return dparser.parse(str(s), dayfirst=False).date()
    except (ValueError, OverflowError):
        return None


def _rng(text: str, default: tuple[float, float]) -> tuple[float, float]:
    m = re.findall(r"\d+(?:\.\d+)?", text or "")
    if not m:
        return default
    lo = float(m[0])
    return lo, float(m[1]) if len(m) > 1 else lo


def submittal_adder(status: str, cycle: Assumption) -> tuple[float, float, str]:
    s = key(status or "")
    if not s:
        return 0, cycle.high, "submittal status unknown"
    if re.search(r"\b(approved|no exceptions|nets|accepted|released)\b", s) and not re.search(r"\b(not|revise|rejected|as noted)\b", s):
        return 0, 0, ""
    if re.search(r"(revise|resubmit|rejected|r r|returned|as noted|amend)", s):
        return cycle.low, cycle.high, f"submittal is '{status}', so a resubmittal cycle is coming"
    return 0, cycle.high, f"submittal '{status}' not yet approved"


def compute_buffer(need_by: date, promised: date, promised_kind: str, transit: Assumption, sub_add: tuple[float, float],
                   slip_days: float) -> dict:
    t_lo, t_hi = (transit.low, transit.high) if promised_kind == "ship" else (0, 0)
    best = promised + timedelta(days=t_lo + sub_add[0])
    worst = promised + timedelta(days=t_hi + sub_add[1] + slip_days)
    return {"arrive_best": best.isoformat(), "arrive_worst": worst.isoformat(),
            "buffer_best": (need_by - best).days, "buffer_worst": (need_by - worst).days}


# ------------------------------------------------------------------ extract
def _table(doc: Document) -> Table | None:
    return max(doc.tables, key=lambda t: len(t.rows), default=None)


def extract(req: DeliveryRequest, run: Run, llm: LLMClient, holds: Holds, preloaded=None) -> dict:
    paths = [req.schedule_file, req.po_file]
    docs, inputs, skipped = prepare_docs(paths, run, llm, holds, {req.schedule_file: "schedule", req.po_file: "po_log"}, preloaded)
    by_path = {d.path: d for d in docs.values()}
    sd, pd = by_path[req.schedule_file], by_path[req.po_file]
    st, pt = _table(sd), _table(pd)
    maps: dict = {"schedule": {}, "po": {}}
    if st is None or pt is None:
        skipped.append("Could not find a table in " + (sd.filename if st is None else pd.filename))
    else:
        llm_maps: dict[str, dict[str, FieldMap]] = {"schedule": {}, "po": {}}
        sample = lambda t: "\n".join(" | ".join(r) for r in t.rows[:3])  # noqa: E731
        out, err = llm.json_call(
            task="map_headers", tier="fast", schema=MapOut,
            system="You map spreadsheet column headers to canonical fields. Only use headers that exist. If none fits, header=null. " + RECEIPT_RULES,
            user=(f"SCHEDULE headers: {st.header}\nsample rows:\n{sample(st)}\nCanonical schedule fields: {list(SCHEDULE_FIELDS)} "
                  f"(start_date = when the work that needs the material starts)\n\nPO LOG headers: {pt.header}\nsample rows:\n{sample(pt)}\n"
                  f"Canonical PO fields: {list(PO_FIELDS)} (promised_date = the vendor's promised ship or delivery date; "
                  f"activity_ref = the column naming the schedule activity)\nReturn one entry per canonical field with your confidence 0-1."),
        )
        if out:
            llm_maps["schedule"] = {m.field: m for m in out.schedule if m.header in st.header or m.header is None}
            llm_maps["po"] = {m.field: m for m in out.po if m.header in pt.header or m.header is None}
        else:
            skipped.append(f"Header mapping by model failed ({err}); using the fuzzy matcher only.")
        maps["schedule"] = combine_maps(fuzzy_map(st.header, SCHEDULE_FIELDS), llm_maps["schedule"])
        maps["po"] = combine_maps(fuzzy_map(pt.header, PO_FIELDS), llm_maps["po"])
    state = {"request": req.model_dump(), "maps": maps, "inputs": [i.model_dump() for i in inputs], "skipped": skipped,
             "schedule_doc": sd.id, "po_doc": pd.id, "actions": {}, "holds_extract": [h.model_dump() for h in holds.all()]}
    # first compute pass to know which items need actions; the model writes actions for the top few
    run.save_state("delivery_state", state)
    env = compute(state, run, {})
    top = [f for f in env.findings if f.kind == "delivery_risk" and f.status in ("late", "at_risk")][:6]
    if top and llm.available:
        facts = "\n".join(f"- key={f.subject}: {f.values.get('item')} from {f.values.get('vendor') or 'unknown vendor'}; need by "
                          f"{f.values.get('need_by')}; arrives {f.values.get('arrive_best')} to {f.values.get('arrive_worst')}; "
                          f"buffer {f.values.get('buffer_best')} to {f.values.get('buffer_worst')} days; "
                          f"{' '.join(f.values.get('reasons', []))} Rows: " + "; ".join(f"{r.page_or_row}: {r.quote}" for r in f.receipts[:2])
                          for f in top)
        out, err = llm.json_call(
            task="actions", tier="fast", schema=ActionsOut,
            system=("You are a project controls lead. Write one concrete next action per item (who to call, what to ask for, "
                    "what to resequence), max 30 words, using only facts given. Do not invent dates, vendors or numbers. " + RECEIPT_RULES),
            user=f"ITEMS (computed by our scheduler; don't recompute):\n{facts}\n\nCite the PO or schedule row you rely on "
                 f"as the receipt (doc_id {pd.id} or {sd.id}, page_or_row like csv!R3, quote = cell values with ' | ').")
        if out:
            for a in out.actions:
                rec = check_receipts([a.receipt], docs, pd.id) if a.receipt and a.receipt.quote else []
                state["actions"][a.key] = {"action": a.action, "receipts": [r.model_dump() for r in rec]}
        else:
            state["skipped"].append(f"Suggested actions not written ({err}).")
    state["holds_extract"] = [h.model_dump() for h in holds.all()]
    run.save_state("delivery_state", state)
    return state


# ------------------------------------------------------------------ compute
def compute(state: dict, run: Run, resolutions: dict) -> Envelope:
    docs = load_docs(run)
    req = DeliveryRequest.model_validate(state["request"])
    holds = Holds(SPECIALIST, resolutions)
    for h in state.get("holds_extract", []):
        holds.restore(h)
    sd, pd = docs[state["schedule_doc"]], docs[state["po_doc"]]
    st, pt = _table(sd), _table(pd)
    as_of = parse_date(req.as_of_date) or date.today()
    findings: list[Finding] = []
    maps = state["maps"]
    can_run = st is not None and pt is not None

    # column map findings (+ holds when unsure or when a human chose otherwise)
    for which, doc, tbl in (("schedule", sd, st), ("po", pd, pt)):
        if tbl is None:
            continue
        for fld, m in maps[which].items():
            orig = m
            ruled = holds.resolution(f"map:{which}:{fld}")
            if ruled:
                m = {**m, "header": None if ruled.startswith("None") else ruled.replace("Use column ", "").strip("'"), "confidence": 1.0, "basis": "human"}
                maps[which][fld] = m
            hdr = m.get("header")
            rec = check_receipts([Receipt(doc_id=doc.id, page_or_row=f"{tbl.name}!R{tbl.header_row}", quote=hdr)], docs) if hdr else []
            f = Finding(id=f"F-map-{which}-{fld}", specialist=SPECIALIST, kind="column_map", subject=f"{which}.{fld}",
                        claim=f"{doc.filename}: '{hdr}' -> {fld} ({m['basis']})" if hdr else f"{doc.filename}: no column for {fld}",
                        status="mapped" if hdr else "unmapped", values=m, receipts=rec)
            f.confidence, f.confidence_parts = m["confidence"], {"mapping": m["confidence"]}
            need = fld in REQUIRED[which]
            oh = orig.get("header")
            # decided on the machine's own reading, so an answered hold stays on the list as resolved
            if (oh and orig["confidence"] < trust("hold_threshold")) or (need and not oh):
                opts = [f"Use column '{a}'" for a in (orig.get("alternatives") or ([oh] if oh else []))] + ["None of these"]
                h = holds.open(f"map:{which}:{fld}", "low_confidence" if oh else "missing_evidence",
                               f"Which column in {doc.filename} is {fld.replace('_', ' ')}? We think '{oh}' ({orig['basis']}, {orig['confidence']:.2f})."
                               if oh else f"We can't find a {fld.replace('_', ' ')} column in {doc.filename}. Headers: {', '.join(tbl.header)}.",
                               options=opts if oh else [f"Use column '{x}'" for x in tbl.header] + ["None of these"],
                               blocking=[f.id] + (["delivery_risk"] if need else []), receipts=rec)
                f.hold_point_id = h.id
                if need and not ruled and m["confidence"] < 0.5:
                    can_run = False
            findings.append(f)

    risks: list[Finding] = []
    if can_run:
        col = lambda which, fld, tbl: (tbl.header.index(maps[which][fld]["header"]) if maps[which].get(fld, {}).get("header") in tbl.header else None)  # noqa: E731
        s_id, s_name, s_start, s_crit, s_tf = (col("schedule", f, st) for f in ("activity_id", "activity_name", "start_date", "critical", "total_float"))
        acts = []
        for rn, row in zip(st.row_numbers, st.rows):
            g = lambda i: row[i] if i is not None and i < len(row) else ""  # noqa: E731
            acts.append({"rn": rn, "id": g(s_id), "name": g(s_name), "start": parse_date(g(s_start)), "row": row,
                         "critical": key(g(s_crit)) in ("y", "yes", "true", "1", "x", "critical") or (g(s_tf).strip() in ("0", "0.0")),
                         "tf": g(s_tf)})
        p = {f: col("po", f, pt) for f in PO_FIELDS}
        prom_hdr = maps["po"].get("promised_date", {}).get("header") or ""
        prom_kind = "ship" if re.search(r"ship", prom_hdr, re.I) else "delivery"
        items = []
        for rn, row in zip(pt.row_numbers, pt.rows):
            g = lambda f: row[p[f]] if p.get(f) is not None and p[f] < len(row) else ""  # noqa: E731
            items.append({"key": g("po_number") or f"row{rn}", "po": g("po_number"), "item": g("item"), "vendor": g("vendor"),
                          "promised": parse_date(g("promised_date")), "promised_raw": g("promised_date"), "kind": prom_kind,
                          "submittal": g("submittal_status"), "ref": g("activity_ref"), "slips": g("slip_history"),
                          "need_by_own": parse_date(g("need_by_date")),
                          "receipts": [Receipt(doc_id=pd.id, page_or_row=f"{pt.name}!R{rn}", quote=" | ".join(c for c in row if c)[:300])]})
        for ex in req.extra_commitments:
            prom = parse_date(ex.get("promised_date")) or (as_of + timedelta(weeks=float(ex["lead_time_weeks"])) if ex.get("lead_time_weeks") else None)
            items.append({"key": ex.get("key") or ex.get("item"), "po": "(proposed)", "item": ex.get("item"), "vendor": ex.get("vendor"),
                          "promised": prom, "promised_raw": prom.isoformat() if prom else "", "kind": ex.get("kind", "ship"),
                          "submittal": ex.get("submittal_status", ""), "ref": ex.get("activity_ref", ""), "slips": "",
                          "need_by_own": parse_date(ex.get("need_by_date")), "extra_note": ex.get("note", ""),
                          "receipts": [Receipt.model_validate(r) for r in ex.get("receipts", [])], "upstream": True,
                          "extra_adder": ex.get("extra_days")})
        for it in items:
            it_receipts = it["receipts"] if it.get("upstream") else check_receipts(it["receipts"], docs)
            act, link_conf, link_basis = None, 0.0, ""
            if it["ref"]:
                act = next((a for a in acts if key(a["id"]) == key(it["ref"]) or key(a["name"]) == key(it["ref"])), None)
                link_conf, link_basis = (1.0, "activity id in PO log") if act else (0.0, "")
            if act is None and it["item"]:
                best = max(acts, key=lambda a: fuzz.token_set_ratio(key(it["item"]), key(a["name"])), default=None)
                sc = fuzz.token_set_ratio(key(it["item"]), key(best["name"])) / 100 if best else 0
                if best and sc >= 0.6:
                    act, link_conf, link_basis = best, sc, f"matched by name ({sc:.2f})"
            fid = f"F-risk-{re.sub(r'[^A-Za-z0-9]+', '-', it['key'])}"
            orig_act, orig_conf = act, link_conf
            ruled_link = holds.resolution(f"link:{it['key']}")
            if ruled_link:
                act = next((a for a in acts if a["id"] and a["id"] in ruled_link), act)
                link_conf, link_basis = 1.0, "linked by a human"
            need_by = it["need_by_own"] or (act["start"] if act else None)
            f = Finding(id=fid, specialist=SPECIALIST, kind="delivery_risk", subject=it["key"], claim="", status="unknown",
                        values={"item": it["item"], "vendor": it["vendor"], "po": it["po"], "activity": act["id"] if act else None,
                                "activity_name": act["name"] if act else None, "link": link_basis, "submittal": it["submittal"],
                                "promised": it["promised_raw"], "promised_kind": it["kind"]},
                        receipts=it_receipts + (check_receipts([Receipt(doc_id=sd.id, page_or_row=f"{st.name}!R{act['rn']}",
                                                                        quote=" | ".join(c for c in act["row"] if c)[:300])], docs) if act else []))
            reasons = []
            if not it["promised"] or not need_by:
                f.status = "unknown"
                f.claim = f"{it['item']}: can't compute a buffer (" + ("no promised date" if not it["promised"] else "no need-by date / schedule link") + ")."
                h = holds.open(f"link:{it['key']}", "missing_evidence", f.claim + " Which activity needs it, or what date applies?",
                               options=[f"Activity {a['id']}: {a['name']}" for a in acts[:6]], blocking=[fid])
                f.hold_point_id = h.id
                f.confidence = 0.3
                risks.append(f)
                continue
            sub_lo, sub_hi, sub_why = submittal_adder(it["submittal"], req.resubmittal_cycle_days)
            if it.get("extra_adder"):
                sub_lo, sub_hi = sub_lo + it["extra_adder"][0], sub_hi + it["extra_adder"][1]
            slips = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", it["slips"] or "")]
            slip_days = max(slips) if slips else 0
            b = compute_buffer(need_by, it["promised"], it["kind"], req.transit_days, (sub_lo, sub_hi), slip_days)
            f.values.update(b, need_by=need_by.isoformat(), critical=bool(act and act["critical"]), slips=slips,
                            assumptions=[req.transit_days.name if it["kind"] == "ship" else None, req.resubmittal_cycle_days.name if sub_hi else None])
            if b["buffer_best"] < 0:
                f.status = "late"
                reasons.append(f"Late even in the best case by {-b['buffer_best']} days.")
            elif b["buffer_worst"] < 0:
                f.status = "at_risk"
                reasons.append(f"Late in the worst case by {-b['buffer_worst']} days.")
            elif act and act["critical"] and b["buffer_worst"] < 7:
                f.status = "at_risk"
                reasons.append(f"Under a week of cover on a critical activity.")
            else:
                f.status = "ok"
            if act and act["critical"]:
                reasons.append(f"Drives critical activity {act['id']}.")
            if sub_why:
                reasons.append(sub_why[0].upper() + sub_why[1:] + ".")
            if slips:
                reasons.append(f"Vendor has slipped before ({', '.join(f'{s:g}' for s in slips)} days); worst case adds {slip_days:g}.")
            if it.get("extra_note"):
                reasons.append(it["extra_note"])
            f.values["reasons"] = reasons
            f.claim = (f"{it['item']}: needed {need_by.isoformat()}" + (f" for {act['id']}" if act else "") +
                       f"; arrives {b['arrive_best']} to {b['arrive_worst']}; buffer {b['buffer_best']} to {b['buffer_worst']} days.")
            act_txt = state.get("actions", {}).get(it["key"])
            if act_txt:
                f.values["action"] = act_txt["action"]
            ok_rec = all(r.verified for r in f.receipts) if f.receipts else False
            f.confidence = round(min(0.95, 0.5 + 0.3 * ok_rec + 0.15 * link_conf + 0.05), 2)
            f.confidence_parts = {"receipts": 1.0 if ok_rec else 0.0, "link": round(link_conf, 2), "computed": 1.0}
            if orig_act is not None and orig_conf < 0.8:
                h = holds.open(f"link:{it['key']}", "low_confidence",
                               f"Is {it['item']} needed for {orig_act['id']} ({orig_act['name']})? We matched it by name ({orig_conf:.2f}).",
                               options=[f"Activity {orig_act['id']}: {orig_act['name']}"] + [f"Activity {a['id']}: {a['name']}" for a in acts if a is not orig_act][:4],
                               blocking=[fid], receipts=f.receipts)
                f.hold_point_id = h.id
            risks.append(f)
        order = {"late": 0, "at_risk": 1, "unknown": 2, "ok": 3}
        risks.sort(key=lambda f: (order.get(f.status, 9), f.values.get("buffer_worst", 9999), not f.values.get("critical")))
        for i, f in enumerate(risks, start=1):
            f.values["rank"] = i
        findings += risks
    guard_findings(findings, EntityGuard(docs, [str(x.get("vendor") or "") + " " + str(x.get("item") or "") for x in req.extra_commitments]), holds)
    attach_resolutions(findings, holds)
    env = Envelope(run_id=run.run_id, specialist=SPECIALIST, created_at=now_iso(), inputs=state["inputs"], findings=findings,
                   hold_points=holds.all(), skipped=state.get("skipped", []),
                   result={"as_of_date": as_of.isoformat(),
                           "assumptions": [req.transit_days.model_dump(), req.resubmittal_cycle_days.model_dump()],
                           "column_maps": maps, "summary": {"items": len(risks), "late": sum(f.status == "late" for f in risks),
                                                            "at_risk": sum(f.status == "at_risk" for f in risks)}})
    env.status = "partial" if state.get("skipped") else "complete"
    if not can_run:
        env.status = "partial"
        env.skipped.append("Buffers not computed: a required column is unmapped. See hold points.")
    return env


# -------------------------------------------------------------------- entry
def assess_delivery_risk(schedule_file: str, po_file: str, as_of: str, transit: str = "3-10", resubmittal: str = "14-28",
                         run_id: str | None = None, provider: str | None = None, extra_commitments: list[dict] | None = None,
                         request_body: dict | None = None, preloaded: dict[str, Document] | None = None,
                         upstream_run_id: str | None = None) -> Envelope:
    if request_body:
        req = DeliveryRequest.model_validate(request_body)
    else:
        t, r = _rng(transit, (3, 10)), _rng(resubmittal, (14, 28))
        req = DeliveryRequest(schedule_file=str(Path(schedule_file).resolve()), po_file=str(Path(po_file).resolve()), as_of_date=as_of,
                              transit_days=Assumption(name="transit_days", low=t[0], high=t[1]),
                              resubmittal_cycle_days=Assumption(name="resubmittal_cycle_days", low=r[0], high=r[1]),
                              extra_commitments=extra_commitments or [], upstream_run_id=upstream_run_id)
    run = Run(SPECIALIST, run_id, request=req.model_dump())
    llm = LLMClient(run, provider)
    holds = Holds(SPECIALIST)
    state = run.load_state("delivery_state") if run.resumed else None
    if state is None or not state.get("maps"):
        state = extract(req, run, llm, holds, preloaded)
    env = compute(state, run, run.load_state("resolutions") or {})
    if req.upstream_run_id:
        env.upstream = [req.upstream_run_id]
    env.metrics = run.metrics
    return run.finish(env)


def recompute(run_id: str) -> Envelope:
    run = Run(SPECIALIST, run_id)
    prev = Envelope.model_validate(run.load_state("envelope"))
    env = compute(run.load_state("delivery_state"), run, run.load_state("resolutions") or {})
    env.metrics, env.created_at, env.upstream = prev.metrics, prev.created_at, prev.upstream
    (run.dir / "envelope.json").write_text(env.model_dump_json(indent=1), encoding="utf-8")
    run.audit("recomputed", open_holds=len(env.open_holds()))
    return env
