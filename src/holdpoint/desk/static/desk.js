const $ = (s, root = document) => root.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "—" : "$" + Math.round(v).toLocaleString("en-US"));
const range = (lo, hi) => (lo === hi ? money(lo) : `${money(lo)}–${money(hi)}`);
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const weeks = (lt) => (!lt ? "" : lt.low === lt.high ? `${lt.low}` : `${lt.low}–${lt.high}`);
const poss = (name) => (/s$/i.test(name) ? `${name}'` : `${name}'s`);

const NAMES = { bid_leveler: "Bid leveling", compliance: "Compliance", delivery_risk: "Delivery risk", chain: "Chain" };
const PREFIX = { bid: "bid_leveler", com: "compliance", del: "delivery_risk", cha: "chain" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const SKEPTIC = { not_run: "not run", agrees: "agrees", objects: "objects", objection_unproven: "objected, not upheld" };

let RUN = null;
let RUN_ID = null;
let FIND = {};
let HOLDS = {};
let CHILD = {};
let PANE = null;
const DOCS = {};

function runLabel(id) {
  const m = /^([a-z]{3})-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(id || "");
  if (!m) return id;
  return `${NAMES[PREFIX[m[1]]] || m[1]}, ${+m[4]} ${MONTHS[+m[3] - 1]} ${m[5]}:${m[6]}`;
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()).slice(0, 300));
  return r.json();
}

function say(text, problem = false) {
  const m = $("#msg");
  m.textContent = text;
  m.classList.toggle("np", problem);
  clearTimeout(say.timer);
  if (text) say.timer = setTimeout(() => (m.textContent = ""), 8000);
}

/* runs */

async function refreshRuns(select) {
  const runs = (await api("/api/runs"))
    .filter((r) => !r.run_id.startsWith("_"))
    .sort((a, b) => b.run_id.slice(4).localeCompare(a.run_id.slice(4)));
  const sel = $("#runsel");
  sel.innerHTML = '<option value="">Choose a run</option>' +
    runs.map((r) => `<option value="${esc(r.run_id)}" title="${esc(r.run_id)}">${esc(runLabel(r.run_id))}</option>`).join("");
  sel.value = select || RUN_ID || "";
  sel.title = sel.value;
}

$("#runsel").onchange = (e) => e.target.value && loadRun(e.target.value);

async function loadRun(id) {
  RUN_ID = id;
  const data = await api(`/api/runs/${id}`);
  if (data.state !== "done") return waitFor(id, data);
  RUN = data;
  history.replaceState(null, "", "#" + id);
  closePane();
  render();
  $("#runsel").value = id;
  $("#runsel").title = id;
}

async function waitFor(id, first) {
  let d = first;
  while (d.state === "running") {
    const p = d.progress || {};
    const count = p.total ? ` (${p.done} of ${p.total})` : "";
    $("#col").innerHTML = `<p>Running ${esc(runLabel(id))}: ${esc(p.step || "starting")}${count}.</p>
      <p class="muted" style="margin-top:6px">Free-tier rate limits apply, so model calls run one at a time.</p>`;
    $("#status").textContent = "";
    await new Promise((r) => setTimeout(r, 1500));
    d = await api(`/api/runs/${id}`);
  }
  if (d.state === "failed") {
    $("#col").innerHTML = `<p class="np">${esc(runLabel(id))} failed.</p><p class="muted" style="margin-top:6px">${esc(d.error)}</p>`;
    return;
  }
  await refreshRuns(id);
  return loadRun(id);
}

/* page */

function render() {
  const env = RUN.envelope;
  const kids = Object.values(RUN.children || {});
  CHILD = Object.fromEntries(kids.map((e) => [e.specialist, e]));
  FIND = {};
  for (const e of [...kids, env]) for (const f of e.findings) FIND[f.id] = f;
  HOLDS = Object.fromEntries(env.hold_points.map((h) => [h.id, h]));

  let html = trapNotice();
  if (env.specialist === "bid_leveler") html += levelingView(env, env);
  else if (env.specialist === "chain") html += CHILD.bid_leveler ? levelingView(CHILD.bid_leveler, env) : verdict(esc(env.result.headline || ""), "");
  else if (env.specialist === "compliance") html += complianceView(env);
  else if (env.specialist === "delivery_risk") html += deliveryView(env);
  html += holdsView(env) + filesView(env);
  $("#col").innerHTML = html;
  bind($("#col"));
  statusLine();
}

function openHolds(env) {
  return env.hold_points.filter((h) => h.status === "open");
}

function needsPerson(n, tail = "before you sign") {
  if (!n) return "";
  return ` <span class="np">${n === 1 ? "1 question needs" : `${n} questions need`} a person ${tail}.</span>`;
}

function verdict(v1, v2) {
  return `<section class="verdict"><p class="v1">${v1}</p>${v2 ? `<p class="v2">${v2}</p>` : ""}</section>`;
}

function trapNotice() {
  const t = RUN.trap;
  if (!t) return "";
  if (!t.result) return `<p class="notice muted">Trap planted: ${esc(t.trap.description)} Checking.</p>`;
  return t.result.caught
    ? `<p class="notice muted">Trap caught. ${esc(t.trap.description)} ${esc(t.result.why)}.</p>`
    : `<p class="notice np">Trap missed. ${esc(t.trap.description)} ${esc(t.result.why)}.</p>`;
}

/* bid leveling */

function levelingView(lev, env) {
  const R = lev.result;
  if (!R.bids || !R.bids.length) return verdict("No bids could be leveled.", "");
  const rec = R.recommendation || {};
  const pick = R.bids.find((b) => b.bid_id === rec.bid_id) || R.bids.find((b) => b.vendor === rec.vendor);
  const n = openHolds(env).length;

  let v1;
  if (rec.status === "recommended") v1 = `Recommended: ${esc(rec.vendor)}.` + needsPerson(n, "first");
  else if (rec.status === "chosen_by_human") v1 = `Award to ${esc(rec.vendor)}, chosen by a person.` + needsPerson(n, "first");
  else if (rec.vendor) v1 = `Provisional pick: ${esc(rec.vendor)}.` + needsPerson(n);
  else v1 = "No pick yet." + needsPerson(n);

  let v2 = "";
  if (pick) {
    v2 = `Stated price ${money(pick.stated_total)}`;
    if (pick.arith === "mismatch") v2 += `, but the lines add to ${money(pick.lines_sum)}`;
    v2 += `. Leveled price ${range(pick.leveled_low, pick.leveled_high)}`;
    const lt = rec.lead_time || pick.lead_time;
    v2 += lt ? `, delivery in ${weeks(lt)} weeks.` : ".";
  }
  return verdict(v1, v2) + `<h2>Bid leveling</h2>` + ledger(lev, pick) + conditions(lev);
}

function scopeCell(m, f) {
  const st = m.effective || m.status;
  const held = f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open";
  let text;
  let cls = "";
  if (m.priced_as === "option" && m.price) {
    text = `option ${money(m.price)}`;
    if (st === "excluded") cls = "x";
  } else if (st === "included") {
    if (m.price && m.priced_as !== "lump") text = money(m.price);
    else { text = "lump sum"; cls = "muted"; }
  } else if (st === "excluded") { text = "excluded"; cls = "x"; }
  else if (st === "by_others") { text = "by others"; cls = "muted"; }
  else if (st === "not_mentioned") { text = "not mentioned"; cls = "nm"; }
  else if (st === "allowance") text = m.price ? `allowance ${money(m.price)}` : "allowance";
  else if (st === "ambiguous") text = "unclear";
  else text = esc(st);
  if (m.effective && m.effective !== m.status) text += " (ruled)";
  if (held) { cls = "x"; text += '<span class="held">held</span>'; }
  return { text, cls };
}

function ledger(lev, pick) {
  const R = lev.result;
  const bids = R.bids;
  let h = `<div class="sheet"><table class="grid frozen"><thead><tr><th class="rn">#</th><th class="item">Scope item</th>` +
    bids.map((b) => `<th class="v${pick && b.bid_id === pick.bid_id ? " pick" : ""}" title="${esc(b.bid_id)}">${esc(b.vendor)}</th>`).join("") +
    `</tr></thead><tbody>`;
  R.scope.forEach((s, i) => {
    h += `<tr><td class="rn">${i + 1}</td><td class="item" title="${esc(s.id + ": " + (s.description || s.name))}">${esc(s.name)}</td>`;
    for (const b of bids) {
      const m = R.matrix[b.bid_id][s.id];
      const f = FIND[m.finding_id] || {};
      const c = scopeCell(m, f);
      h += `<td class="c ${c.cls}" tabindex="0" data-f="${esc(m.finding_id)}" title="${esc(f.claim || "")}">${c.text}</td>`;
    }
    h += `</tr>`;
  });
  const total = (label, cls, cell) =>
    `<tr class="tot ${cls}"><td class="rn"></td><td class="item">${label}</td>` + bids.map(cell).join("") + `</tr>`;
  const cell = (fid, text, cls = "") =>
    FIND[fid] ? `<td class="c ${cls}" tabindex="0" data-f="${esc(fid)}">${text}</td>` : `<td class="c ${cls}">${text}</td>`;
  h += total("Stated total", "first", (b) => cell(`F-${b.bid_id}-total`, money(b.stated_total)));
  const sumCell = (b) => {
    if (b.arith !== "mismatch") return money(b.lines_sum);
    const hp = FIND[`F-${b.bid_id}-arith`]?.hold_point_id;
    const decided = hp && HOLDS[hp] && HOLDS[hp].status !== "open";
    return decided ? `${money(b.lines_sum)} ≠` : `<span class="np">${money(b.lines_sum)} ≠</span>`;
  };
  h += total("Sum of lines", "", (b) => cell(`F-${b.bid_id}-arith`, sumCell(b)));
  h += total("Leveled", "", (b) => cell(`F-${b.bid_id}-leveled`, range(b.leveled_low, b.leveled_high)));
  h += total("Lead time", "", (b) => cell(`F-${b.bid_id}-lead`, b.lead_time ? `${weeks(b.lead_time)} wk` : "—"));
  return h + `</tbody></table></div>`;
}

function conditions(lev) {
  const vendor = Object.fromEntries(lev.result.bids.map((b) => [b.bid_id, b.vendor]));
  const rows = lev.findings.filter((f) => f.kind === "condition");
  if (!rows.length) return "";
  const loud = (f) => f.values?.flag || (f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open");
  const flagged = rows.filter(loud).length;
  let h = `<h2>Conditions</h2><div class="sheet"><table class="grid" id="conds"><thead><tr><th class="rn">#</th><th>Bidder</th><th>Type</th><th>What it says</th></tr></thead><tbody>`;
  rows.forEach((f, i) => {
    const v = vendor[f.subject] || f.subject;
    const claim = f.claim.startsWith(v + ": ") ? f.claim.slice(v.length + 2) : f.claim;
    const held = f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open";
    const cls = held ? "x" : f.values?.flag ? "np" : "";
    h += `<tr class="${loud(f) ? "" : "quiet"}"><td class="rn">${i + 1}</td><td>${esc(v)}</td><td>${esc((f.values?.type || "other").replace(/_/g, " "))}</td>` +
      `<td class="l wide ${cls}" tabindex="0" data-f="${esc(f.id)}" title="${esc(claim)}">${esc(claim)}${held ? '<span class="held">held</span>' : ""}</td></tr>`;
  });
  h += `</tbody></table></div>`;
  const shown = flagged ? `Showing the ${flagged} that differ from the spec or need a person.` : "None differ from the spec.";
  return h + `<p class="under">${shown} <button class="link muted" type="button" id="allconds">Show all ${rows.length}</button></p>`;
}

/* compliance */

function complianceView(env) {
  const S = env.result.summary || {};
  const who = env.result.vendor ? `${esc(poss(env.result.vendor))} submittal` : "Submittal";
  const n = openHolds(env).length;
  const v1 = `${who}: ${plural(S.deviates || 0, "deviation")} and ${S.missing || 0} missing, in ${plural(S.requirements || 0, "requirement")}.`;
  const v2 = `${S.complies || 0} comply and ${S.unclear || 0} are unclear.` + needsPerson(n, "before you approve");
  const reqs = env.findings.filter((f) => f.kind === "requirement");
  let h = `<h2>Requirements</h2><div class="sheet"><table class="grid"><thead><tr><th class="rn">#</th><th>Clause</th><th>Requirement</th><th>Result</th><th>Evidence</th></tr></thead><tbody>`;
  reqs.forEach((f, i) => {
    const held = f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open";
    let cls = { deviates: "x", missing: "nm", complies: "muted" }[f.status] || "";
    if (held) cls = "x";
    const compare = f.values.compare ? ` (${f.values.compare})` : "";
    h += `<tr><td class="rn">${i + 1}</td><td class="mono">${esc(f.values.clause || "")}</td>` +
      `<td class="l wide" tabindex="0" data-f="${esc(f.id)}" title="${esc(f.claim + compare)}">${esc(f.claim)}</td>` +
      `<td class="l ${cls}" tabindex="0" data-f="${esc(f.id)}">${esc(f.status)}${held ? '<span class="held">held</span>' : ""}</td>` +
      `<td>${f.receipts.length ? `<button class="link muted" type="button" data-f="${esc(f.id)}">${plural(f.receipts.length, "receipt")}</button>` : '<span class="muted">none</span>'}</td></tr>`;
  });
  return verdict(v1, v2) + h + `</tbody></table></div>`;
}

/* delivery risk */

function deliveryView(env) {
  const risks = env.findings.filter((f) => f.kind === "delivery_risk");
  const late = risks.filter((f) => f.status === "late").length;
  const atRisk = risks.filter((f) => f.status === "at_risk").length;
  const v1 = `${late} late and ${atRisk} at risk, out of ${plural(risks.length, "item")}, as of ${esc(env.result.as_of_date || "today")}.` + needsPerson(openHolds(env).length, "to confirm");
  const assumed = (env.result.assumptions || []).map((a) => `${esc(String(a.name).replace(/_days$/, "").replace(/_/g, " "))} ${a.low}–${a.high} ${esc(a.unit)}`).join(", ");
  const v2 = assumed ? `Assumed ${assumed}. These are assumptions, not data.` : "";
  let h = `<h2>Items</h2><div class="sheet"><table class="grid"><thead><tr><th class="rn">#</th><th>Item</th><th>PO</th><th>Need by</th><th>Arrives</th><th class="num">Buffer, days</th><th>Next step</th></tr></thead><tbody>`;
  risks.forEach((f, i) => {
    const v = f.values;
    const cls = f.status === "late" || f.status === "at_risk" ? "x" : "";
    const arrives = v.arrive_best === v.arrive_worst ? v.arrive_best : `${v.arrive_best || ""} to ${v.arrive_worst || ""}`;
    h += `<tr><td class="rn">${i + 1}</td><td class="l wide" tabindex="0" data-f="${esc(f.id)}" title="${esc(f.claim)}">${esc(v.item || f.subject)}</td>` +
      `<td class="mono">${esc(v.po || "")}</td><td>${esc(v.need_by || "")}</td><td>${esc(arrives)}</td>` +
      `<td class="c ${cls}" tabindex="0" data-f="${esc(f.id)}">${v.buffer_best ?? ""} to ${v.buffer_worst ?? ""}${cls ? ` ${esc(f.status.replace(/_/g, " "))}` : ""}</td>` +
      `<td class="l wide" title="${esc(v.action || (v.reasons || []).join(" "))}">${esc(v.action || (v.reasons || []).join(" "))}</td></tr>`;
  });
  return verdict(v1, v2) + h + `</tbody></table></div>`;
}

/* needs a person */

function oneLine(q) {
  return String(q || "").split(" • ")[0].replace(/:\s*$/, ".").trim();
}

function holdReceipts(h) {
  if (h.receipts && h.receipts.length) return h.receipts;
  return (h.blocking || []).flatMap((id) => (FIND[id] ? FIND[id].receipts : [])).slice(0, 8);
}

function holdsView(env) {
  const open = openHolds(env);
  const done = env.hold_points.filter((h) => h.status !== "open");
  let h = `<h2>Needs a person (${open.length})</h2>`;
  if (!open.length) h += `<p class="muted">Nothing is waiting on a person.</p>`;
  else h += `<ol class="holds">${open.map((x, i) => holdRow(x, i + 1)).join("")}</ol>`;
  if (done.length) {
    h += `<details class="answered"><summary>Answered (${done.length})</summary><ol class="holds">` +
      done.map((x) => `<li class="hold done" title="${esc(x.id)}"><span class="n"></span><span class="q" title="${esc(x.question_for_human)}">${esc(oneLine(x.question_for_human))}</span>` +
        `<span class="muted">${esc(x.resolution || "")}${x.resolved_by ? `, ${esc(x.resolved_by)}` : ""}</span></li>`).join("") +
      `</ol></details>`;
  }
  return h;
}

function holdRow(h, n) {
  const recs = holdReceipts(h);
  return `<li class="hold" id="hold-${esc(h.id)}" title="${esc(h.id)}"><span class="n">${n}.</span>` +
    `<span class="q" title="${esc(h.question_for_human)}">${esc(oneLine(h.question_for_human))}</span>` +
    `<span class="opts">${h.options.map((o) => `<button class="link opt" type="button" data-hold="${esc(h.id)}" data-choice="${esc(o)}">${esc(o)}</button>`).join("")}</span>` +
    (recs.length ? `<button class="link muted" type="button" data-ev="${esc(h.id)}">${plural(recs.length, "receipt")}</button>` : "") +
    `</li>`;
}

async function answer(id, choice) {
  say(`Answering: ${choice}.`);
  const data = await api(`/api/runs/${RUN_ID}/holds/${id}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ choice }),
  });
  RUN = data;
  render();
  say(`Answered: ${choice}. Recomputed.`);
}

/* files */

function filesView(env) {
  const seen = new Set();
  const inputs = env.inputs.filter((i) => !seen.has(i.filename) && seen.add(i.filename)).map((i) => {
    const scan = i.vision_pages.length ? `, p.${i.vision_pages.join(",")} read from a scan` : "";
    return `<div class="row"><button class="link mono" type="button" data-doc="${esc(i.doc_id)}" title="${esc(i.filename)}">${esc(i.filename)}</button>` +
      `<span class="muted">${esc(i.role)}, ${plural(i.pages, "page")}${scan}</span></div>`;
  }).join("");
  const outputs = Object.values(env.outputs || {}).map((v) => {
    const segs = v.split(/[\\/]/);
    const name = segs.pop();
    const rid = segs.length >= 2 ? segs[segs.length - 2] : env.run_id;
    return `<div class="row"><a class="mono" href="/api/runs/${esc(rid)}/file/${encodeURIComponent(name)}" target="_blank" rel="noopener" title="${esc(name)}">${esc(name)}</a></div>`;
  }).join("");
  const runs = (env.result.steps || []).map((s) =>
    `<div class="row"><a href="#${esc(s.run_id)}" data-run="${esc(s.run_id)}">${esc(NAMES[s.specialist] || s.specialist)}</a><span class="muted mono">${esc(s.run_id)}</span></div>`).join("");
  const trap = env.specialist === "bid_leveler" && env.result.bids
    ? `<p class="trap"><button class="link" type="button" id="trap">Plant a trap</button> <span class="muted">Adds an exclusion to one bid's text, re-runs, and checks whether it gets caught.</span></p>`
    : "";
  return `<details class="files"><summary>Files</summary><div class="filecols">` +
    (inputs ? `<div><h3>Inputs</h3>${inputs}</div>` : "") +
    (outputs ? `<div><h3>Outputs</h3>${outputs}</div>` : "") +
    (runs ? `<div><h3>Runs in this chain</h3>${runs}</div>` : "") +
    `</div>${trap}</details>`;
}

/* status line */

function statusLine() {
  const s = RUN.status || {};
  const m = RUN.metrics || RUN.envelope.metrics;
  const parts = [];
  if (!s.receipts) parts.push("no receipts");
  else if (s.receipts_verified === s.receipts) parts.push(`${s.receipts} receipts verified`);
  else parts.push(`<span class="np">${s.receipts_verified} of ${s.receipts} receipts verified</span>`);
  if (!s.skeptic_ran) parts.push("skeptic off");
  else parts.push(s.skeptic_upheld ? `${plural(s.skeptic_upheld, "skeptic objection")} upheld` : "no skeptic objections upheld");
  const models = (m.models || []).map((x) => x.replace(/^[^:]+:/, "")).join(", ");
  if (models) parts.push(esc(models));
  parts.push(plural(m.calls, "call"));
  parts.push(`${Math.round(m.seconds)} s`);
  const ref = m.list_price_reference_usd || 0;
  const about = ref && ref < 0.005 ? "under $0.01" : `about $${ref.toFixed(2)}`;
  parts.push(`$${(m.cost_usd || 0).toFixed(2)} paid (${about} at list price)`);
  $("#status").innerHTML = parts.join(" · ");
  $("#status").title = m.list_price_reference_note || "";
}

/* source pane */

function bind(root) {
  root.querySelectorAll("[data-f]").forEach((el) => {
    el.onclick = () => openFinding(el.dataset.f, el.tagName === "TD" ? el : null);
    el.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.click(); }
    };
  });
  root.querySelectorAll("button[data-choice]").forEach((b) => (b.onclick = () => answer(b.dataset.hold, b.dataset.choice)));
  root.querySelectorAll("button[data-ev]").forEach((b) => (b.onclick = () => openHoldEvidence(b.dataset.ev)));
  root.querySelectorAll("button[data-doc]").forEach((b) => (b.onclick = () => openPane({ receipts: [{ doc_id: b.dataset.doc, page_or_row: "1", quote: "" }] })));
  root.querySelectorAll("a[data-run]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); loadRun(a.dataset.run); }));
  const all = $("#allconds", root);
  if (all) all.onclick = () => {
    const t = $("#conds");
    t.classList.toggle("all");
    all.textContent = t.classList.contains("all") ? "Show fewer" : `Show all ${t.tBodies[0].rows.length}`;
  };
  const trap = $("#trap", root);
  if (trap) trap.onclick = plantTrap;
}

function select(el) {
  document.querySelectorAll("td.sel").forEach((x) => x.classList.remove("sel"));
  if (el) el.classList.add("sel");
}

function openFinding(id, el) {
  const f = FIND[id];
  if (!f) return;
  select(el);
  const meta = `<span class="mono">${esc(f.id)}</span> · confidence ${f.confidence.toFixed(2)} · skeptic ${esc(SKEPTIC[f.skeptic] || f.skeptic)}` +
    (f.source_mode === "vision" ? " · read from a scan" : "");
  openPane({ claim: esc(f.claim), meta, receipts: f.receipts });
}

function openHoldEvidence(id) {
  const h = HOLDS[id];
  if (!h) return;
  select(null);
  openPane({ claim: esc(oneLine(h.question_for_human)), meta: `<span class="mono">${esc(h.id)}</span>`, receipts: holdReceipts(h) });
}

function openPane(ctx) {
  PANE = ctx;
  $("#body").classList.add("with-pane");
  $("#pane").hidden = false;
  $("#pclaim").innerHTML = ctx.claim ? `<div>${ctx.claim}</div>${ctx.meta ? `<div class="meta">${ctx.meta}</div>` : ""}` : "";
  const recs = ctx.receipts || [];
  $("#precs").innerHTML = recs.length > 1
    ? recs.map((r, i) => `<button class="link mono" type="button" data-i="${i}" title="${esc(r.quote)}">${esc(r.doc_id)} ${esc(loc(r))}</button>`).join("")
    : "";
  $("#precs").querySelectorAll("button").forEach((b) => (b.onclick = () => showReceipt(+b.dataset.i)));
  if (recs.length) showReceipt(0);
  else {
    $("#pfile").textContent = "No source";
    $("#ppages").innerHTML = "";
    $("#pnote").textContent = "";
    $("#ppaper").textContent = "There is no quote behind this. It is a computed value or something a document does not mention.";
  }
}

function closePane() {
  PANE = null;
  $("#pane").hidden = true;
  $("#body").classList.remove("with-pane");
  select(null);
}
$("#pclose").onclick = closePane;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePane(); });

function loc(r) {
  return r.page_or_row.includes("!") ? r.page_or_row : "p." + r.page_or_row;
}

async function showReceipt(i, pageOverride) {
  const r = PANE.receipts[i];
  $("#precs").querySelectorAll("button").forEach((b) => b.classList.toggle("on", +b.dataset.i === i));
  const key = RUN_ID + "/" + r.doc_id;
  if (!DOCS[key]) {
    try { DOCS[key] = await api(`/api/runs/${RUN_ID}/doc/${encodeURIComponent(r.doc_id)}`); }
    catch (e) {
      $("#pfile").textContent = r.doc_id;
      $("#ppaper").textContent = `${r.doc_id} is not among this run's files.`;
      return;
    }
  }
  const doc = DOCS[key];
  const row = /^(?:(.+)!)?R(\d+)$/.exec(r.page_or_row || "");
  let page = doc.pages[0];
  if (pageOverride) page = doc.pages.find((p) => String(p.n) === String(pageOverride)) || page;
  else if (row) page = doc.pages.find((p) => !row[1] || (p.label || "").toLowerCase() === row[1].toLowerCase()) || page;
  else page = doc.pages.find((p) => String(p.n) === String(r.page_or_row)) || page;

  $("#pfile").textContent = doc.filename;
  $("#pfile").title = doc.filename;
  $("#ppages").innerHTML = doc.pages.length > 1
    ? doc.pages.map((p) => `<button class="link${p === page ? " on" : ""}" type="button" data-n="${p.n}">${p.label ? esc(p.label) : "p." + p.n}</button>`).join("")
    : "";
  $("#ppages").querySelectorAll("button").forEach((b) => (b.onclick = () => showReceipt(i, b.dataset.n)));
  $("#pnote").textContent = page.source_mode === "vision"
    ? "This page is a scan read by the vision model, so anything from it is capped at 0.70 confidence and held for a person."
    : page.source_mode === "needs_transcription" ? `Page ${page.n} is a scan that could not be read, so it is held for a person.` : "";

  const text = page.text || "";
  const hit = highlight(text, r.quote, row ? row[2] : null);
  $("#ppaper").innerHTML = hit
    ? esc(text.slice(0, hit[0])) + '<mark id="hl">' + esc(text.slice(hit[0], hit[1])) + "</mark>" + esc(text.slice(hit[1]))
    : esc(text) || "Empty page.";
  const hl = $("#hl");
  if (hl) hl.scrollIntoView({ block: "center" });
}

function highlight(text, quote, row) {
  if (row) {
    const m = new RegExp(`^[^\\n]*!R${row}:[^\\n]*$`, "m").exec(text);
    if (m) return [m.index, m.index + m[0].length];
  }
  if (!quote) return null;
  const words = quote.replace(/[“”"]/g, "").split(/\s+/).filter(Boolean)
    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/-/g, "-?\\s*"));
  for (const n of [words.length, Math.min(8, words.length), Math.min(4, words.length)]) {
    for (let i = 0; i + n <= words.length; i += Math.max(1, n)) {
      const m = new RegExp(words.slice(i, i + n).join("[\\s\\W]+"), "i").exec(text);
      if (m) return [m.index, m.index + m[0].length];
      if (n === words.length) break;
    }
  }
  return null;
}

/* starting runs */

async function start(path) {
  try {
    const r = await api("/api/level", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, specialist: "chain" }),
    });
    say(`Started ${runLabel(r.run_id)}.`);
    await loadRun(r.run_id);
  } catch (e) {
    say(String(e.message || e), true);
  }
}

$("#runchain").onclick = () => {
  $("#chainform").hidden = false;
  $("#runchain").hidden = true;
  $("#addfolder").hidden = true;
  $("#path").value = localStorage.getItem("holdpoint.path") || "samples/project_alpha";
  $("#path").focus();
};
function hideChainForm() {
  $("#chainform").hidden = true;
  $("#runchain").hidden = false;
  $("#addfolder").hidden = false;
}
$("#cancel").onclick = hideChainForm;
$("#chainform").onsubmit = (e) => {
  e.preventDefault();
  const path = $("#path").value.trim();
  if (!path) return;
  localStorage.setItem("holdpoint.path", path);
  hideChainForm();
  start(path);
};

async function plantTrap() {
  const b = $("#trap");
  b.disabled = true;
  try {
    const r = await api(`/api/runs/${RUN_ID}/plant-trap`, { method: "POST" });
    say(`${r.planted} Re-running.`);
    await loadRun(r.run_id);
  } catch (e) {
    say(String(e.message || e), true);
  }
}

$("#addfolder").onclick = () => $("#folder").click();
$("#folder").onchange = (e) => upload([...e.target.files].map((f) => [f, f.webkitRelativePath || f.name]));

const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
document.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
document.addEventListener("drop", async (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  const files = [];
  const walk = async (entry, path) => {
    if (entry.isFile) files.push(await new Promise((r) => entry.file((f) => r([f, path + f.name]))));
    else if (entry.isDirectory) {
      const entries = await new Promise((r) => entry.createReader().readEntries(r));
      for (const child of entries) await walk(child, path + entry.name + "/");
    }
  };
  for (const item of e.dataTransfer.items) {
    const entry = item.webkitGetAsEntry && item.webkitGetAsEntry();
    if (entry) await walk(entry, "");
  }
  upload(files);
});

async function upload(pairs) {
  if (!pairs.length) return;
  const fd = new FormData();
  for (const [f, p] of pairs) { fd.append("files", f); fd.append("paths", p); }
  say(`Uploading ${plural(pairs.length, "file")}.`);
  try {
    const r = await api("/api/upload", { method: "POST", body: fd });
    await loadRun(r.run_id);
  } catch (e) {
    say(String(e.message || e), true);
  }
}

/* start */

window.addEventListener("unhandledrejection", (e) => say("Error: " + (e.reason?.message || e.reason), true));
window.addEventListener("hashchange", () => {
  const id = location.hash.slice(1);
  if (id && id !== RUN_ID) loadRun(id);
});
refreshRuns().then(() => {
  const id = location.hash.slice(1);
  if (id) loadRun(id);
});
