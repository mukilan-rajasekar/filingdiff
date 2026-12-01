const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const CAT = {NEW_RISK: "New risk", ESCALATED: "Escalated", REMOVED_RISK: "Removed risk", SOFTENED: "Softened",
  GUIDANCE_CHANGE: "Guidance change", BUSINESS_UPDATE: "Business update"};
let current = null, filter = "ALL", poller = null;

async function loadDemos() {
  const r = await fetch("/api/reports").then((r) => r.json());
  const have = new Set(r.reports.map((x) => x.ticker));
  const all = [...new Set([...r.demo_tickers, ...have])];
  $("#demos").innerHTML = "Demo (cached): " + all.map((t) =>
    `<button class="chip" data-t="${t}">${t}${have.has(t) ? "" : " *"}</button>`).join("");
  document.querySelectorAll("#demos .chip").forEach((b) => b.onclick = () => { $("#ticker").value = b.dataset.t; run(); });
}

function renderTrace(trace, status) {
  $("#status").className = "status " + status;
  $("#status").textContent = {running: "agents running...", done: "done", error: "error", idle: "idle", cached: "loaded from cache (trace of original run)"}[status] || status;
  $("#trace").innerHTML = (trace || []).map((e) => {
    const sub = e.ms === 0 && e.agent === "Analyst";
    if (sub) return `<li class="sub ${e.status}">${esc(e.action)}</li>`;
    return `<li class="${e.status}"><span class="ag">${esc(e.agent)}</span> <span class="ms">${e.ms == null ? "..." : (e.ms / 1000).toFixed(2) + "s"}</span>
      <div>${esc(e.action)}</div>${e.detail ? `<div class="det">${esc(e.detail)}</div>` : ""}</li>`;
  }).join("");
}

function diffHtml(f) {
  if (f.kind === "added") return `<ins>${esc(f.new)}</ins>`;
  if (f.kind === "removed") return `<del>${esc(f.old)}</del>`;
  return f.diff_ops.map(([op, t]) => op === "=" ? esc(t) : op === "-" ? `<del>${esc(t)}</del>` : `<ins>${esc(t)}</ins>`).join(" ");
}

function renderReport(r) {
  current = r;
  const fn = r.filings.new, fo = r.filings.old, v = r.verifier_stats, d = r.diff_stats;
  const changed = ["risk_factors", "mdna"].reduce((a, s) => a + d[s].added + d[s].removed + d[s].modified, 0);
  const paras = d.risk_factors.new_paragraphs + d.mdna.new_paragraphs;
  const cats = {};
  r.findings.forEach((f) => cats[f.category] = (cats[f.category] || 0) + 1);
  const list = r.findings.filter((f) => filter === "ALL" || f.category === filter);
  $("#report").innerHTML = `
    <div class="head"><h2>${esc(r.company)} <span style="color:var(--mute)">(${esc(r.ticker)})</span></h2>
      <div class="sub">Comparing <a href="${fn.url}" target="_blank">${fn.form} filed ${fn.filing_date}</a> against
      <a href="${fo.url}" target="_blank">${fo.form} filed ${fo.filing_date}</a> &middot; Risk Factors + MD&amp;A &middot; generated ${esc(r.generated_at)} in ${r.elapsed_s}s</div></div>
    <div class="stats">
      <div class="stat"><b>${paras}</b><span>paragraphs compared</span></div>
      <div class="stat"><b>${changed}</b><span>edits detected by Differ</span></div>
      <div class="stat"><b>${v.checked}</b><span>sent to Analyst</span></div>
      <div class="stat good"><b>${v.kept}</b><span>verified findings</span></div>
      <div class="stat bad"><b>${v.dropped}</b><span>dropped by Verifier</span></div>
    </div>
    <div class="dropbox">Verifier drops: ${Object.entries(v.dropped_by_reason).map(([k, n]) => `${esc(k)} (${n})`).join(", ") || "none"}</div>
    <div class="filters">${["ALL", ...Object.keys(CAT)].filter((c) => c === "ALL" || cats[c]).map((c) =>
      `<button class="chip ${filter === c ? "on" : ""}" data-c="${c}">${c === "ALL" ? "All" : CAT[c]} ${c === "ALL" ? r.findings.length : cats[c]}</button>`).join("")}</div>
    ${list.map((f, i) => `
      <div class="card s${f.severity}">
        <div class="meta"><span class="badge ${f.category}">${CAT[f.category] || f.category}</span>
          <span class="sev">${"&#9679;".repeat(f.severity)}<span class="off">${"&#9679;".repeat(5 - f.severity)}</span></span>
          <span>${f.section === "risk_factors" ? "Item 1A Risk Factors" : "Item 7 MD&amp;A"}</span><span>&middot; paragraph ${f.kind}</span></div>
        <h4>${esc(f.headline)}</h4><p>${esc(f.takeaway)}</p>
        <blockquote>"${esc(f.evidence_quote)}"</blockquote>
        <span class="verified">&#10003; verified verbatim in ${f.evidence_side === "old" ? "prior" : "latest"} 10-K</span>
        <button class="diffbtn" data-i="${i}">show diff</button>
        <div class="diff" id="diff${i}">${diffHtml(f)}</div>
      </div>`).join("") || '<div class="empty">No findings in this category.</div>'}`;
  document.querySelectorAll(".filters .chip").forEach((b) => b.onclick = () => { filter = b.dataset.c; renderReport(current); });
  document.querySelectorAll(".diffbtn").forEach((b) => b.onclick = () => $("#diff" + b.dataset.i).classList.toggle("open"));
}

async function run() {
  const t = $("#ticker").value.trim().toUpperCase();
  if (!t) return;
  clearInterval(poller); filter = "ALL";
  $("#go").disabled = true;
  renderTrace([], "running");
  $("#report").innerHTML = `<div class="empty">Running agents for ${esc(t)}...</div>`;
  try {
    const res = await fetch("/api/analyze", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ticker: t, refresh: $("#refresh").checked})});
    const j = await res.json();
    if (!res.ok) throw new Error(j.detail || res.statusText);
    if (j.report) { renderTrace(j.report.trace, j.cached ? "cached" : "done"); renderReport(j.report); $("#go").disabled = false; loadDemos(); return; }
    poller = setInterval(async () => {
      const s = await fetch("/api/jobs/" + j.job_id).then((r) => r.json());
      renderTrace(s.trace, s.status);
      if (s.status === "done") { clearInterval(poller); renderReport(s.result); $("#go").disabled = false; loadDemos(); }
      if (s.status === "error") { clearInterval(poller); $("#report").innerHTML = `<div class="empty">Error: ${esc(s.error)}</div>`; $("#go").disabled = false; }
    }, 700);
  } catch (e) {
    $("#report").innerHTML = `<div class="empty">Error: ${esc(e.message)}</div>`; $("#go").disabled = false; renderTrace([], "error");
  }
}

$("#form").onsubmit = (e) => { e.preventDefault(); run(); };
loadDemos();
