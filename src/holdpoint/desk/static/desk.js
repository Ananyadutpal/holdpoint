/* The Desk. Vanilla JS, no build step. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "" : "$" + Math.round(v).toLocaleString("en-US"));
const range = (lo, hi) => (lo === hi ? money(lo) : `${money(lo)}&ndash;${money(hi)}`);
const ST = { included: "incl", excluded: "EXCL", by_others: "BY OTHERS", allowance: "allow", not_mentioned: "silent", ambiguous: "unclear" };

let RUN = null; // {envelope, status_line, trap, revision}
let RUN_ID = null;
let FIND = {}; // finding id -> finding
let HOLDS = {};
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

/* ------------------------------------------------------------ runs */
async function refreshRuns(select) {
  const runs = await api("/api/runs");
  const sel = $("#runsel");
  sel.innerHTML = '<option value="">choose a run</option>' + runs.filter((r) => !r.run_id.startsWith("_"))
    .map((r) => `<option value="${esc(r.run_id)}">${esc(r.run_id)}${r.open_holds !== undefined ? ` · ${r.open_holds} held` : ""}</option>`).join("");
  if (select) sel.value = select;
}
$("#runsel").onchange = (e) => e.target.value && loadRun(e.target.value);

async function loadRun(id, quiet) {
  RUN_ID = id;
  const data = await api(`/api/runs/${id}`);
  if (data.state !== "done") return waitFor(id, data);
  RUN = data;
  FIND = Object.fromEntries(data.envelope.findings.map((f) => [f.id, f]));
  HOLDS = Object.fromEntries(data.envelope.hold_points.map((h) => [h.id, h]));
  history.replaceState(null, "", "#" + id);
  render();
  if (!quiet) refreshRuns(id);
}

async function waitFor(id, first) {
  const led = $("#ledger");
  let d = first;
  while (d.state === "running") {
    const p = d.progress || {};
    const pct = p.total ? Math.round((100 * p.done) / p.total) : 8;
    led.innerHTML = `<div class="progress">Run ${esc(id)}<br>${esc(p.step || "starting")}…<div class="bar"><i style="width:${pct}%"></i></div>
      <p class="muted" style="font-family:var(--serif);font-style:italic">Free-tier rate limits apply. We wait rather than guess.</p></div>`;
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
  renderStatus(env);
  renderTray(env);
  renderFoot(env);
  $("#tbrun").textContent = env.run_id;
  $("#tbrev").textContent = String.fromCharCode(65 + Math.min(25, RUN.revision || 0));
  const led = $("#ledger");
  let html = trapBanner();
  if (env.specialist === "bid_leveler") html += renderLeveler(env);
  else if (env.specialist === "compliance") html += renderCompliance(env);
  else if (env.specialist === "delivery_risk") html += renderDelivery(env);
  else if (env.specialist === "chain") html += renderChain(env);
  else html += renderGeneric(env.findings);
  if (env.skipped && env.skipped.length)
    html += `<div class="section"><h3>Not read <small>we say so instead of guessing</small></h3><ul class="claim">${env.skipped.map((s) => `<li>${esc(s)}</li>`).join("")}</ul></div>`;
  html += `<div class="detail" id="detail" hidden></div>`;
  led.innerHTML = html;
  bind(led);
  if (SEL && FIND[SEL]) showDetail(SEL);
  renderDrawer();
}

function renderStatus(env) {
  const recs = env.findings.flatMap((f) => f.receipts);
  const ok = recs.filter((r) => r.verified).length;
  const obj = env.findings.filter((f) => f.skeptic === "objects" || f.skeptic === "objection_unproven");
  const up = env.findings.filter((f) => f.skeptic === "objects").length;
  const open = env.hold_points.filter((h) => h.status === "open").length;
  $("#status").innerHTML = `<span>Receipts <b>${ok}/${recs.length}</b> verified.</span>
    <span>Skeptic objected to <b>${obj.length}</b>, upheld <b>${up}</b>.</span>
    <button class="holdlink ${open ? "" : "zero"}" id="holdbtn">${open ? `${open} hold point${open > 1 ? "s" : ""} open` : "No hold points. Suspicious, but fine."}</button>
    <span class="muted">${esc(env.specialist.replace("_", " "))} · ${esc(env.status)}</span>`;
  $("#holdbtn").onclick = () => $("#drawer").classList.toggle("open");
}

function renderTray(env) {
  $("#inputs").innerHTML = `<h3>Inputs</h3>` + env.inputs.map((i) => {
    const warn = i.untranscribed_pages.length ? `<span class="warn"> scan p.${i.untranscribed_pages.join(",")} unread</span>`
      : i.vision_pages.length ? `<span class="warn"> p.${i.vision_pages.join(",")} by vision</span>` : "";
    return `<button class="file" data-doc="${esc(i.doc_id)}"><span class="fileicon"></span>${esc(i.filename)}<span class="role">${esc(i.role)}</span><br><span class="muted">${i.pages} p · ${esc(i.kind)}</span>${warn}</button>`;
  }).join("");
  const outs = Object.entries(env.outputs || {});
  $("#outputs").innerHTML = outs.length ? `<h3>Outputs</h3>` + outs.map(([k, v]) => {
    const segs = v.split(/[\\/]/), name = segs.pop(), rid = segs.length >= 2 ? segs[segs.length - 2] : env.run_id;
    return `<a class="file" href="/api/runs/${rid}/file/${encodeURIComponent(name)}" target="_blank">${esc(k.replace(/_/g, " "))}<span class="role">${esc(name.split(".").pop())}</span></a>`;
  }).join("") : "";
  $("#trap").hidden = $("#trapnote").hidden = env.specialist !== "bid_leveler" || !env.result.bids;
  bind($("#inputs"));
}

function renderFoot(env) {
  const m = env.metrics;
  $("#foot").innerHTML = `<span>Models <b>${esc(m.models.join(", ") || "none")}</b></span>
    <span><b>${m.calls}</b> calls (+${m.cache_hits} cached, ${m.retries} retries, ${m.failovers} failovers)</span>
    <span><b>${m.tokens_in.toLocaleString()}</b> tok in / <b>${m.tokens_out.toLocaleString()}</b> out</span>
    <span>paid <b>$${m.cost_usd.toFixed(2)}</b></span><span><b>${m.seconds.toFixed(0)}</b> s</span>
    <span title="${esc(m.list_price_reference_note)}">list-price reference $${m.list_price_reference_usd.toFixed(4)} (not paid)</span>`;
}

function chips(receipts) {
  return (receipts || []).map((r) => {
    const loc = r.page_or_row.includes("!") ? r.page_or_row : "p." + r.page_or_row;
    const title = `${r.doc_id} ${loc}${r.verified ? " · verified " + r.match_score : " · NOT VERIFIED"}${r.note ? " · " + r.note : ""}\n“${r.quote}”`;
    return `<span class="chip ${r.verified ? "" : "bad"}" data-doc="${esc(r.doc_id)}" data-loc="${esc(r.page_or_row)}" data-q="${esc(r.quote)}" title="${esc(title)}">${esc(r.doc_id.slice(0, 16))} ${esc(loc)}</span>`;
  }).join("");
}
function stamps(f) {
  let s = "";
  if (f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open") s += ` <span class="stamp h" data-hold="${f.hold_point_id}">Hold point</span>`;
  if (f.skeptic === "objects") s += ` <span class="stamp s">Skeptic objects</span>`;
  return s;
}
function conf(f) {
  return `<span class="conf ${f.confidence < 0.75 ? "low" : ""}" title="${esc(JSON.stringify(f.confidence_parts))}">${f.confidence.toFixed(2)}</span>`;
}

function trapBanner() {
  const t = RUN.trap;
  if (!t) return "";
  if (!t.result) return `<div class="trapbanner"><span class="stamp r big">Trap planted</span><span>${esc(t.trap.description)} Checking…</span></div>`;
  const ok = t.result.caught;
  return `<div class="trapbanner ${ok ? "caught" : ""}"><span class="stamp big ${ok ? "v" : "r"}">${ok ? "Caught" : "Missed"}</span>
    <span>${esc(t.trap.description)}<br><span class="muted" style="font-size:14px">${esc(t.result.why)}. ${ok ? "" : "That one got past us. It goes in the scorecard."}</span></span></div>`;
}

/* ---------- leveler */
function renderLeveler(env) {
  const R = env.result;
  if (!R.bids || !R.bids.length) return renderGeneric(env.findings);
  const rec = R.recommendation || {};
  let h = `<div class="award"><div>`;
  if (rec.status === "recommended" || rec.status === "chosen_by_human") {
    h += `<div class="lbl muted" style="font-size:13px">Award recommendation</div><h2>${esc(rec.vendor)} <span class="stamp v big">${rec.status === "recommended" ? "Verified" : "Chosen by you"}</span></h2>`;
  } else {
    h += `<div class="lbl muted" style="font-size:13px">Award recommendation</div><h2>Not yet. <span class="stamp h big" data-hold="${esc(rec.hold_point_id || "")}">Hold point</span></h2>`;
    if (rec.vendor) h += `<p style="margin:0 0 6px;font-size:15px">Provisional low bidder: <b>${esc(rec.vendor)}</b>. We won't recommend it until these are answered:</p>`;
  }
  h += `<ul>${(rec.reasons || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>`;
  const bys = (env.hold_points.filter((x) => x.status === "open").map((x) => [x.id, x.question_for_human])).concat((rec.before_you_sign || []).filter((x) => !env.hold_points.some((hp) => hp.question_for_human === x)).map((x) => ["", x]));
  h += `<div class="bys"><h3>Before you sign</h3>${bys.length ? `<ol>${bys.slice(0, 8).map(([id, q]) => `<li>${id ? `<span class="mono" style="font-size:11px">${id}</span> ` : ""}${esc(q.length > 150 ? q.slice(0, 147) + "…" : q)}</li>`).join("")}</ol>${bys.length > 8 ? `<p class="muted" style="margin:4px 0 0">+${bys.length - 8} more in the drawer.</p>` : ""}` : "<p>Nothing open.</p>"}</div></div>`;

  // matrix
  const bids = R.bids;
  h += `<table class="ledger-t"><thead><tr><th></th><th>Scope item</th>${bids.map((b) => `<th class="num">${esc(b.vendor)}<br><span class="muted mono" style="font-size:10px;text-transform:none;letter-spacing:0">${esc(b.bid_id)}${b.rank ? " · rank " + b.rank : ""}</span></th>`).join("")}</tr></thead><tbody>`;
  for (const s of R.scope) {
    h += `<tr><td class="sid">${esc(s.id)}</td><td class="item">${esc(s.name)}${s.critical ? '<span class="crit">critical</span>' : ""}</td>`;
    for (const b of bids) {
      const m = R.matrix[b.bid_id][s.id];
      const f = FIND[m.finding_id] || {};
      let txt;
      if (m.status === "included" && m.price && m.priced_as !== "option") txt = money(m.price);
      else if (m.priced_as === "option" && m.price) txt = `${ST[m.status]} <span class="tag">opt ${money(m.price)}</span>`;
      else if (m.status === "included") txt = m.priced_as === "lump" ? "in lump" : "incl";
      else txt = ST[m.status] || m.status;
      const held = f.hold_point_id && HOLDS[f.hold_point_id]?.status === "open" ? '<span class="tag" style="color:#8a6400">held</span>' : "";
      const ruled = m.effective && m.effective !== m.status ? `<span class="ruled">ruled: ${esc(m.effective)}</span>` : "";
      h += `<td class="cell num ${m.status}" data-f="${esc(m.finding_id)}">${txt}${held}${ruled}</td>`;
    }
    h += `</tr>`;
  }
  const row = (label, fn, cls = "") => `<tr class="sum ${cls}"><td></td><td class="lbl" style="font-size:13px">${label}</td>${bids.map((b) => `<td class="num">${fn(b)}</td>`).join("")}</tr>`;
  h += row("Stated total", (b) => {
    const f = FIND[`F-${b.bid_id}-total`];
    return `<span class="cell" data-f="F-${b.bid_id}-total" style="cursor:pointer">${money(b.stated_total)}</span>`;
  });
  h += row("Sum of lines (Python)", (b) => {
    const bad = b.arith === "mismatch";
    return `<span data-f="F-${b.bid_id}-arith" style="cursor:pointer;${bad ? "color:var(--red);font-weight:700" : ""}">${money(b.lines_sum)}${bad ? ' <span class="tag">≠</span>' : ""}</span>`;
  });
  h += row("Leveled", (b) => `<span data-f="F-${b.bid_id}-leveled" style="cursor:pointer">${range(b.leveled_low, b.leveled_high)}</span>`, "lev");
  h += row("Unpriced gaps", (b) => (b.unpriced_gaps && b.unpriced_gaps.length ? `<span style="color:var(--red)">${b.unpriced_gaps.join(", ")}</span>` : "0"));
  h += row("Lead time", (b) => (b.lead_time ? (b.lead_time.low === b.lead_time.high ? `${b.lead_time.low} wk` : `${b.lead_time.low}–${b.lead_time.high} wk`) : "—"));
  h += `</tbody></table>`;

  // conditions & fine print
  const conds = env.findings.filter((f) => ["condition", "lead_time", "arithmetic", "vendor"].includes(f.kind));
  const vend = Object.fromEntries(bids.map((b) => [b.bid_id, b.vendor]));
  h += `<div class="section"><h3>Conditions and fine print <small>validity, payment, escalation, freight, warranty, LDs, taxes, anything buried</small></h3>
    <table class="ledger-t"><thead><tr><th>Bidder</th><th>Type</th><th>What it says</th><th>Source</th><th class="num">Conf.</th></tr></thead><tbody>
    ${conds.map((f) => `<tr data-f="${esc(f.id)}"><td class="mono" style="font-size:12px">${esc(vend[f.subject] || f.subject)}</td><td class="lbl" style="font-size:12px">${esc((f.values.type || f.kind).replace(/_/g, " "))}</td>
      <td class="claim">${esc(f.claim)}${f.values.flag ? ' <span class="tag" style="color:var(--red)">flag</span>' : ""}${stamps(f)}</td><td>${chips(f.receipts)}</td><td class="num">${conf(f)}</td></tr>`).join("")}
    </tbody></table></div>`;
  return h;
}

/* ---------- compliance */
function renderCompliance(env) {
  const S = env.result.summary || {};
  let h = `<div class="award"><div><div class="lbl muted" style="font-size:13px">Submittal review${env.result.vendor ? " · " + esc(env.result.vendor) : ""}</div>
    <h2>${S.deviates || 0} deviate · ${S.missing || 0} missing · ${S.unclear || 0} unclear</h2><p style="margin:0">${S.complies || 0} of ${S.requirements || 0} requirements comply, each with a spec receipt and a submittal receipt.</p></div>
    <div class="bys"><h3>Before you approve</h3><ol>${env.hold_points.filter((x) => x.status === "open").slice(0, 8).map((x) => `<li>${esc(x.question_for_human)}</li>`).join("") || "<li>Nothing open.</li>"}</ol></div></div>`;
  const reqs = env.findings.filter((f) => f.kind === "requirement");
  h += `<table class="ledger-t"><thead><tr><th>Clause</th><th>Requirement</th><th>Status</th><th>Spec</th><th>Submittal</th><th class="num">Conf.</th></tr></thead><tbody>`;
  for (const f of reqs) {
    const cls = { complies: "included", deviates: "excluded", missing: "not_mentioned", unclear: "ambiguous" }[f.status] || "";
    const spec = f.receipts.filter((r) => r.doc_id === f.values.spec_doc);
    const sub = f.receipts.filter((r) => r.doc_id !== f.values.spec_doc);
    const nums = f.values.compare ? `<br><span class="mono muted" style="font-size:11px">${esc(f.values.compare)}</span>` : "";
    h += `<tr data-f="${esc(f.id)}"><td class="sid">${esc(f.values.clause || "")}</td><td class="claim">${esc(f.claim)}${nums}${stamps(f)}</td>
      <td class="cell ${cls}">${esc(f.status)}</td><td>${chips(spec)}</td><td>${chips(sub) || '<span class="muted mono" style="font-size:11px">nothing found</span>'}</td><td class="num">${conf(f)}</td></tr>`;
  }
  return h + `</tbody></table>` + renderGeneric(env.findings.filter((f) => f.kind !== "requirement"), "Other findings");
}

/* ---------- delivery */
function renderDelivery(env) {
  const risks = env.findings.filter((f) => f.kind === "delivery_risk");
  const maps = env.findings.filter((f) => f.kind === "column_map");
  let h = `<div class="award"><div><div class="lbl muted" style="font-size:13px">Delivery risk · as of ${esc(env.result.as_of_date || "")}</div>
    <h2>${risks.filter((f) => f.status === "late").length} late · ${risks.filter((f) => f.status === "at_risk").length} at risk</h2>
    <p style="margin:0;font-size:15px">Buffer = need-by date − promised date − transit. Ranges, because transit and resubmittal times are assumptions: ${esc((env.result.assumptions || []).map((a) => `${a.name} ${a.low}–${a.high} ${a.unit}`).join("; "))} (assumption, not data).</p></div>
    <div class="bys"><h3>Hold points</h3><ol>${env.hold_points.filter((x) => x.status === "open").slice(0, 6).map((x) => `<li>${esc(x.question_for_human)}</li>`).join("") || "<li>Nothing open.</li>"}</ol></div></div>`;
  h += `<table class="ledger-t"><thead><tr><th>#</th><th>Item</th><th>Need by</th><th>Arrives</th><th class="num">Buffer (days)</th><th>Why it ranks here</th><th>Rows</th></tr></thead><tbody>`;
  risks.forEach((f, i) => {
    const v = f.values;
    const cls = f.status === "late" ? "excluded" : f.status === "at_risk" ? "ambiguous" : "included";
    h += `<tr data-f="${esc(f.id)}"><td class="sid">${i + 1}</td><td class="claim"><b>${esc(v.item || f.subject)}</b><br><span class="muted" style="font-size:13px">${esc(v.vendor || "")} ${esc(v.po || "")}</span>${stamps(f)}</td>
      <td class="mono" style="font-size:12px">${esc(v.need_by || "")}</td><td class="mono" style="font-size:12px">${esc(v.arrive_best || "")}<br>${esc(v.arrive_worst || "")}</td>
      <td class="cell num ${cls}">${v.buffer_best ?? ""} to ${v.buffer_worst ?? ""}</td><td style="font-size:14px">${esc((v.reasons || []).join(" "))}${v.action ? `<br><i>${esc(v.action)}</i>` : ""}</td><td>${chips(f.receipts)}</td></tr>`;
  });
  h += `</tbody></table>`;
  if (maps.length)
    h += `<div class="section"><h3>Column mapping <small>your headers → our fields, with confidence</small></h3><table class="ledger-t"><tbody>${maps.map((f) => `<tr data-f="${esc(f.id)}"><td class="claim">${esc(f.claim)}${stamps(f)}</td><td class="num">${conf(f)}</td></tr>`).join("")}</tbody></table></div>`;
  return h;
}

/* ---------- chain */
function renderChain(env) {
  const R = env.result;
  let h = `<div class="award"><div><div class="lbl muted" style="font-size:13px">Chain · leveler → compliance → delivery</div><h2>${esc(R.headline || "")}</h2>
    <ul>${(R.steps || []).map((s) => `<li><b>${esc(s.specialist)}</b>: ${esc(s.summary)} <a href="#${esc(s.run_id)}" data-run="${esc(s.run_id)}" class="mono" style="font-size:12px">${esc(s.run_id)}</a></li>`).join("")}</ul></div>
    <div class="bys"><h3>Before you sign</h3><ol>${env.hold_points.filter((x) => x.status === "open").slice(0, 10).map((x) => `<li><span class="mono" style="font-size:11px">${x.id}</span> ${esc(x.question_for_human)}</li>`).join("") || "<li>Nothing open.</li>"}</ol></div></div>`;
  return h + renderGeneric(env.findings.filter((f) => f.kind === "handoff" || f.kind === "disagreement" || f.kind === "recommendation"), "Hand-offs and disagreements");
}

function renderGeneric(findings, title = "Findings") {
  if (!findings.length) return "";
  return `<div class="section"><h3>${esc(title)}</h3><table class="ledger-t"><tbody>${findings.map((f) => `<tr data-f="${esc(f.id)}"><td class="lbl" style="font-size:12px;width:110px">${esc(f.kind.replace(/_/g, " "))}</td><td class="claim">${esc(f.claim)}${stamps(f)}</td><td>${chips(f.receipts)}</td><td class="num">${conf(f)}</td></tr>`).join("")}</tbody></table></div>`;
}

/* ------------------------------------------------------------ interactions */
function bind(root) {
  root.querySelectorAll(".chip").forEach((c) => (c.onclick = (e) => { e.stopPropagation(); openSource(c.dataset.doc, c.dataset.loc, c.dataset.q); }));
  root.querySelectorAll("[data-f]").forEach((c) => (c.onclick = () => selectFinding(c.dataset.f, c)));
  root.querySelectorAll(".stamp.h").forEach((s) => (s.onclick = (e) => { e.stopPropagation(); openDrawer(s.dataset.hold); }));
  root.querySelectorAll("button.file[data-doc]").forEach((b) => (b.onclick = () => openSource(b.dataset.doc, "1", "")));
  root.querySelectorAll("a[data-run]").forEach((a) => (a.onclick = (e) => { e.preventDefault(); loadRun(a.dataset.run); }));
}

function selectFinding(id, el) {
  const f = FIND[id];
  if (!f) return;
  SEL = id;
  document.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel"));
  if (el && el.classList) el.classList.add("sel");
  showDetail(id);
  if (f.receipts.length) openSource(f.receipts[0].doc_id, f.receipts[0].page_or_row, f.receipts[0].quote);
}
function showDetail(id) {
  const f = FIND[id];
  const d = $("#detail");
  if (!d || !f) return;
  d.hidden = false;
  const parts = Object.entries(f.confidence_parts).map(([k, v]) => `${k} ${v}`).join(" · ");
  d.innerHTML = `<div class="lbl muted" style="font-size:12px">${esc(f.id)} · ${esc(f.kind.replace(/_/g, " "))} · ${esc(f.status)}</div>
    <div>${esc(f.claim)}${stamps(f)}</div><div style="margin-top:4px">${chips(f.receipts) || '<span class="muted mono" style="font-size:12px">No quote: this is an absence or a computed value.</span>'}</div>
    <div class="parts">confidence ${f.confidence.toFixed(2)} = ${esc(parts)} · skeptic ${esc(f.skeptic)}${f.source_mode === "vision" ? " · vision page, capped" : ""}</div>`;
  bind(d);
}

const DOCS = {};
async function openSource(docId, loc, quote) {
  if (!RUN_ID) return;
  const key = RUN_ID + "/" + docId;
  if (!DOCS[key]) {
    try { DOCS[key] = await api(`/api/runs/${RUN_ID}/doc/${encodeURIComponent(docId)}`); }
    catch (e) { $("#srcbody").innerHTML = `<div class="src-empty">${esc(docId)} isn't in this run's files.</div>`; return; }
  }
  const doc = DOCS[key];
  let page = doc.pages[0];
  const m = /^(?:(.+)!)?R(\d+)$/.exec(loc || "");
  if (m) page = doc.pages.find((p) => !m[1] || (p.label || "").toLowerCase() === m[1].toLowerCase()) || page;
  else page = doc.pages.find((p) => String(p.n) === String(loc)) || page;
  $("#srcname").textContent = doc.filename;
  $("#srcpages").innerHTML = doc.pages.map((p) => `<button class="${p === page ? "on" : ""}" data-n="${p.n}">${p.label ? esc(p.label) : "p." + p.n}</button>`).join("");
  $("#srcpages").querySelectorAll("button").forEach((b) => (b.onclick = () => openSource(docId, b.dataset.n, quote)));
  const note = page.source_mode === "vision" ? "This page is a scan. Transcribed by vision, so anything resting on it is capped at 0.70 and held for you."
    : page.source_mode === "needs_transcription" ? `Page ${page.n} is a faint scan and we couldn't read it. Held for you.` : "";
  $("#srcnote").innerHTML = note ? `<div class="src-note">${esc(note)}</div>` : "";
  let body = esc(page.text || "");
  const hit = highlight(page.text || "", quote, m ? m[2] : null);
  if (hit) body = esc(page.text.slice(0, hit[0])) + "<mark id=hl>" + esc(page.text.slice(hit[0], hit[1])) + "</mark>" + esc(page.text.slice(hit[1]));
  $("#srcbody").innerHTML = body || '<div class="src-empty">Empty page.</div>';
  const hl = $("#hl");
  if (hl) hl.scrollIntoView({ block: "center" });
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
function openDrawer(id) {
  $("#drawer").classList.add("open");
  if (id) setTimeout(() => document.getElementById("hold-" + id)?.scrollIntoView({ block: "nearest" }), 30);
}
function renderDrawer() {
  const env = RUN.envelope;
  const hs = env.hold_points.slice().sort((a, b) => (a.status === b.status ? 0 : a.status === "open" ? -1 : 1));
  $("#drawer").innerHTML = `<h2><span>Hold points</span><button class="btn" id="closedrawer">Close</button></h2>
    <p class="muted" style="margin:0 0 6px;font-size:14px">Answer one and everything downstream is recomputed. Your answer goes in the audit log with your name on it.</p>` +
    hs.map((h) => `<div class="hold ${h.status}" id="hold-${h.id}">
      <div><span class="mono" style="font-size:12px">${h.id}</span> <span class="reason">${esc(h.reason_code.replace(/_/g, " "))}</span>${h.status === "resolved" ? ` <span class="stamp v">Released: ${esc(h.resolution)}</span>` : ""}</div>
      <div class="q">${esc(h.question_for_human)}</div><div>${chips(h.receipts)}</div>
      ${h.status === "open" ? `<div class="opts">${h.options.map((o) => `<button class="btn" data-hold="${h.id}" data-choice="${esc(o)}">${esc(o)}</button>`).join("")}<input placeholder="note (optional)" id="note-${h.id}"></div>` : ""}
    </div>`).join("");
  $("#closedrawer").onclick = () => $("#drawer").classList.remove("open");
  bind($("#drawer"));
  $("#drawer").querySelectorAll("button[data-choice]").forEach((b) => (b.onclick = () => resolveHold(b.dataset.hold, b.dataset.choice)));
}
async function resolveHold(id, choice) {
  const note = document.getElementById("note-" + id)?.value || null;
  toast(`Released ${id}: ${choice}. Recomputing…`);
  const data = await api(`/api/runs/${RUN_ID}/holds/${id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ choice, note }) });
  RUN = data;
  FIND = Object.fromEntries(data.envelope.findings.map((f) => [f.id, f]));
  HOLDS = Object.fromEntries(data.envelope.hold_points.map((h) => [h.id, h]));
  render();
  $("#drawer").classList.add("open");
}

/* ------------------------------------------------------------ start runs */
async function startLevel(path, specialist = "bid_leveler") {
  try {
    const r = await api("/api/level", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path, specialist }) });
    toast(`Started ${r.run_id}`);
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
  toast(`Uploading ${pairs.length} files…`);
  try { const r = await api("/api/upload", { method: "POST", body: fd }); await loadRun(r.run_id); }
  catch (e) { toast(String(e.message || e), 6000); }
}

/* ------------------------------------------------------------ boot */
window.addEventListener("unhandledrejection", (e) => toast("Error: " + (e.reason?.message || e.reason), 8000));
window.addEventListener("error", (e) => toast("Error: " + e.message, 8000));
window.addEventListener("hashchange", () => { const id = location.hash.slice(1); if (id && id !== RUN_ID) loadRun(id); });
refreshRuns().then(() => { const id = location.hash.slice(1); if (id) loadRun(id); });
