/* The Desk. Vanilla JS, no build step. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Older runs were written before the generator learned these: "Systems's" -> "Systems'", "Bid Leveler:" -> "Bid leveling:"
const fixPoss = (s) => String(s ?? "").replace(/\b(\w*s)['’]s\b/g, "$1'").replace(/^Bid Leveler:/, "Bid leveling:").replace(/^Delivery Risk/, "Delivery risk");
const txt = (s) => esc(fixPoss(s));
const money = (v) => (v === null || v === undefined || v === "" ? "—" : "$" + Math.round(v).toLocaleString("en-US"));
const range = (lo, hi) => (lo === hi ? money(lo) : `${money(lo)}–<wbr>${money(hi)}`);
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

const NAMES = { bid_leveler: "Bid leveling", compliance: "Compliance", delivery_risk: "Delivery risk", chain: "Chain" };
const PREFIX = { bid: "bid_leveler", com: "compliance", del: "delivery_risk", cha: "chain" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const ST = { included: "included", excluded: "excluded", by_others: "by others", allowance: "allowance", not_mentioned: "not mentioned", ambiguous: "unclear" };

let RUN = null; // {envelope, status, metrics, children, trap, revision}
let RUN_ID = null;
let FIND = {}; // finding id -> finding (own and, for a chain, its steps')
let HOLDS = {};
let CHILD = {}; // specialist -> child envelope (chain only)
let VENDORS = {}; // bid id -> vendor
let SEL = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()).slice(0, 300));
  return r.json();
}
function toast(msg, ms = 3200) {
  const t = $("#toast");
  t.textContent = msg;
  t.style.display = "block";
  clearTimeout(t._h);
  t._h = setTimeout(() => (t.style.display = "none"), ms);
}
function runLabel(id) {
  const m = /^([a-z]{3})-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(id || "");
  if (!m) return id;
  return `${NAMES[PREFIX[m[1]]] || m[1]}, ${+m[4]} ${MONTHS[+m[3] - 1]} ${m[5]}:${m[6]}`;
}

/* ------------------------------------------------------------ runs */
async function refreshRuns(select) {
  const runs = (await api("/api/runs")).filter((r) => !r.run_id.startsWith("_")).sort((a, b) => b.run_id.slice(4).localeCompare(a.run_id.slice(4)));
  const sel = $("#runsel");
  sel.innerHTML = '<option value="">Choose a run</option>' + runs.map((r) =>
    `<option value="${esc(r.run_id)}" title="${esc(r.run_id)}">${esc(runLabel(r.run_id))}${r.open_holds ? ` · ${r.open_holds} held` : ""}</option>`).join("");
  if (select) sel.value = select;
  sel.title = sel.value || "";
}
$("#runsel").onchange = (e) => { e.target.title = e.target.value; if (e.target.value) loadRun(e.target.value); };

async function loadRun(id, quiet) {
  RUN_ID = id;
  const data = await api(`/api/runs/${id}`);
  if (data.state !== "done") return waitFor(id, data);
  RUN = data;
  history.replaceState(null, "", "#" + id);
  closeSource();
  render();
  const sel = $("#runsel");
  sel.value = id;
  sel.title = id;
  if (!quiet) refreshRuns(id);
}

async function waitFor(id, first) {
  const led = $("#ledger");
  let d = first;
  while (d.state === "running") {
    const p = d.progress || {};
    const pct = p.total ? Math.round((100 * p.done) / p.total) : 8;
    led.innerHTML = `<div class="progress"><span title="${esc(id)}">${esc(runLabel(id))}</span>: ${esc(p.step || "starting")}…<div class="bar"><i style="width:${pct}%"></i></div>
      <span class="muted">Free-tier rate limits apply. It waits rather than guesses.</span></div>`;
    await new Promise((r) => setTimeout(r, 1500));
    d = await api(`/api/runs/${id}`);
  }
  if (d.state === "failed") {
    led.innerHTML = `<div class="empty"><p>That run failed.</p><p class="sub">${esc(d.error)}</p></div>`;
    return;
  }
  return loadRun(id);
}

/* ------------------------------------------------------------ render */
function render() {
  const env = RUN.envelope;
  const kids = Object.values(RUN.children || {});
  CHILD = Object.fromEntries(kids.map((e) => [e.specialist, e]));
  FIND = {};
  for (const e of [...kids, env]) for (const f of e.findings) FIND[f.id] = f;
  HOLDS = Object.fromEntries(env.hold_points.map((h) => [h.id, h]));
  const lev = env.specialist === "bid_leveler" ? env : CHILD.bid_leveler;
  VENDORS = Object.fromEntries(((lev && lev.result.bids) || []).map((b) => [b.bid_id, b.vendor]));

  renderStatus();
  renderTray(env);
  renderFoot();
  $("#tbrev").textContent = String.fromCharCode(65 + Math.min(25, RUN.revision || 0));

  let html = trapBanner();
  if (env.specialist === "bid_leveler") html += renderLeveler(env);
  else if (env.specialist === "compliance") html += renderCompliance(env);
  else if (env.specialist === "delivery_risk") html += renderDelivery(env);
  else if (env.specialist === "chain") html += renderChain(env);
  else html += holdsBox(env) + renderRows(env.findings);
  if (env.skipped && env.skipped.length)
    html += `<div class="section"><h2>Not read <small>said instead of guessed</small></h2><table class="lt"><tbody>${env.skipped.map((s) => `<tr><td>${txt(s)}</td></tr>`).join("")}</tbody></table></div>`;
  const led = $("#ledger");
  led.innerHTML = html;
  bind(led);
}

function renderStatus() {
  const s = RUN.status || {};
  const env = RUN.envelope;
  const parts = [];
  parts.push(s.receipts
    ? `<span class="sc ${s.receipts_verified === s.receipts ? "ok" : ""}" title="Receipts whose quote was found in the source">Receipts <b>${s.receipts_verified}/${s.receipts}</b> verified</span>`
    : `<span class="sc">Receipts: none</span>`);
  parts.push(!s.skeptic_ran
    ? `<span class="sc" title="The skeptic pass did not run on this run's findings">Skeptic: off</span>`
    : !s.skeptic_objected ? `<span class="sc">Skeptic: no objections</span>`
    : `<span class="sc ${s.skeptic_upheld ? "sk" : ""}">Skeptic objected <b>${s.skeptic_objected}</b> · upheld <b>${s.skeptic_upheld}</b></span>`);
  const n = s.open_holds ?? env.hold_points.filter((h) => h.status === "open").length;
  parts.push(n ? `<button class="sc hold" id="holdbtn" type="button">${plural(n, "hold point")} open</button>` : `<span class="sc ok">No hold points open</span>`);
  parts.push(`<span class="sc dim">${esc(NAMES[env.specialist] || env.specialist)} · ${esc(env.status)}</span>`);
  $("#status").innerHTML = parts.join("");
  if ($("#holdbtn")) $("#holdbtn").onclick = () => $("#holds")?.scrollIntoView({ block: "start", behavior: "smooth" });
}

function renderTray(env) {
  $("#inputs").innerHTML = env.inputs.length ? `<h2>Inputs</h2>` + env.inputs.map((i) => {
    const warn = i.untranscribed_pages.length ? ` · <span class="warn">p.${i.untranscribed_pages.join(",")} unread</span>`
      : i.vision_pages.length ? ` · <span class="warn">p.${i.vision_pages.join(",")} by vision</span>` : "";
    return `<button class="file" type="button" data-doc="${esc(i.doc_id)}" title="${esc(i.filename)}"><span class="fn">${esc(i.filename)}</span><span class="role">${esc(i.role)}</span><span class="meta">${plural(i.pages, "page")} · ${esc(i.kind)}${warn}</span></button>`;
  }).join("") : "";
  const outs = Object.entries(env.outputs || {});
  $("#outputs").innerHTML = outs.length ? `<h2>Outputs</h2>` + outs.map(([k, v]) => {
    const segs = v.split(/[\\/]/), name = segs.pop(), rid = segs.length >= 2 ? segs[segs.length - 2] : env.run_id;
    const label = k.replace(/_(html|md|xlsx|csv|json)$/, "").replace(/_/g, " ");
    return `<a class="file" href="/api/runs/${esc(rid)}/file/${encodeURIComponent(name)}" target="_blank" rel="noopener" title="${esc(name)}"><span class="fn">${esc(label.charAt(0).toUpperCase() + label.slice(1))}</span><span class="role">${esc(name.split(".").pop())}</span></a>`;
  }).join("") : "";
  $("#trapbox").hidden = env.specialist !== "bid_leveler" || !env.result.bids;
  bind($("#tray"));
}

function renderFoot() {
  const m = RUN.metrics || RUN.envelope.metrics;
  const k = (n) => (n / 1000).toFixed(1) + "k";
  const models = (m.models || []).map((x) => x.replace(/^[a-z0-9_-]+:/i, "")).join(", ") || "no model";
  const ref = m.list_price_reference_usd || 0;
  const refTxt = ref < 0.1 ? ref.toFixed(3) : ref.toFixed(2);
  $("#metrics").innerHTML = `${esc(models)} · ${plural(m.calls, "call")} · ${k(m.tokens_in)} in / ${k(m.tokens_out)} out · ${Math.round(m.seconds)} s · $${(m.cost_usd || 0).toFixed(2)} paid (about $${refTxt} at list price, reference only)`;
  $("#metrics").title = m.list_price_reference_note || "";
}

/* ---------- small pieces */
function chips(receipts) {
  return (receipts || []).map((r) => {
    const loc = r.page_or_row.includes("!") ? r.page_or_row : "p." + r.page_or_row;
    const title = `${r.doc_id} ${loc}${r.verified ? " · verified " + r.match_score : " · not verified"}${r.note ? " · " + r.note : ""}\n“${r.quote}”`;
    return `<button type="button" class="chip ${r.verified ? "" : "bad"}" data-doc="${esc(r.doc_id)}" data-loc="${esc(r.page_or_row)}" data-q="${esc(r.quote)}" title="${esc(title)}">${esc(r.doc_id)} ${esc(loc)}</button>`;
  }).join("");
}
function stamps(f) {
  let s = "";
  if (f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open") s += ` <button type="button" class="stamp hold" data-hold="${esc(f.hold_point_id)}">Hold point</button>`;
  if (f.skeptic === "objects") s += ` <span class="stamp sk">Skeptic objects</span>`;
  return s;
}
function conf(f) {
  return `<span class="conf ${f.confidence < 0.75 ? "low" : ""}" title="${esc(Object.entries(f.confidence_parts || {}).map(([a, b]) => a + " " + b).join(" · "))}">${f.confidence.toFixed(2)}</span>`;
}
function fact(k, v, cls = "", title = "") {
  return `<div class="fact"${title ? ` title="${esc(title)}"` : ""}><span class="k">${k}</span><span class="v ${cls}">${v}</span></div>`;
}
function decision(stamp, sentence, facts, extra = "") {
  return `<section class="decision"><div class="verdict">${stamp}<h1>${sentence}</h1></div>${facts.length || extra ? `<div class="facts">${facts.join("")}${extra}</div>` : ""}</section>`;
}
const HOLD_STAMP = '<button type="button" class="stamp hold big" data-hold="">Hold</button>';
const OK_STAMP = (w = "Verified") => `<span class="stamp ok big">${w}</span>`;

function trapBanner() {
  const t = RUN.trap;
  if (!t) return "";
  if (!t.result) return `<div class="trapbanner"><span class="stamp">Trap planted</span><span>${txt(t.trap.description)} Checking…</span></div>`;
  const ok = t.result.caught;
  return `<div class="trapbanner">${ok ? '<span class="stamp ok">Caught</span>' : '<span class="stamp hold">Missed</span>'}
    <span>${txt(t.trap.description)}<br><span class="muted">${txt(t.result.why)}.${ok ? "" : " That one got past. It goes in the scorecard."}</span></span></div>`;
}

/* ---------- leveling: decision strip + ledger */
function levDecision(lev, openN, extra) {
  const R = lev.result, rec = R.recommendation || {};
  const bid = R.bids.find((b) => b.bid_id === rec.bid_id) || R.bids.find((b) => b.vendor === rec.vendor);
  const chosen = rec.status === "recommended" || rec.status === "chosen_by_human";
  const todo = openN ? ` ${plural(openN, "hold point")} to clear before you sign.` : " Nothing open.";
  let stamp, sentence;
  if (chosen) {
    stamp = OK_STAMP(rec.status === "recommended" ? "Verified" : "Chosen by you");
    sentence = `Recommended: ${txt(rec.vendor)}.${openN ? todo : ""}`;
  } else {
    stamp = HOLD_STAMP;
    sentence = rec.vendor ? `Provisional pick: ${txt(rec.vendor)}.${todo}` : `No pick yet.${todo}`;
  }
  const facts = [];
  if (bid) {
    const mism = bid.arith === "mismatch";
    facts.push(fact("Vendor", txt(bid.vendor), "name"));
    facts.push(fact("Stated total", money(bid.stated_total)));
    facts.push(fact("Sum of lines", money(bid.lines_sum) + (mism ? " ≠" : ""), mism ? "flag" : "", "Added up in Python from the bid's own lines"));
    facts.push(fact("Leveled", range(bid.leveled_low, bid.leveled_high)));
    const lt = rec.lead_time || bid.lead_time;
    if (lt) facts.push(fact("Delivery", lt.low === lt.high ? `${lt.low} wk` : `${lt.low}–${lt.high} wk`));
    const mine = lev.findings.filter((f) => f.subject === bid.bid_id || String(f.subject).startsWith(bid.bid_id + ":"));
    if (mine.length) {
      const low = Math.min(...mine.map((f) => f.confidence));
      facts.push(fact("Confidence", low.toFixed(2), low < 0.75 ? "flag" : "", `Lowest of the ${mine.length} findings on this bid`));
    }
  }
  return decision(stamp, sentence, facts, extra);
}

function cellHtml(m, f) {
  let main, st = "";
  if (m.status === "included" && m.price && m.priced_as !== "option") main = money(m.price);
  else if (m.priced_as === "option" && m.price) { main = ST[m.status] || m.status; st = `option ${money(m.price)}`; }
  else if (m.status === "included") main = m.priced_as === "lump" ? "in lump sum" : "included";
  else main = ST[m.status] || m.status;
  const held = f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open" ? '<span class="tag held">held</span>' : "";
  const ruled = m.effective && m.effective !== m.status ? `<span class="ruled">ruled: ${esc(ST[m.effective] || m.effective)}</span>` : "";
  return `${main}${held}${st ? `<span class="st">${st}</span>` : ""}${ruled}`;
}

function levLedger(lev) {
  const R = lev.result, bids = R.bids;
  let h = `<table class="lt ledger-t"><thead><tr><th>#</th><th>Scope item</th>${bids.map((b) => `<th class="vend">${txt(b.vendor)}<span class="sub">${esc(b.bid_id)}${b.rank ? " · rank " + b.rank : ""}</span></th>`).join("")}</tr></thead><tbody>`;
  for (const s of R.scope) {
    h += `<tr><td class="sid">${esc(s.id)}</td><td class="item">${txt(s.name)}${s.critical ? '<span class="crit">critical</span>' : ""}</td>`;
    for (const b of bids) {
      const m = R.matrix[b.bid_id][s.id];
      const f = FIND[m.finding_id] || {};
      h += `<td class="cell ${esc(m.status)}" tabindex="0" data-f="${esc(m.finding_id)}" title="${esc(fixPoss(f.claim || ""))}">${cellHtml(m, f)}</td>`;
    }
    h += `</tr>`;
  }
  const row = (label, fn, cls = "") => `<tr class="sum ${cls}"><td></td><td class="k">${label}</td>${bids.map((b) => `<td class="num">${fn(b)}</td>`).join("")}</tr>`;
  const link = (id, inner) => `<span data-f="${esc(id)}" tabindex="0" style="cursor:pointer">${inner}</span>`;
  h += row("Stated total", (b) => link(`F-${b.bid_id}-total`, money(b.stated_total)), "first");
  h += row("Sum of lines", (b) => link(`F-${b.bid_id}-arith`, b.arith === "mismatch" ? `<span class="flag">${money(b.lines_sum)} ≠</span>` : money(b.lines_sum)));
  h += row("Leveled", (b) => link(`F-${b.bid_id}-leveled`, range(b.leveled_low, b.leveled_high)), "lev");
  h += row("Unpriced gaps", (b) => (b.unpriced_gaps && b.unpriced_gaps.length ? `<span class="flag">${esc(b.unpriced_gaps.join(", "))}</span>` : "0"));
  h += row("Lead time", (b) => (b.lead_time ? (b.lead_time.low === b.lead_time.high ? `${b.lead_time.low} wk` : `${b.lead_time.low}–${b.lead_time.high} wk`) : "—"));
  return h + `</tbody></table>`;
}

function renderRows(findings, title, sub = "", ids = true) {
  if (!findings.length) return "";
  const vend = (f) => VENDORS[String(f.subject).split(":")[0]] || f.values?.vendor || "";
  return `<div class="section">${title ? `<h2>${esc(title)}${sub ? ` <small>${esc(sub)}</small>` : ""}</h2>` : ""}<table class="lt"><tbody>${findings.map((f) =>
    `<tr data-f="${esc(f.id)}">${ids ? `<td class="sid">${esc(f.id.replace(/^F-/, ""))}</td>` : ""}<td class="claim">${txt(f.claim)}${stamps(f)}</td><td>${chips(f.receipts)}</td><td class="num">${conf(f)}</td></tr>`).join("")}</tbody></table></div>`;
}

function renderLeveler(env) {
  if (!env.result.bids || !env.result.bids.length) return holdsBox(env) + renderRows(env.findings, "Findings");
  const openN = env.hold_points.filter((x) => x.status === "open").length;
  const conds = env.findings.filter((f) => ["condition", "lead_time", "arithmetic", "vendor"].includes(f.kind));
  return levDecision(env, openN) + levLedger(env) + holdsBox(env) +
    renderRows(conds, "Conditions and fine print", "validity, payment, escalation, freight, warranty, taxes");
}

/* ---------- compliance */
function renderCompliance(env) {
  const S = env.result.summary || {};
  const openN = env.hold_points.filter((x) => x.status === "open").length;
  const who = env.result.vendor ? `${txt(env.result.vendor)} submittal` : "Submittal";
  const sentence = `${who}: ${S.complies || 0} of ${S.requirements || 0} requirements comply.${openN ? ` ${plural(openN, "hold point")} to clear before you approve.` : ""}`;
  const facts = [fact("Complies", S.complies || 0), fact("Deviates", S.deviates || 0, S.deviates ? "flag" : ""), fact("Missing", S.missing || 0, S.missing ? "flag" : ""), fact("Unclear", S.unclear || 0)];
  let h = decision(openN ? HOLD_STAMP : OK_STAMP(), sentence, facts);
  const reqs = env.findings.filter((f) => f.kind === "requirement");
  h += `<table class="lt fixed"><colgroup><col style="width:64px"><col><col style="width:96px"><col style="width:21%"><col style="width:21%"><col style="width:56px"></colgroup><thead><tr><th>Clause</th><th>Requirement</th><th>Status</th><th>Spec</th><th>Submittal</th><th class="num">Conf.</th></tr></thead><tbody>`;
  for (const f of reqs) {
    const cls = { complies: "included", deviates: "excluded", missing: "not_mentioned", unclear: "ambiguous" }[f.status] || "";
    const spec = f.receipts.filter((r) => r.doc_id === f.values.spec_doc);
    const sub = f.receipts.filter((r) => r.doc_id !== f.values.spec_doc);
    const nums = f.values.compare ? `<br><span class="mono muted" style="font-size:12px">${esc(f.values.compare)}</span>` : "";
    h += `<tr data-f="${esc(f.id)}"><td class="sid">${esc(f.values.clause || "")}</td><td class="claim">${txt(f.claim)}${nums}${stamps(f)}</td>
      <td class="cell ${cls}" style="text-align:left">${esc(f.status)}</td><td>${chips(spec)}</td><td>${chips(sub) || '<span class="muted mono" style="font-size:12px">nothing found</span>'}</td><td class="num">${conf(f)}</td></tr>`;
  }
  return h + `</tbody></table>` + holdsBox(env, "Before you approve") + renderRows(env.findings.filter((f) => f.kind !== "requirement"), "Other findings");
}

/* ---------- delivery */
function renderDelivery(env) {
  const risks = env.findings.filter((f) => f.kind === "delivery_risk");
  const maps = env.findings.filter((f) => f.kind === "column_map");
  const late = risks.filter((f) => f.status === "late").length, atRisk = risks.filter((f) => f.status === "at_risk").length;
  const openN = env.hold_points.filter((x) => x.status === "open").length;
  const sentence = `${late} late and ${atRisk} at risk of ${plural(risks.length, "item")}, as of ${esc(env.result.as_of_date || "today")}.`;
  const facts = (env.result.assumptions || []).map((a) => fact(esc(a.name), `${a.low}–${a.high} ${esc(a.unit)}`, "", "Assumption, not data"));
  let h = decision(openN || late || atRisk ? HOLD_STAMP : OK_STAMP(), sentence, facts);
  h += `<table class="lt"><thead><tr><th>#</th><th>Item</th><th>Need by</th><th>Arrives</th><th class="num">Buffer (days)</th><th>Why it ranks here</th><th>Rows</th></tr></thead><tbody>`;
  risks.forEach((f, i) => {
    const v = f.values;
    const cls = f.status === "late" || f.status === "at_risk" ? "excluded" : "included";
    h += `<tr data-f="${esc(f.id)}"><td class="sid">${i + 1}</td><td class="claim"><b>${txt(v.item || f.subject)}</b><br><span class="muted" style="font-size:13px">${txt(v.vendor || "")} ${esc(v.po || "")}</span>${stamps(f)}</td>
      <td class="mono" style="font-size:12px">${esc(v.need_by || "")}</td><td class="mono" style="font-size:12px">${esc(v.arrive_best || "")}<br>${esc(v.arrive_worst || "")}</td>
      <td class="cell ${cls}">${v.buffer_best ?? ""} to ${v.buffer_worst ?? ""}<span class="st">${esc(String(f.status).replace(/_/g, " "))}</span></td><td style="font-size:14px">${txt((v.reasons || []).join(" "))}${v.action ? `<br><i>${txt(v.action)}</i>` : ""}</td><td>${chips(f.receipts)}</td></tr>`;
  });
  h += `</tbody></table>` + holdsBox(env);
  if (maps.length) h += renderRows(maps, "Column mapping", "your headers to our fields");
  return h;
}

/* ---------- chain: decision strip, leveling ledger, hold points */
function renderChain(env) {
  const R = env.result;
  const openN = env.hold_points.filter((x) => x.status === "open").length;
  const runs = `<div class="pop"><button class="btn" type="button" id="runsbtn" aria-expanded="false" aria-controls="runsmenu">Runs</button>
    <div class="pop-menu" id="runsmenu" hidden>${(R.steps || []).map((s) => `<button type="button" data-run="${esc(s.run_id)}" title="${esc(s.run_id)}"><span>${esc(NAMES[s.specialist] || s.specialist)}</span><span class="n">${s.open_holds ? s.open_holds + " held" : esc(s.status)}</span><span class="rid">${esc(s.run_id)}</span></button>`).join("")}</div></div>`;
  const lev = CHILD.bid_leveler;
  let h = lev && lev.result.bids && lev.result.bids.length
    ? levDecision(lev, openN, runs) + levLedger(lev)
    : decision(openN ? HOLD_STAMP : OK_STAMP(), txt(R.headline || ""), [], runs);
  h += holdsBox(env);
  const steps = env.findings.filter((f) => f.kind === "handoff" || f.kind === "disagreement" || f.kind === "recommendation");
  return h + renderRows(steps, "Steps", "", false);
}

/* ---------- hold points */
function holdVendor(h) {
  for (const fid of h.blocking || []) {
    const f = FIND[fid];
    if (!f) continue;
    if (f.values && f.values.vendor) return f.values.vendor;
    const v = VENDORS[String(f.subject).split(":")[0]];
    if (v) return v;
  }
  const comp = RUN.envelope.specialist === "compliance" ? RUN.envelope : CHILD.compliance;
  if (h.specialist === "compliance" && comp && comp.result.vendor) return comp.result.vendor;
  for (const v of Object.values(VENDORS)) if ((h.question_for_human || "").includes(v)) return v;
  return "—";
}
function oneLine(q) {
  return fixPoss(String(q || "").split(" • ")[0]).replace(/:\s*$/, ".").trim();
}
function holdsBox(env, label = "Before you sign") {
  const hs = env.hold_points.slice().sort((a, b) => (a.status === b.status ? 0 : a.status === "open" ? -1 : 1));
  const body = hs.length ? hs.map(holdRow).join("") : `<p class="none">No hold points.</p>`;
  return `<section class="bys" id="holds"><h2>${esc(label)}</h2>${body}</section>`;
}
function holdRow(h) {
  const open = h.status === "open";
  const vendor = holdVendor(h);
  const q = oneLine(h.question_for_human);
  const blocked = (h.blocking || []).map((id) => FIND[id]).filter(Boolean);
  const recs = h.receipts && h.receipts.length ? h.receipts : blocked.flatMap((f) => f.receipts).slice(0, 6);
  const n = recs.length;
  const ev = `<div class="hev" id="ev-${esc(h.id)}" hidden>
      ${fixPoss(h.question_for_human).length > q.length + 2 ? `<p class="full">${txt(h.question_for_human.split(" • ")[0])}</p>` : ""}
      ${blocked.map((f) => `<div class="ev" data-f="${esc(f.id)}"><span class="fid">${esc(f.id)}</span><span>${txt(f.claim)}</span>${conf(f)}</div>`).join("")}
      ${n ? `<div class="chips">${chips(recs)}</div>` : ""}
      ${open ? `<input class="field" placeholder="Note for the audit log (optional)" id="note-${esc(h.id)}" aria-label="Note for ${esc(h.id)}">` : ""}
    </div>`;
  return `<div class="hrow ${esc(h.status)}" id="hold-${esc(h.id)}">
    <span class="hid">${esc(h.id)}</span>
    <span class="hv" title="${esc(fixPoss(vendor))}">${txt(vendor)}</span>
    <span class="hq" title="${esc(fixPoss(h.question_for_human))}">${esc(q)}</span>
    <button class="rct" type="button" aria-expanded="false" data-ev="${esc(h.id)}">${n ? plural(n, "receipt") : "Details"}</button>
    <div class="hopts">${open
      ? h.options.map((o) => `<button class="btn" type="button" data-hold="${esc(h.id)}" data-choice="${esc(o)}">${esc(o)}</button>`).join("")
      : `<span class="stamp ok">Released: ${esc(h.resolution)}</span>${h.resolved_by ? ` <span class="muted mono" style="font-size:12px">${esc(h.resolved_by)}</span>` : ""}`}</div>
    ${ev}
  </div>`;
}

/* ------------------------------------------------------------ interactions */
function bind(root) {
  root.querySelectorAll(".chip").forEach((c) => (c.onclick = (e) => { e.stopPropagation(); openSource(c.dataset.doc, c.dataset.loc, c.dataset.q); }));
  root.querySelectorAll("[data-f]").forEach((c) => {
    c.onclick = (e) => { e.stopPropagation(); selectFinding(c.dataset.f, c); };
    c.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectFinding(c.dataset.f, c); } };
  });
  root.querySelectorAll(".stamp.hold[data-hold]").forEach((s) => (s.onclick = (e) => { e.stopPropagation(); goHold(s.dataset.hold); }));
  root.querySelectorAll("button.file[data-doc]").forEach((b) => (b.onclick = () => openSource(b.dataset.doc, "1", "")));
  root.querySelectorAll("[data-run]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); loadRun(a.dataset.run); }));
  root.querySelectorAll("button[data-choice]").forEach((b) => (b.onclick = () => resolveHold(b.dataset.hold, b.dataset.choice)));
  root.querySelectorAll(".rct").forEach((b) => (b.onclick = () => {
    const ev = document.getElementById("ev-" + b.dataset.ev);
    ev.hidden = !ev.hidden;
    b.setAttribute("aria-expanded", String(!ev.hidden));
  }));
  const rb = root.querySelector("#runsbtn");
  if (rb) rb.onclick = (e) => {
    e.stopPropagation();
    const m = $("#runsmenu");
    m.hidden = !m.hidden;
    rb.setAttribute("aria-expanded", String(!m.hidden));
  };
}
document.addEventListener("click", (e) => {
  const m = $("#runsmenu");
  if (m && !m.hidden && !e.target.closest(".pop")) { m.hidden = true; $("#runsbtn")?.setAttribute("aria-expanded", "false"); }
});

function goHold(id) {
  const row = id && document.getElementById("hold-" + id);
  const target = row || $("#holds");
  if (!target) return;
  target.scrollIntoView({ block: "center", behavior: "smooth" });
  if (row) {
    const ev = document.getElementById("ev-" + id);
    if (ev && ev.hidden) row.querySelector(".rct")?.click();
  }
}

function selectFinding(id, el) {
  const f = FIND[id];
  if (!f) return;
  SEL = id;
  document.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel"));
  if (el && el.classList) el.classList.add("sel");
  const parts = Object.entries(f.confidence_parts || {}).map(([k, v]) => `${k} ${v}`).join(" · ");
  $("#srcfind").innerHTML = `<div>${txt(f.claim)}${stamps(f)}</div>
    <div class="parts">${esc(f.id)} · confidence ${f.confidence.toFixed(2)} = ${esc(parts)} · skeptic ${esc(String(f.skeptic).replace(/_/g, " "))}${f.source_mode === "vision" ? " · vision page, capped" : ""}</div>
    ${f.receipts.length > 1 ? `<div>${chips(f.receipts)}</div>` : ""}`;
  bind($("#srcfind"));
  if (f.receipts.length) openSource(f.receipts[0].doc_id, f.receipts[0].page_or_row, f.receipts[0].quote, true);
  else {
    $("#srcname").textContent = "No source page";
    $("#srcpages").innerHTML = "";
    $("#srcnote").innerHTML = "";
    $("#srcbody").innerHTML = "This is an absence or a computed value, so there is no quote to show.";
    showSource();
  }
}

function showSource() {
  $("#frame").classList.add("src-open");
  $("#source").setAttribute("aria-hidden", "false");
}
function closeSource() {
  $("#frame").classList.remove("src-open");
  $("#source").setAttribute("aria-hidden", "true");
  $("#srcfind").innerHTML = "";
  document.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel"));
}
$("#srcclose").onclick = closeSource;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSource(); });

const DOCS = {};
async function openSource(docId, loc, quote, keepFinding) {
  if (!RUN_ID) return;
  if (!keepFinding) $("#srcfind").innerHTML = "";
  const key = RUN_ID + "/" + docId;
  if (!DOCS[key]) {
    try { DOCS[key] = await api(`/api/runs/${RUN_ID}/doc/${encodeURIComponent(docId)}`); }
    catch (e) {
      $("#srcname").textContent = docId;
      $("#srcpages").innerHTML = "";
      $("#srcbody").textContent = `${docId} isn't in this run's files.`;
      showSource();
      return;
    }
  }
  const doc = DOCS[key];
  let page = doc.pages[0];
  const m = /^(?:(.+)!)?R(\d+)$/.exec(loc || "");
  if (m) page = doc.pages.find((p) => !m[1] || (p.label || "").toLowerCase() === m[1].toLowerCase()) || page;
  else page = doc.pages.find((p) => String(p.n) === String(loc)) || page;
  $("#srcname").textContent = doc.filename;
  $("#srcname").title = doc.filename;
  $("#srcpages").innerHTML = doc.pages.length > 1 ? doc.pages.map((p) => `<button type="button" class="${p === page ? "on" : ""}" data-n="${p.n}">${p.label ? esc(p.label) : "p." + p.n}</button>`).join("") : "";
  $("#srcpages").querySelectorAll("button").forEach((b) => (b.onclick = () => openSource(docId, b.dataset.n, quote, true)));
  const note = page.source_mode === "vision" ? "This page is a scan, read by vision. Anything resting on it is capped at 0.70 and held for you."
    : page.source_mode === "needs_transcription" ? `Page ${page.n} is a faint scan that could not be read. Held for you.` : "";
  $("#srcnote").innerHTML = note ? `<div class="src-note">${esc(note)}</div>` : "";
  let body = esc(page.text || "");
  const hit = highlight(page.text || "", quote, m ? m[2] : null);
  if (hit) body = esc(page.text.slice(0, hit[0])) + '<mark id="hl">' + esc(page.text.slice(hit[0], hit[1])) + "</mark>" + esc(page.text.slice(hit[1]));
  $("#srcbody").innerHTML = body || "Empty page.";
  showSource();
  const hl = $("#hl");
  if (hl) setTimeout(() => hl.scrollIntoView({ block: "center" }), 200);
}
function highlight(text, quote, row) {
  if (row) {
    const re = new RegExp(`^[^\\n]*!R${row}:[^\\n]*$`, "m");
    const mm = re.exec(text);
    if (mm) return [mm.index, mm.index + mm[0].length];
  }
  if (!quote) return null;
  const words = quote.replace(/[“”"]/g, "").split(/\s+/).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/-/g, "-?\\s*"));
  for (const n of [words.length, Math.min(8, words.length), Math.min(4, words.length)]) {
    for (let i = 0; i + n <= words.length; i += Math.max(1, n)) {
      const re = new RegExp(words.slice(i, i + n).join("[\\s\\W]+"), "i");
      const mm = re.exec(text);
      if (mm) return [mm.index, mm.index + mm[0].length];
      if (n === words.length) break;
    }
  }
  return null;
}

/* ------------------------------------------------------------ holds */
async function resolveHold(id, choice) {
  const note = document.getElementById("note-" + id)?.value || null;
  toast(`Released ${id}: ${choice}. Recomputing…`);
  const data = await api(`/api/runs/${RUN_ID}/holds/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ choice, note }) });
  RUN = data;
  render();
  goHold(id);
  refreshRuns(RUN_ID);
}

/* ------------------------------------------------------------ start runs */
async function startLevel(path, specialist = "bid_leveler") {
  if (!path) return toast("Type a folder path first, or drop a folder.");
  try {
    const r = await api("/api/level", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path, specialist }) });
    toast(`Started ${runLabel(r.run_id)}`);
    await loadRun(r.run_id);
  } catch (e) { toast(String(e.message || e), 6000); }
}
$("#go").onclick = () => startLevel($("#path").value.trim());
$("#gochain").onclick = () => startLevel($("#path").value.trim(), "chain");
$("#trap").onclick = async () => {
  if (!RUN_ID) return;
  $("#trap").disabled = true;
  try {
    const r = await api(`/api/runs/${RUN_ID}/plant-trap`, { method: "POST" });
    toast(r.planted + " Re-running.", 5000);
    await loadRun(r.run_id);
  } catch (e) { toast(String(e.message || e), 6000); }
  $("#trap").disabled = false;
};
const drop = $("#drop");
drop.onclick = () => $("#folder").click();
drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = async (e) => {
  e.preventDefault();
  drop.classList.remove("over");
  const files = [];
  const walk = async (entry, path) => {
    if (entry.isFile) files.push(await new Promise((r) => entry.file((f) => r([f, path + f.name]))));
    else if (entry.isDirectory) {
      const reader = entry.createReader();
      const ents = await new Promise((r) => reader.readEntries(r));
      for (const en of ents) await walk(en, path + entry.name + "/");
    }
  };
  for (const it of e.dataTransfer.items) { const en = it.webkitGetAsEntry && it.webkitGetAsEntry(); if (en) await walk(en, ""); }
  uploadFiles(files);
};
$("#folder").onchange = (e) => uploadFiles([...e.target.files].map((f) => [f, f.webkitRelativePath || f.name]));
async function uploadFiles(pairs) {
  if (!pairs.length) return;
  const fd = new FormData();
  for (const [f, p] of pairs) { fd.append("files", f); fd.append("paths", p); }
  toast(`Uploading ${plural(pairs.length, "file")}…`);
  try { const r = await api("/api/upload", { method: "POST", body: fd }); await loadRun(r.run_id); }
  catch (e) { toast(String(e.message || e), 6000); }
}

/* ------------------------------------------------------------ boot */
window.addEventListener("unhandledrejection", (e) => toast("Error: " + (e.reason?.message || e.reason), 8000));
window.addEventListener("error", (e) => toast("Error: " + e.message, 8000));
window.addEventListener("hashchange", () => { const id = location.hash.slice(1); if (id && id !== RUN_ID) loadRun(id); });
refreshRuns().then(() => { const id = location.hash.slice(1); if (id) loadRun(id); });
