"""Files a person opens: the leveling workbook, clarification email drafts, the award memo.
All are built from verified findings by templates; none of them call a model."""
from __future__ import annotations

import html
from pathlib import Path

from ..models import Envelope, Finding, HoldPoint, Receipt
from ..run import Run
from ..textnorm import poss

# The workbook prints on white, so it uses light versions of the Desk's status colours:
# green = included/verified, orange = needs a human, grey = neutral (by others, not mentioned, allowance, header).
VERIFIED, HOLD, NEUTRAL, INK, GRAPHITE = "CFEBDC", "FFD9BF", "E7E9EA", "1B1E21", "444444"
STATUS_FILL = {"included": VERIFIED, "excluded": HOLD, "by_others": NEUTRAL, "allowance": NEUTRAL,
               "not_mentioned": NEUTRAL, "ambiguous": HOLD}


def _rtext(r: Receipt) -> str:
    loc = r.page_or_row if "!" in r.page_or_row else f"p.{r.page_or_row}"
    mark = "verified" if r.verified else "NOT VERIFIED"
    return f"{r.doc_id} {loc} ({mark}): “{r.quote}”"


def _m(v) -> str:
    return "" if v is None else f"${v:,.0f}"


def write_leveler_outputs(env: Envelope, run: Run) -> dict[str, str]:
    out = {}
    res = env.result
    if not res.get("bids"):
        return out
    p = run.output_path("leveling_sheet.xlsx")
    leveling_workbook(env, p)
    out["leveling_sheet"] = run.rel_output(p.name)
    for bid_id, text in clarification_emails(env).items():
        ep = run.output_path(f"clarification_{bid_id}.md")
        ep.write_text(text, encoding="utf-8")
        out[f"email_{bid_id}"] = run.rel_output(ep.name)
    md, page = award_memo(env)
    run.output_path("award_memo.md").write_text(md, encoding="utf-8")
    run.output_path("award_memo.html").write_text(page, encoding="utf-8")
    out["award_memo_md"] = run.rel_output("award_memo.md")
    out["award_memo_html"] = run.rel_output("award_memo.html")
    return out


# ------------------------------------------------------------------ workbook
def leveling_workbook(env: Envelope, path: Path) -> None:
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as L

    res = env.result
    bids, scope, matrix = res["bids"], res["scope"], res["matrix"]
    fid = {f.id: f for f in env.findings}
    wb = openpyxl.Workbook()
    hair = Side(style="hair", color="999999")
    box = Border(top=hair, bottom=hair, left=hair, right=hair)
    hdr = Font(bold=True, color=INK)
    fill = lambda c: PatternFill("solid", fgColor=c)  # noqa: E731

    def comment(cell, receipts: list[Receipt], extra: str = ""):
        txt = "\n".join([extra] + [_rtext(r) for r in receipts[:4]]).strip()
        if txt:
            cell.comment = Comment(txt[:1500], "HOLDPOINT", width=420, height=160)

    # --- Sheet 1: scope matrix
    ws = wb.active
    ws.title = "Scope matrix"
    ws["A1"] = f"{res.get('project') or ''} | {res.get('package') or ''} | bid leveling".strip(" |")
    ws["A1"].font = Font(bold=True, size=13, color=INK)
    ws["A2"] = f"Run {env.run_id}. As of {res.get('as_of_date')}. Hover any cell with a red corner for its source quote."
    ws.append([])
    ws.append(["ID", "Scope item", "Critical"] + [b["vendor"] for b in bids])
    for c in ws[4]:
        c.font, c.fill, c.border = hdr, fill(NEUTRAL), box
    for s in scope:
        row = [s["id"], s["name"], "yes" if s.get("critical") else ""]
        ws.append(row)
        r = ws.max_row
        for j, b in enumerate(bids):
            m = matrix[b["bid_id"]][s["id"]]
            st = m["status"]
            if st == "included" and m.get("price") and m.get("priced_as") != "option":
                val = m["price"]
            elif st == "included":
                val = "incl. (lump)" if m.get("priced_as") == "lump" else "included"
            elif m.get("priced_as") == "option" and m.get("price"):
                val = f"{st.replace('_', ' ')}; option {_m(m['price'])}"
            else:
                val = st.replace("_", " ").upper() if st in ("excluded", "by_others") else st.replace("_", " ")
            if m.get("effective") and m["effective"] != st:
                val = f"{val} -> ruled {m['effective']}"
            c = ws.cell(row=r, column=4 + j, value=val)
            c.fill, c.border = fill(STATUS_FILL.get(m.get("effective") or st, "FFFFFF")), box
            if isinstance(val, (int, float)):
                c.number_format = '"$"#,##0'
            f = fid.get(m["finding_id"])
            if f:
                comment(c, f.receipts, f"{f.claim} (confidence {f.confidence:.2f})" + (f" HOLD {f.hold_point_id}" if f.hold_point_id else ""))
        for c in ws[r][:3]:
            c.border = box
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 46
    ws.column_dimensions["C"].width = 8
    for j in range(len(bids)):
        ws.column_dimensions[L(4 + j)].width = 24
    ws.freeze_panes = "D5"

    # --- Sheet 2: leveling with live formulas
    lv = wb.create_sheet("Leveling")
    lv["A1"] = "Leveled price = base + cost to cover each gap. Gap costs come only from the bidder's own option or other bidders' prices (cited in comments)."
    lv["A1"].font = Font(italic=True, color=GRAPHITE)
    lv.append([])
    head = ["Line"] + [x for b in bids for x in (f"{b['vendor']} low", f"{b['vendor']} high")]
    lv.append(head)
    for c in lv[3]:
        c.font, c.fill, c.border = hdr, fill(NEUTRAL), box
    first = 4
    lv.append(["Stated total"] + [x for b in bids for x in (b.get("stated_total"), b.get("stated_total"))])
    lv.append(["Sum of priced lines (Python)"] + [x for b in bids for x in (b.get("lines_sum"), b.get("lines_sum"))])
    lv.append(["Base used for leveling"] + [x for b in bids for x in (b.get("base_low"), b.get("base_high"))])
    base_row = lv.max_row
    for j, b in enumerate(bids):
        if b.get("arith") == "mismatch":
            for k in (0, 1):
                c = lv.cell(row=first + 1, column=2 + 2 * j + k)
                c.fill = fill(HOLD)
                f = fid.get(f"F-{b['bid_id']}-arith")
                if f:
                    comment(c, f.receipts, f.claim)
    adder_ids = [s for s in scope if any(a["scope_id"] == s["id"] for b in bids for a in b.get("adders", []))]
    adder_rows = []
    for s in adder_ids:
        vals = []
        for b in bids:
            a = next((a for a in b.get("adders", []) if a["scope_id"] == s["id"]), None)
            vals += [a["low"] if a else 0, a["high"] if a else 0]
        lv.append([f"Adder: {s['name']}"] + vals)
        r = lv.max_row
        adder_rows.append(r)
        for j, b in enumerate(bids):
            a = next((a for a in b.get("adders", []) if a["scope_id"] == s["id"]), None)
            if a:
                for k in (0, 1):
                    c = lv.cell(row=r, column=2 + 2 * j + k)
                    c.fill = fill(HOLD if "option" not in a["basis"] else NEUTRAL)
                    comment(c, [Receipt.model_validate(x) for x in a["receipts"]], a["basis"])
    lv.append(["Unpriced gaps (no number; see Hold points)"] + [x for b in bids for x in (len(b.get("unpriced_gaps", [])), "")])
    lv.append(["LEVELED TOTAL"] + [None] * (2 * len(bids)))
    tot = lv.max_row
    for j in range(2 * len(bids)):
        col = L(2 + j)
        terms = [f"{col}{base_row}"] + [f"{col}{r}" for r in adder_rows]
        lv.cell(row=tot, column=2 + j, value="=" + "+".join(terms)).font = Font(bold=True)
    lv.append(["Midpoint"] + [None] * (2 * len(bids)))
    mid = lv.max_row
    for j in range(len(bids)):
        lo, hi = L(2 + 2 * j), L(3 + 2 * j)
        lv.cell(row=mid, column=2 + 2 * j, value=f"=AVERAGE({lo}{tot},{hi}{tot})")
    lv.append(["Rank (1 = lowest midpoint)"] + [None] * (2 * len(bids)))
    rk = lv.max_row
    mids = ",".join(f"{L(2 + 2 * j)}{mid}" for j in range(len(bids)))
    for j in range(len(bids)):
        lv.cell(row=rk, column=2 + 2 * j, value=f"=RANK({L(2 + 2 * j)}{mid},({mids}),1)")
    for row in lv.iter_rows(min_row=first, max_row=lv.max_row):
        for c in row[1:]:
            c.number_format = '"$"#,##0'
            c.border = box
    for c in lv[rk][1:]:
        c.number_format = "0"
    lv.column_dimensions["A"].width = 44
    for j in range(2 * len(bids)):
        lv.column_dimensions[L(2 + j)].width = 17

    # --- Sheet 3: conditions
    cs = wb.create_sheet("Conditions")
    cs.append(["Bidder", "Type", "What it says", "Flag", "Confidence", "Source"])
    for c in cs[1]:
        c.font, c.fill = hdr, fill(NEUTRAL)
    by_bid = {b["bid_id"]: b["vendor"] for b in bids}
    for f in env.findings:
        if f.kind in ("condition", "lead_time"):
            cs.append([by_bid.get(f.subject, f.subject), f.values.get("type", f.kind), f.claim, f.values.get("flag", ""),
                       f.confidence, _rtext(f.receipts[0]) if f.receipts else ""])
            if f.values.get("flag"):
                cs.cell(row=cs.max_row, column=4).fill = fill(HOLD)
    for col, w in zip("ABCDEF", (24, 16, 70, 40, 11, 80)):
        cs.column_dimensions[col].width = w

    # --- Sheet 4: hold points
    hs = wb.create_sheet("Hold points")
    hs.append(["ID", "Status", "Reason", "Question for you", "Options", "Resolution"])
    for c in hs[1]:
        c.font, c.fill = hdr, fill(NEUTRAL)
    for h in env.hold_points:
        hs.append([h.id, h.status, h.reason_code, h.question_for_human, " / ".join(h.options), h.resolution or ""])
        if h.status == "open":
            hs.cell(row=hs.max_row, column=2).fill = fill(HOLD)
    for col, w in zip("ABCDEF", (9, 9, 16, 90, 50, 30)):
        hs.column_dimensions[col].width = w
    for ws_ in (cs, hs):
        for row in ws_.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)


# --------------------------------------------------------------------- emails
def clarification_emails(env: Envelope) -> dict[str, str]:
    res = env.result
    scope = {s["id"]: s["name"] for s in res["scope"]}
    holds = {h.id: h for h in env.hold_points}
    out = {}
    for b in res["bids"]:
        bid = b["bid_id"]
        qs: list[str] = []
        seen = set()
        for f in env.findings:
            if not f.subject or not (f.subject == bid or f.subject.startswith(bid + ":")):
                continue
            h = holds.get(f.hold_point_id or "")
            if h and h.status == "open" and h.id not in seen and h.reason_code != "entity_unknown":
                seen.add(h.id)
                cite = f" (your {_loc(f.receipts[0])})" if f.receipts else ""
                qs.append(_vendorize(h.question_for_human, b["vendor"]) + cite)
            elif f.kind == "scope_status" and f.status == "not_mentioned" and not f.hold_point_id:
                qs.append(f"Your proposal doesn't mention {scope.get(f.values.get('scope_id'), 'this item')}. Is it included in your price? If not, please price it.")
            elif f.kind == "condition" and f.values.get("flag"):
                qs.append(f"{f.claim.split(': ', 1)[-1]} Please confirm or revise" + (f" (your {_loc(f.receipts[0])})." if f.receipts else "."))
        if not qs:
            continue
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(qs, start=1))
        out[bid] = (
            f"<!-- DRAFT - NOT SENT. Generated by HOLDPOINT run {env.run_id}. Review before sending. -->\n"
            f"**To:** {b['vendor']} estimating (address not in the bid documents)\n"
            f"**Subject:** {res.get('project') or 'Project'} - {res.get('package') or 'bid'}: clarifications on your proposal\n\n"
            f"Hello,\n\nThank you for your proposal. Before we can level it against the other bids we need the following clarified:\n\n"
            f"{body}\n\nPlease reply in writing; we'll hold your bid open in our comparison until then.\n\nRegards,\nProcurement\n"
        )
    return out


def _loc(r: Receipt) -> str:
    return (r.page_or_row if "!" in r.page_or_row else f"p.{r.page_or_row}") + f" of {r.doc_id}"


def _vendorize(q: str, vendor: str) -> str:
    q = q.replace(poss(vendor) + " ", "your ").replace(f"{vendor}'s ", "your ").replace(f"{vendor} ", "you ")
    q = q.replace("We read you as", "We read your proposal as").replace("you says", "your proposal says")
    return q


# ------------------------------------------------------------------- memo
def award_memo(lev: Envelope, compliance: Envelope | None = None, delivery: Envelope | None = None,
               metrics=None) -> tuple[str, str]:
    res = lev.result
    rec = res.get("recommendation", {})
    envs = [e for e in (lev, compliance, delivery) if e]
    open_holds: list[HoldPoint] = [h for e in envs for h in e.hold_points if h.status == "open"]
    title = f"Award memo: {res.get('package') or 'package'}"
    if rec.get("status") in ("recommended", "chosen_by_human"):
        head = f"Recommend award to {rec['vendor']}." if rec["status"] == "recommended" else f"Award to {rec['vendor']} (chosen by a human)."
    else:
        head = "No recommendation yet." + (f" Provisional low bidder: {rec.get('vendor')}." if rec.get("vendor") else "")
    rows = []
    for r in rec.get("ranking", []):
        rows.append((r["rank"], r["vendor"], _range(r["leveled_low"], r["leveled_high"]), len(r["unpriced_gaps"])))
    md = [f"# {title}", "", f"**Project:** {res.get('project') or ''}  ", f"**As of:** {res.get('as_of_date')}  ",
          f"**Run:** {lev.run_id}", "", f"## {head}", ""]
    md += [f"- {x}" for x in rec.get("reasons", [])]
    md += ["", "| Rank | Bidder | Leveled price | Unpriced gaps |", "|---|---|---|---|"]
    md += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    extra_sections = []
    if compliance:
        cr = compliance.result.get("summary", {})
        extra_sections.append(("Submittal compliance", [f"{k.replace('_', ' ')}: {v}" for k, v in cr.items()] +
                               [f.claim for f in compliance.findings if f.status in ("deviates", "missing")][:8]))
    if delivery:
        extra_sections.append(("Delivery risk", [f.claim for f in delivery.findings if f.kind == "delivery_risk"][:6]))
    for t, lines in extra_sections:
        md += ["", f"## {t}", ""] + [f"- {x}" for x in lines]
    md += ["", "## Before you sign", ""]
    bys = [f"{h.id}: {h.question_for_human}" for h in open_holds] + [x for x in rec.get("before_you_sign", []) if not any(x == h.question_for_human for h in open_holds)]
    md += [f"- [ ] {x}" for x in bys] or ["- Nothing open."]
    m = metrics or lev.metrics
    md += ["", "---", f"Models: {', '.join(m.models) or 'none'}. Calls {m.calls} (+{m.cache_hits} cached), tokens {m.tokens_in:,} in / {m.tokens_out:,} out, "
                       f"{m.seconds:.0f}s. Paid: ${m.cost_usd:.2f}."]
    md_text = "\n".join(md) + "\n"

    e = html.escape
    rows_html = "".join(f"<tr><td>{a}</td><td>{e(b)}</td><td class=num>{e(c)}</td><td class=num>{d}</td></tr>" for a, b, c, d in rows)
    sec_html = "".join(f"<h2>{e(t)}</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in lines) + "</ul>" for t, lines in extra_sections)
    bys_html = "".join(f"<li><span class=box></span>{e(x)}</li>" for x in bys) or "<li>Nothing open.</li>"
    page = f"""<!doctype html><html><head><meta charset=utf-8><title>{e(title)}</title><style>
/* night on screen; white paper, dark ink when printed (this page is the sign-off form) */
:root{{color-scheme:dark;--page:#121416;--sheet:#1B1E21;--ink:#E7E9EA;--graphite:#9AA1A8;--rule:#343A40;--hold:#FF7A1A}}
body{{background:var(--page);color:var(--ink);font:16px/1.5 'Source Serif 4',Georgia,serif;max-width:820px;margin:32px auto;padding:0 24px}}
h1,h2{{font-family:'Barlow Condensed','Arial Narrow',sans-serif;font-weight:600}}
h1{{font-size:30px;border-bottom:2px solid var(--ink);padding-bottom:6px}} h2{{font-size:20px;margin-top:26px}}
ul{{list-style:none;padding-left:0}} li{{border-bottom:1px solid var(--rule);padding:5px 0}}
table{{border-collapse:collapse;width:100%;font-family:'JetBrains Mono',Consolas,monospace;font-size:13px}}
td,th{{border-bottom:1px solid var(--rule);padding:4px 8px;text-align:left}} th{{border-bottom-color:var(--ink)}} .num{{text-align:right}}
.bys{{position:relative;background:var(--sheet);border:2px solid var(--ink);border-top:6px solid var(--hold);padding:10px 16px;margin-top:48px}}
.bys h2{{position:absolute;top:-34px;left:-2px;margin:0;background:var(--hold);color:var(--page);font-size:14px;text-transform:uppercase;letter-spacing:.05em;padding:4px 12px 2px}}
.bys li:last-child{{border-bottom:0}} .box{{display:inline-block;width:12px;height:12px;border:1.5px solid var(--ink);margin-right:8px;vertical-align:-1px}}
.meta{{font-family:'JetBrains Mono',monospace;font-size:12px;color:var(--graphite)}} .sig{{margin-top:36px;display:flex;gap:40px}} .sig div{{flex:1;border-top:1px solid var(--ink);padding-top:4px;font-size:12px}}
@media print{{:root{{--page:#FFFFFF;--sheet:#FFFFFF;--ink:#111111;--graphite:#444444;--rule:#999999;--hold:#111111}} body{{margin:0}} .bys{{border-top-width:2px;margin-top:24px}} .bys h2{{position:static;background:none;color:var(--ink);padding:0;margin:0 0 6px}}}}
</style></head><body>
<p class=meta>{e(res.get('project') or '')} &middot; as of {e(str(res.get('as_of_date')))} &middot; run {e(lev.run_id)}</p>
<h1>{e(title)}</h1><h2>{e(head)}</h2><ul>{''.join(f'<li>{e(x)}</li>' for x in rec.get('reasons', []))}</ul>
<table><tr><th>Rank</th><th>Bidder</th><th class=num>Leveled price</th><th class=num>Unpriced gaps</th></tr>{rows_html}</table>
{sec_html}
<div class=bys><h2>Before you sign</h2><ul>{bys_html}</ul></div>
<div class=sig><div>Estimator</div><div>Project manager</div><div>Date</div></div>
<p class=meta>Models: {e(', '.join(m.models) or 'none')}. Calls {m.calls} (+{m.cache_hits} cached). Tokens {m.tokens_in:,} in / {m.tokens_out:,} out. {m.seconds:.0f}s. Paid ${m.cost_usd:.2f}.</p>
</body></html>"""
    return md_text, page


def _range(lo, hi) -> str:
    return _m(lo) if lo == hi else f"{_m(lo)}-{_m(hi)}"
