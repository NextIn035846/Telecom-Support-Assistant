const $ = (s) => document.querySelector(s);
const money = (n) => "$" + Number(n || 0).toFixed(2);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
let conv = null, account = null, busy = false;

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}
function toast(t) { const el = $("#toast"); el.textContent = t; el.classList.remove("hidden"); clearTimeout(el._t); el._t = setTimeout(() => el.classList.add("hidden"), 2600); }
function modal(html) { $("#modalBody").innerHTML = html; $("#modal").classList.remove("hidden"); }
$("#modalClose").onclick = () => $("#modal").classList.add("hidden");
$("#modal").onclick = (e) => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); };

/* ---------- tabs ---------- */
document.querySelectorAll(".tab").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  $("#view-customer").classList.toggle("hidden", b.dataset.view !== "customer");
  $("#view-ops").classList.toggle("hidden", b.dataset.view !== "ops");
  if (b.dataset.view === "ops") loadOps();
});

/* ---------- sign in ---------- */
async function loadAccounts() {
  const list = await api("/api/accounts");
  $("#accountList").innerHTML = list.map((a) => `
    <div class="account" data-id="${a.id}">
      <div class="avatar">${esc(a.name[0])}</div>
      <div><b>${esc(a.name)}</b></div>
      <div class="muted small">${esc(a.plan)}</div>
      <div class="muted small">${a.id} · ${a.segment}</div>
    </div>`).join("");
  document.querySelectorAll(".account").forEach((el) => el.onclick = () => signIn(el.dataset.id));
  $("#phoneAcct").innerHTML = list.map((a) => `<option>${a.id}</option>`).join("");
}

async function signIn(id) {
  try {
    const s = await api("/api/session", { account_id: id });
    conv = s.conversation_id; account = id;
  } catch (e) { toast(e.message); return; }
  $("#signin").classList.add("hidden"); $("#customerGrid").classList.remove("hidden");
  $("#messages").innerHTML = ""; $("#routeTag").textContent = "";
  addMsg("system", "Secure chat started · account verified from your login");
  addMsg("bot", "Hi! I can explain your bill, look into a charge you think is wrong, or help with a payment. What can I do for you?");
  setSuggestions(["Why is my bill higher this month?", "I was charged twice", "When is my bill due?"]);
  loadBill();
  $("#input").focus();
}

async function loadBill() {
  const b = await api("/api/bill/" + account);
  $("#who").textContent = b.profile.name;
  $("#plan").textContent = `${b.profile.plan} · ${money(b.profile.monthly_fee)}/mo`;
  if (b.unavailable) { $("#lines").innerHTML = `<div class="empty">Billing system unavailable</div>`; return; }
  $("#curTotal").textContent = money(b.current.total);
  $("#prevTotal").textContent = money(b.previous.total);
  $("#due").textContent = b.current.due_date;
  const ops = await api("/api/ops");
  const credited = new Set(ops.ledger.filter((e) => e.account_id === account && e.status === "executed").map((e) => e.line_item_id));
  $("#lines").innerHTML = b.current.lines.map((l) => `
    <li data-q="Can you explain the ${esc(l.description)} charge (${l.line_item_id})?">
      <div><div class="desc">${esc(l.description)}${credited.has(l.line_item_id) ? '<span class="tag credited">credited</span>' : ""}</div>
      <div class="meta">${l.line_item_id} · ${l.type.replace("_", " ")} · ${l.date}</div></div>
      <div class="amt">${money(l.amount)}</div></li>`).join("");
  document.querySelectorAll("#lines li").forEach((li) => li.onclick = () => send(li.dataset.q));
}

/* ---------- chat ---------- */
function fmt(t) { return esc(t).replace(/\[(POL-\d+)\]/g, '<span class="cite" title="Policy article">$1</span>'); }
function addMsg(kind, text, extra = "") {
  const d = document.createElement("div"); d.className = `msg ${kind} ${extra}`; d.innerHTML = fmt(text);
  $("#messages").appendChild(d); $("#messages").scrollTop = 1e9; return d;
}
function addOutcome(o) {
  const map = {
    approved: ["✔", `Credit applied · ${money(o.amount)} on ${o.target_line_id || o.line_item_id}`],
    needs_approval: ["⏳", `${money(o.amount)} credit prepared · awaiting team approval (${o.ticket || "queued"})`],
    refused: ["✖", `Not approved automatically · ${o.explanation}`],
    already_processed: ["↺", "A credit for this line already exists or is in progress"],
  };
  const [ic, txt] = map[o.decision] || ["◌", `Shadow decision: ${o.decision} ${money(o.amount)}`];
  const d = document.createElement("div");
  d.className = `outcome ${map[o.decision] ? o.decision : "would"}`;
  d.innerHTML = `<span class="ic">${ic}</span><div><div>${esc(txt)}</div>${o.reason_code ? `<div class="small">reason ${esc(o.reason_code)}${o.rule_version ? " · rule " + esc(o.rule_version) : ""}</div>` : ""}</div>`;
  $("#messages").appendChild(d);
}
function setSuggestions(arr) {
  $("#suggestions").innerHTML = arr.map((s) => `<button class="chip">${esc(s)}</button>`).join("");
  document.querySelectorAll(".chip").forEach((c) => c.onclick = () => send(c.textContent));
}

async function send(text) {
  text = (text ?? $("#input").value).trim();
  if (!text || busy || !conv) return;
  busy = true; $("#send").disabled = true; $("#input").value = ""; setSuggestions([]);
  addMsg("user", text);
  const typing = document.createElement("div"); typing.className = "typing"; typing.innerHTML = "<span></span><span></span><span></span>";
  $("#messages").appendChild(typing); $("#messages").scrollTop = 1e9;
  try {
    const r = await api("/api/chat", { conversation_id: conv, message: text });
    typing.remove();
    (r.outcomes || []).forEach(addOutcome);
    addMsg("bot", (r.shadow ? "[Shadow draft – a human agent handles this contact]\n" : "") + r.reply, r.shadow ? "shadow" : "");
    if (r.intent) $("#routeTag").textContent = `route: ${r.intent.replace("_", " ")} · ${Math.round((r.confidence || 0) * 100)}%`;
    if (r.handed_off) { $("#routeTag").textContent = "with a human agent"; addMsg("system", `Handed to a person · case ${r.handoff_ticket}`); }
    else setSuggestions(["Thanks, that's all", "Talk to a person"]);
    loadBill(); refreshBadge();
  } catch (e) { typing.remove(); addMsg("system", "⚠ " + e.message); }
  busy = false; $("#send").disabled = false; $("#input").focus();
}
$("#composer").onsubmit = (e) => { e.preventDefault(); send(); };
$("#askHuman").onclick = () => send("I'd like to talk to a person please");
$("#endChat").onclick = () => {
  modal(`<h3>Before you go</h3><p class="muted">Was your problem fixed?</p>
    <div class="row"><button class="btn ok" id="fixedYes">Yes, fixed</button><button class="btn" id="fixedNo">No</button></div>`);
  $("#fixedYes").onclick = () => endChat(true);
  $("#fixedNo").onclick = () => endChat(false);
};
async function endChat(fixed) {
  $("#modal").classList.add("hidden");
  try { await api("/api/done", { conversation_id: conv, fixed }); toast("Contact recorded · thanks!"); } catch (e) { toast(e.message); }
  signOut();
}
function signOut() { conv = null; account = null; $("#customerGrid").classList.add("hidden"); $("#signin").classList.remove("hidden"); }
$("#signOut").onclick = signOut;

/* ---------- ops console ---------- */
const SETTINGS_UI = [
  ["auto_limit", "Automatic limit ($)", "number"], ["approval_limit", "Approval limit ($)", "number"],
  ["account_auto_90d", "Per account / 90 days ($)", "number"], ["daily_auto_budget", "Daily automatic budget ($)", "number"],
  ["handoff_wait_minutes", "Handoff queue wait (min)", "number"],
  ["rollout_mode", "Rollout mode", "select"],
  ["assistant_enabled", "Assistant on", "bool"], ["write_tools_enabled", "Write tools (credits) on", "bool"],
];

async function loadOps() {
  const o = await api("/api/ops");
  renderKpis(o.metrics); renderApprovals(o.approvals); renderHandoffs(o.handoffs); renderLedger(o.ledger, o.reconcile);
  renderSettings(o.settings);
  document.querySelectorAll("#faultSeg button").forEach((b) => b.classList.toggle("on",
    (b.dataset.f === "down" && o.faults.down) || (b.dataset.f === "timeout" && o.faults.timeout_after_apply > 0) ||
    (b.dataset.f === "ok" && !o.faults.down && !o.faults.timeout_after_apply)));
  setMode(o.settings.rollout_mode); setBadge(o.approvals.length);
}
function kpi(label, v, s, cls = "") { return `<div class="kpi ${cls}"><div class="small muted">${label}</div><div class="v">${v}</div><div class="s">${s}</div></div>`; }
function renderKpis(m) {
  if (!m.contacts) { $("#kpis").innerHTML = kpi("Resolved contacts", "–", "no contacts recorded yet", "primary") + kpi("Credit $ / 1,000", "–", "guardrail") + kpi("Containment", "–", "secondary only"); return; }
  const pct = (x) => x == null ? "–" : Math.round(x * 100) + "%";
  $("#kpis").innerHTML =
    kpi("Resolved contacts", pct(m.resolution_rate), `${m.resolved_contacts}/${m.contacts} · ${m.resolved_still_in_7d_window} in 7-day window`, "primary") +
    kpi("Credit $ / 1,000 contacts", money(m.credit_dollars_per_1000_contacts).replace(".00", ""), `human baseline ${money(m.human_baseline_per_1000_same_mix).replace(".00", "")}`, m.guardrail_breached ? "bad" : "good") +
    kpi("Guardrail", m.guardrail_breached ? "Breached" : "OK", "within 10% of human agents", m.guardrail_breached ? "bad" : "good") +
    kpi("Approval overrides", pct(m.approval_override_rate), "prepared cases changed by people") +
    kpi("Containment", pct(m.secondary_containment_rate), "secondary, not a target") +
    kpi("Farming alerts", m.reason_code_alerts.length, m.reason_code_alerts[0] || "reason codes normal", m.reason_code_alerts.length ? "bad" : "");
}
function renderApprovals(list) {
  $("#approvals").innerHTML = list.length ? list.map((a) => `
    <div class="item"><div class="item-top"><div><b>${a.ticket}</b> <span class="muted small">· ${a.account_id} · ${a.line_item_id}</span></div><div class="amount">${money(a.amount)}</div></div>
    <div class="small"><b>${esc(a.reason_code)}</b> · rule ${esc(a.rule_version)} · <span class="muted">${esc(a.why)}</span></div>
    <div class="ev">${(a.evidence || []).map(esc).join("<br>")}</div>
    <div class="row"><button class="btn ok small" data-ap="${a.ticket}">Approve</button><button class="btn small" data-rj="${a.ticket}">Reject</button></div></div>`).join("")
    : `<div class="empty">No credits waiting for approval</div>`;
  document.querySelectorAll("[data-ap]").forEach((b) => b.onclick = async () => { try { await api("/api/approve/" + b.dataset.ap, {}); toast("Approved and executed"); } catch (e) { toast(e.message); } loadOps(); });
  document.querySelectorAll("[data-rj]").forEach((b) => b.onclick = async () => { await api("/api/reject/" + b.dataset.rj, {}); toast("Rejected"); loadOps(); });
}
function renderHandoffs(list) {
  $("#handoffs").innerHTML = list.length ? list.map((h, i) => `
    <div class="item"><div class="item-top"><div><b>${h.ticket}</b> <span class="muted small">· ${h.verified_account} · ${esc(h.intent)}</span></div><button class="btn small" data-h="${i}">Open packet</button></div>
    <div class="small muted">${esc(h.handoff_reason)}</div></div>`).join("")
    : `<div class="empty">No conversations handed to people</div>`;
  document.querySelectorAll("[data-h]").forEach((b) => b.onclick = () => {
    const h = list[b.dataset.h], p = h.proposed_credit;
    modal(`<h3>Handoff ${h.ticket}</h3><p class="muted small">Everything the agent needs – no "can you explain again?"</p>
      <div class="kv">
        <div>Verified account</div><div>${h.verified_account}</div>
        <div>Intent</div><div>${esc(h.intent)}</div>
        <div>Reason</div><div>${esc(h.handoff_reason)}</div>
        <div>Summary</div><div style="white-space:pre-wrap">${esc(h.summary)}</div>
        <div>Bill lines checked</div><div>${h.bill_lines_checked.join(", ") || "–"}</div>
        <div>Proposed credit</div><div>${p ? `${esc(p.decision)} · ${money(p.amount)} · ${esc(p.reason_code)} ${p.rule_version ? "· rule " + esc(p.rule_version) : ""}<br><span class="muted small">${(p.evidence || []).map(esc).join("<br>")}</span>` : "–"}</div>
        <div>Est. wait</div><div>${h.estimated_wait_minutes} min</div>
      </div><h4>Transcript</h4><pre class="transcript">${esc(h.transcript)}</pre>`);
  });
}
function renderLedger(rows, rec) {
  $("#reconcile").innerHTML = rec.length ? `<span class="status queued_for_human">${rec.length} reconciliation issue(s)</span>` : `<span class="status executed">Reconciled with billing ✓</span>`;
  $("#ledger").innerHTML = `<tr><th>Account</th><th>Line</th><th>Reason</th><th>Amount</th><th>Tier</th><th>Status</th><th>Billing ref</th><th>Approved by</th><th>Time</th></tr>` +
    (rows.length ? rows.map((e) => `<tr><td>${e.account_id}</td><td>${e.line_item_id}</td><td>${e.reason_code}</td><td><b>${money(e.amount)}</b></td><td>${e.tier}</td>
      <td><span class="status ${e.status}">${e.status.replace(/_/g, " ")}</span></td><td>${e.billing_ref || "–"}</td><td>${e.approved_by || "–"}</td><td class="muted">${e.created_at.slice(11, 19)}</td></tr>`).join("")
      : `<tr><td colspan="9" class="empty">No actions yet</td></tr>`);
}
function renderSettings(s) {
  const f = $("#settingsForm");
  if (f.dataset.ready) { SETTINGS_UI.forEach(([k, , t]) => { const el = f.elements[k]; if (document.activeElement !== el) t === "bool" ? el.checked = s[k] : el.value = s[k]; }); return; }
  f.innerHTML = SETTINGS_UI.map(([k, label, t]) => t === "bool"
    ? `<label class="switch">${label}<input type="checkbox" name="${k}" ${s[k] ? "checked" : ""}></label>`
    : t === "select" ? `<label>${label}<select name="${k}">${["live", "answers_only", "shadow"].map((m) => `<option ${s[k] === m ? "selected" : ""}>${m}</option>`).join("")}</select></label>`
    : `<label>${label}<input type="number" step="any" name="${k}" value="${s[k]}"></label>`).join("") + `<button class="btn primary full">Save</button>`;
  f.dataset.ready = 1;
  f.onsubmit = async (e) => {
    e.preventDefault();
    const body = {};
    SETTINGS_UI.forEach(([k, , t]) => body[k] = t === "bool" ? f.elements[k].checked : t === "number" ? Number(f.elements[k].value) : f.elements[k].value);
    await api("/api/settings", body); toast("Settings saved"); loadOps();
  };
}
document.querySelectorAll("#faultSeg button").forEach((b) => b.onclick = async () => { await api("/api/faults", { mode: b.dataset.f }); toast("Billing: " + b.textContent); loadOps(); });
$("#phoneBtn").onclick = async () => { await api(`/api/phone/${$("#phoneAcct").value}/${$("#phoneIntent").value}`, {}); toast("Phone contact logged"); loadOps(); };
$("#resetBtn").onclick = async () => { await api("/api/reset", {}); toast("Sandbox reset"); signOut(); loadOps(); };

function setMode(m) { const p = $("#modePill"); p.textContent = m.replace("_", " "); p.className = "mode-pill " + m; }
function setBadge(n) { const b = $("#opsBadge"); b.textContent = n; b.classList.toggle("hidden", !n); }
async function refreshBadge() { try { const o = await api("/api/ops"); setBadge(o.approvals.length); setMode(o.settings.rollout_mode); } catch {} }

setInterval(() => { if (!$("#view-ops").classList.contains("hidden")) loadOps(); }, 4000);
loadAccounts(); refreshBadge();
