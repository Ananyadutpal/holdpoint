"""We attack ourselves. For each case folder and provider:
1. control runs on the clean files (leveler, compliance, delivery),
2. score the controls against the case's GROUND_TRUTH.json if it has one,
3. plant traps in the ingested text (exclusion, validity, rated value, delivery date, broken total),
   re-run the affected specialist on the mutated text, and check for a catch with a verified receipt,
4. count false alarms: the clean run already showing the trap's signature where the trap goes.
Only measured numbers are written. Anything not run says 'not measured'."""
from __future__ import annotations

import json
import random
import time
from datetime import datetime
from pathlib import Path

from ..config import runs_dir, settings
from ..models import Document, Envelope
from ..textnorm import key
from . import mutate
from .detect import alarm_on_control, detect


def _docs(run_id: str) -> dict[str, Document]:
    p = runs_dir() / run_id / "docs.json"
    if not p.exists():
        return {}
    return {k: Document.model_validate(v) for k, v in json.loads(p.read_text(encoding="utf-8")).items()}


def _receipt_stats(envs: list[Envelope]) -> tuple[int, int]:
    rs = [r for e in envs for f in e.findings for r in f.receipts]
    return sum(r.verified for r in rs), len(rs)


def _match_gt(item: dict, envs: dict[str, Envelope]) -> dict:
    env = envs.get(item["specialist"])
    if env is None or env.status == "failed":
        return {"id": item["id"], "what": item["what"], "result": "not run"}
    names = {i.doc_id: i.filename for i in env.inputs}
    holds = {h.id: h for h in env.hold_points}
    for f in env.findings:
        if f.kind != item["kind"]:
            continue
        if item.get("status") and f.status not in item["status"]:
            continue
        if item.get("flagged") and not f.values.get("flag"):
            continue
        if item.get("doc") and not any(names.get(r.doc_id) == item["doc"] for r in f.receipts):
            if not (item.get("vendor") and item["vendor"].lower() in f.claim.lower()):
                continue
        if item.get("vendor") and item["vendor"].lower() not in f.claim.lower():
            continue
        if item.get("claim_any") and not any(w in key(f.claim) or w in f.claim.lower() for w in item["claim_any"]):
            continue
        held = bool(f.hold_point_id and f.hold_point_id in holds and holds[f.hold_point_id].status == "open")
        return {"id": item["id"], "what": item["what"], "result": "held for a human" if held else "found",
                "finding": f.id, "receipt_verified": any(r.verified for r in f.receipts)}
    return {"id": item["id"], "what": item["what"], "result": "missed" + (" (needs vision)" if item.get("needs_vision") else "")}


def _case_paths(case: Path) -> dict:
    chain = json.loads((case / "chain.json").read_text(encoding="utf-8")) if (case / "chain.json").exists() else {}
    man = case / chain.get("leveler_manifest", "manifest.json")
    m = json.loads(man.read_text(encoding="utf-8")) if man.exists() else {}
    rel = lambda p: str((man.parent / p).resolve())  # noqa: E731
    return {"manifest": man if man.exists() else case, "spec": [rel(s) for s in m.get("spec_or_rfp_docs", [])],
            "submittals": [str((case / s).resolve()) for s in chain.get("submittal_docs", [])],
            "schedule": str((case / chain["schedule_file"]).resolve()) if chain.get("schedule_file") else None,
            "po": str((case / chain["po_file"]).resolve()) if chain.get("po_file") else None,
            "as_of": chain.get("as_of_date") or m.get("as_of_date") or datetime.now().date().isoformat()}


def run_case(case: Path, provider: str | None, seeds: int, log=print) -> dict:
    from ..specialists.compliance import check_compliance
    from ..specialists.delivery import assess_delivery_risk
    from ..specialists.leveler import level_bids, request_from_path

    t0 = time.time()
    cp = _case_paths(case)
    lreq, lbase = request_from_path(cp["manifest"])
    out: dict = {"case": case.name, "case_path": str(case), "provider": provider, "traps": [], "ground_truth": [], "runs": []}
    log(f"[{case.name}] control: bid leveler")
    lev = level_bids(req=lreq, base=lbase, provider=provider, write_outputs=False)
    controls = {"bid_leveler": lev}
    if cp["spec"] and cp["submittals"]:
        log(f"[{case.name}] control: compliance")
        controls["compliance"] = check_compliance(cp["spec"], cp["submittals"], provider=provider)
    if cp["schedule"] and cp["po"]:
        log(f"[{case.name}] control: delivery risk")
        controls["delivery_risk"] = assess_delivery_risk(cp["schedule"], cp["po"], cp["as_of"], provider=provider)
    out["runs"] += [e.run_id for e in controls.values()]
    envs_all = list(controls.values())
    if any(e.status == "failed" for e in controls.values()):
        out["control_failed"] = [f"{k}: {'; '.join(e.skipped[:1])}" for k, e in controls.items() if e.status == "failed"]

    gt_file = case / "GROUND_TRUTH.json"
    if gt_file.exists():
        out["ground_truth"] = [_match_gt(i, controls) for i in json.loads(gt_file.read_text(encoding="utf-8"))["expected"]]

    rnd = random.Random(7)
    ldocs = _docs(lev.run_id)
    lstate = json.loads((runs_dir() / lev.run_id / "leveler_state.json").read_text(encoding="utf-8")) \
        if (runs_dir() / lev.run_id / "leveler_state.json").exists() else {}

    def rerun_leveler(did: str, mutated: Document) -> Envelope:
        pre = {d.path: d for d in ldocs.values()}
        pre[ldocs[did].path] = mutated
        return level_bids(req=lreq, base=lbase, provider=provider, preloaded=pre, write_outputs=False)

    def record(trap, env, control):
        res = detect(trap, env)
        res.update(description=trap.description, run_id=env.run_id, false_alarm_on_control=alarm_on_control(trap, control),
                   run_status=env.status)
        out["traps"].append(res)
        envs_all.append(env)
        log(f"  trap {trap.kind}: {'CAUGHT' if res['caught'] else 'missed'} ({res['why']})")

    if lev.status != "failed" and lstate:
        bids = [b for b in lstate.get("bids", []) if b.get("doc_ids") and b.get("read_ok", True)]
        matrix = lev.result.get("matrix", {})
        arith = {f.subject: f.status for f in lev.findings if f.kind == "arithmetic"}
        for s in range(seeds):
            # exclusion inserted against an item the bid includes
            cands = [(b, sc) for b in bids for sc in lstate.get("scope", [])
                     if matrix.get(b["bid_id"], {}).get(sc["id"], {}).get("status") == "included"]
            if cands:
                b, sc = rnd.choice(cands)
                did = b["doc_ids"][0]
                mdoc, trap = mutate.insert_exclusion(ldocs[did], sc["name"], seed=s)
                trap.target = sc["id"]
                record(trap, rerun_leveler(did, mdoc), lev)
            # validity shortened
            for b in rnd.sample(bids, len(bids)):
                r = mutate.change_validity(ldocs[b["doc_ids"][0]], seed=s)
                if r:
                    record(r[1], rerun_leveler(b["doc_ids"][0], r[0]), lev)
                    break
            # stated total broken on a bid whose lines added up
            for b in sorted(bids, key=lambda b: arith.get(b["bid_id"]) != "ok"):
                r = mutate.break_total(ldocs[b["doc_ids"][0]], seed=s)
                if r:
                    record(r[1], rerun_leveler(b["doc_ids"][0], r[0]), lev)
                    break
    comp = controls.get("compliance")
    if comp is not None and comp.status != "failed":
        cdocs = _docs(comp.run_id)
        for s in range(seeds):
            for sd in [d for d in cdocs.values() if d.path in cp["submittals"]]:
                r = mutate.change_rated_value(sd, seed=s)
                if r:
                    pre = {d.path: d for d in cdocs.values()}
                    pre[sd.path] = r[0]
                    record(r[1], check_compliance(cp["spec"], cp["submittals"], provider=provider, preloaded=pre), comp)
                    break
    dl = controls.get("delivery_risk")
    if dl is not None and dl.status != "failed":
        ddocs = _docs(dl.run_id)
        for s in range(seeds):
            po = next((d for d in ddocs.values() if d.path == cp["po"]), None)
            r = mutate.swap_delivery_date(po, seed=s) if po else None
            if r:
                pre = {d.path: d for d in ddocs.values()}
                pre[po.path] = r[0]
                record(r[1], assess_delivery_risk(cp["schedule"], cp["po"], cp["as_of"], provider=provider, preloaded=pre), dl)

    ok, tot = _receipt_stats(envs_all)
    findings = sum(len(e.findings) for e in envs_all)
    open_holds = sum(len(e.open_holds()) for e in envs_all)
    m = [e.metrics for e in envs_all]
    out.update(receipts_verified=ok, receipts_total=tot, findings=findings, open_holds=open_holds,
               calls=sum(x.calls for x in m), cache_hits=sum(x.cache_hits for x in m), retries=sum(x.retries for x in m),
               failovers=sum(x.failovers for x in m), tokens_in=sum(x.tokens_in for x in m), tokens_out=sum(x.tokens_out for x in m),
               model_seconds=round(sum(x.seconds for x in m), 1), wall_seconds=round(time.time() - t0, 1),
               list_price_reference_usd=round(sum(x.list_price_reference_usd for x in m), 4),
               models=sorted({mm for x in m for mm in x.models}), runs=[e.run_id for e in envs_all],
               run_statuses={e.run_id: e.status for e in envs_all})
    return out


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f}% ({a}/{b})" if b else "not measured"


def render_scorecard(results: list[dict]) -> str:
    ref = settings().get("price_reference", {})
    lines = ["# Scorecard", "",
             f"Generated by `holdpoint selftest` on {(results[0].get('generated') if results else None) or datetime.now().strftime('%Y-%m-%d %H:%M')}. "
             "Every number below comes from that run; "
             "rows that did not run say *not measured*.", "",
             "| Provider / models | Case | Trap recall | False alarms on clean run | Known issues found (held) | Receipts verified | "
             "Open holds / findings | Calls (+cached) | Tokens in / out | Seconds | Paid | List-price reference* |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        traps = r.get("traps", [])
        caught = sum(t["caught"] for t in traps)
        fa = sum(t["false_alarm_on_control"] for t in traps)
        gt = r.get("ground_truth", [])
        gt_run = [g for g in gt if g["result"] != "not run"]
        found = sum(g["result"] in ("found", "held for a human") for g in gt_run)
        held = sum(g["result"] == "held for a human" for g in gt_run)
        failed = bool(r.get("control_failed"))
        lines.append(
            f"| {r.get('provider') or 'env default'} / {', '.join(r.get('models') or []) or 'none'} | {r['case']} | "
            f"{'not measured' if failed and not traps else _pct(caught, len(traps))} | "
            f"{'not measured' if not traps else f'{fa}/{len(traps)}'} | "
            f"{(f'{found}/{len(gt_run)} ({held} held)' if gt_run else 'not measured')} | "
            f"{_pct(r.get('receipts_verified', 0), r.get('receipts_total', 0))} | {r.get('open_holds', 0)} / {r.get('findings', 0)} | "
            f"{r.get('calls', 0)} (+{r.get('cache_hits', 0)}) | {r.get('tokens_in', 0):,} / {r.get('tokens_out', 0):,} | "
            f"{r.get('wall_seconds', 0)} | $0.00 | ${r.get('list_price_reference_usd', 0):.4f} |")
    lines += ["", f"*List-price reference: what these tokens would cost at {ref.get('model', 'the reference model')}'s list price "
                  f"(${ref.get('input_per_mtok', 0)}/MTok in, ${ref.get('output_per_mtok', 0)}/MTok out, checked {ref.get('checked', 'n/a')}). "
                  "Informational only; nothing was paid. Everything ran on free tiers.", ""]
    for r in results:
        lines += [f"## {r['case']} on {r.get('provider') or 'env default'} ({', '.join(r.get('models') or []) or 'no model'})", ""]
        if r.get("control_failed"):
            lines += ["Control runs failed, so traps were not scored:", ""] + [f"- {x}" for x in r["control_failed"]] + [""]
        if r.get("traps"):
            lines += ["**Planted traps**", "", "| Trap | Caught | Why | False alarm on clean run | Run |", "|---|---|---|---|---|"]
            lines += [f"| {t['description']} | {'yes' if t['caught'] else 'no'} | {t['why']} | {'yes' if t['false_alarm_on_control'] else 'no'} | "
                      f"`{t['run_id']}` |" for t in r["traps"]]
            lines.append("")
        if r.get("ground_truth"):
            lines += ["**Known issues written into the sample on purpose** (from GROUND_TRUTH.json)", "",
                      "| Id | Issue | Result |", "|---|---|---|"]
            lines += [f"| {g['id']} | {g['what']} | {g['result']} |" for g in r["ground_truth"]]
            lines.append("")
        if r.get("rescored"):
            lines += [f"*Known-issue column rescored {r['rescored']} from these same runs (no new model calls) after a fix "
                      f"to the matching rule; see DECISIONS.md.*", ""]
        lines += [f"Runs: {', '.join(f'`{x}`' for x in r.get('runs', []))}", ""]
    return "\n".join(lines)


def run_selftest(cases: list[str], providers: list[str | None], seeds: int = 1, out: str = "docs/SCORECARD.md") -> str:
    results = []
    for prov in providers:
        for c in cases:
            results.append(run_case(Path(c), prov, seeds))
    for r in results:
        r["generated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    md = render_scorecard(results)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(md, encoding="utf-8")
    raw = Path(out).with_suffix(".json")
    raw.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    return f"wrote {out} and {raw}"


def rescore(out: str = "docs/SCORECARD.md") -> str:
    """Re-match GROUND_TRUTH.json against the control envelopes of a finished selftest. No model calls,
    so the calls / tokens / seconds columns still describe the original run."""
    from ..run import load_envelope

    raw = Path(out).with_suffix(".json")
    results = json.loads(raw.read_text(encoding="utf-8"))
    for r in results:
        case = Path(r.get("case_path") or Path("samples") / r["case"])
        controls: dict[str, Envelope] = {}
        for rid in r.get("runs", []):  # controls run first, one per specialist
            env = load_envelope(rid)
            controls.setdefault(env.specialist, env)
        gt = case / "GROUND_TRUTH.json"
        if gt.exists():
            r["ground_truth"] = [_match_gt(i, controls) for i in json.loads(gt.read_text(encoding="utf-8"))["expected"]]
            r["rescored"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    md = render_scorecard(results)
    Path(out).write_text(md, encoding="utf-8")
    raw.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    return f"rescored {out}"
