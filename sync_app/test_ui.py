"""Self-contained test GUI, served by GET /api/test-ui.

In Azure, open it as /api/test-ui?code=<function key>. The page passes the same
key on to every API call it makes. Turn it off with ENABLE_TEST_UI=false.
"""

TEST_UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>monday.com ⇄ Jira sync – test console</title>
<style>
  :root { --bg:#f6f7fb; --card:#fff; --ink:#1f2430; --muted:#667085; --line:#e4e7ec;
          --monday:#6c3fd1; --jira:#0c66e4; --ok:#067647; --warn:#b54708; --bad:#b42318; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); }
  header { padding:16px 24px; background:var(--card); border-bottom:1px solid var(--line); display:flex; gap:16px; align-items:center; flex-wrap:wrap; }
  header h1 { font-size:18px; margin:0; flex:1; }
  main { padding:20px 24px; display:grid; gap:20px; }
  .cols { display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:20px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; overflow:auto; }
  .card h2 { font-size:15px; margin:0 0 12px; display:flex; align-items:center; gap:8px; }
  .dot { width:10px; height:10px; border-radius:50%; display:inline-block; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
  th { color:var(--muted); font-weight:600; white-space:nowrap; }
  tr.flash td { animation: flash 1.6s ease-out; }
  @keyframes flash { from { background:#fff4c2; } to { background:transparent; } }
  form { display:grid; grid-template-columns:110px 1fr; gap:8px 10px; align-items:center; margin-top:14px; padding-top:14px; border-top:1px dashed var(--line); }
  label { color:var(--muted); }
  input, select { font:inherit; padding:6px 8px; border:1px solid #d0d5dd; border-radius:6px; width:100%; }
  button { font:inherit; padding:7px 12px; border-radius:6px; border:1px solid #d0d5dd; background:#fff; cursor:pointer; }
  button.primary { color:#fff; border:none; }
  button.monday { background:var(--monday); } button.jira { background:var(--jira); }
  button:disabled { opacity:.5; cursor:wait; }
  .actions { display:flex; gap:8px; flex-wrap:wrap; }
  .full { grid-column:1 / -1; }
  .pill { display:inline-block; padding:1px 8px; border-radius:999px; font-size:12px; background:#eef2f6; white-space:nowrap; }
  .pill.ok { background:#dcfae6; color:var(--ok); } .pill.warn { background:#fef0c7; color:var(--warn); } .pill.bad { background:#fee4e2; color:var(--bad); }
  .muted { color:var(--muted); }
  pre { margin:0; background:#0f172a; color:#e2e8f0; padding:12px; border-radius:8px; max-height:340px; overflow:auto; font-size:12px; }
  .mono { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>monday.com ⇄ Jira sync – test console</h1>
  <span id="config" class="muted"></span>
  <button id="refresh">Refresh</button>
  <button id="reset">Reset sample data</button>
</header>
<main>
  <div class="cols">
    <section class="card">
      <h2><span class="dot" style="background:var(--monday)"></span>Mocked monday.com work items</h2>
      <table><thead><tr><th>ID</th><th>Name</th><th>Status</th><th>Priority</th><th>Assignee</th><th>Jira link</th><th>Updated</th></tr></thead>
        <tbody id="monday-rows"></tbody></table>
      <form id="monday-form">
        <label for="m-id">Item</label><select id="m-id"></select>
        <label for="m-name">Name</label><input id="m-name" required>
        <label for="m-status">Status</label><select id="m-status"></select>
        <label for="m-priority">Priority</label><select id="m-priority"></select>
        <label for="m-assignee">Assignee</label><input id="m-assignee" placeholder="Leave empty to unassign">
        <div class="full actions"><button class="primary monday" type="submit">Save &amp; fire monday.com webhook</button></div>
      </form>
    </section>
    <section class="card">
      <h2><span class="dot" style="background:var(--jira)"></span>Mocked Jira issues</h2>
      <table><thead><tr><th>Key</th><th>Summary</th><th>Status</th><th>Priority</th><th>Assignee</th><th>monday link</th><th>Updated</th></tr></thead>
        <tbody id="jira-rows"></tbody></table>
      <form id="jira-form">
        <label for="j-key">Issue</label><select id="j-key"></select>
        <label for="j-summary">Summary</label><input id="j-summary" required>
        <label for="j-status">Status</label><select id="j-status"></select>
        <label for="j-priority">Priority</label><select id="j-priority"></select>
        <label for="j-assignee">Assignee</label><input id="j-assignee" placeholder="Leave empty to unassign">
        <div class="full actions"><button class="primary jira" type="submit">Save &amp; fire Jira webhook</button></div>
      </form>
    </section>
  </div>

  <section class="card">
    <h2>Quick tests</h2>
    <div class="actions">
      <button id="t-challenge">monday.com challenge handshake</button>
      <button id="t-duplicate">Re-send last webhook (same event ID)</button>
      <button id="t-echo-meta">Echo last outbound webhook (with sync metadata)</button>
      <button id="t-echo-plain">Echo last outbound webhook (metadata stripped, like real Jira/monday.com)</button>
      <button id="t-malformed">Send malformed JSON</button>
      <button id="t-missing">Send webhook without an item ID</button>
    </div>
    <p class="muted" style="margin:10px 0 6px">Last request and response</p>
    <pre id="output">Edit a record above, or run a quick test.</pre>
  </section>

  <div class="cols">
    <section class="card">
      <h2>Recent pub/sub events</h2>
      <table><thead><tr><th>Time</th><th>Topic</th><th>Origin</th><th>Status</th><th>Subscribers</th><th>Event / correlation</th></tr></thead>
        <tbody id="event-rows"></tbody></table>
    </section>
    <section class="card">
      <h2>Outbound webhooks fired</h2>
      <table><thead><tr><th>Time</th><th>To</th><th>Record</th><th>Status</th><th>Signature</th></tr></thead>
        <tbody id="delivery-rows"></tbody></table>
    </section>
  </div>
</main>

<script>
(() => {
  "use strict";
  const code = new URLSearchParams(location.search).get("code");
  const api = (path) => "/api/" + path + (code ? "?code=" + encodeURIComponent(code) : "");
  const $ = (id) => document.getElementById(id);
  let state = null;
  let lastWebhook = null;
  let highlight = new Set();

  const uuid = () => (crypto.randomUUID ? crypto.randomUUID()
    : "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, c => {
        const r = Math.random() * 16 | 0; return (c === "x" ? r : (r & 0x3 | 0x8)).toString(16); }));

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }
  function pill(text) {
    const kind = /accepted|delivered|published|created|updated|ok/.test(text) ? "ok"
      : /ignored|duplicate|recorded|unchanged|skipped/.test(text) ? "warn"
      : /error|failed/.test(text) ? "bad" : "";
    return el("span", text, "pill " + kind);
  }
  function time(iso) { return iso ? new Date(iso).toLocaleTimeString() : ""; }
  function row(cells, key) {
    const tr = document.createElement("tr");
    if (key && highlight.has(key)) tr.className = "flash";
    for (const c of cells) {
      const td = document.createElement("td");
      if (c instanceof Node) td.appendChild(c); else td.textContent = c ?? "—";
      tr.appendChild(td);
    }
    return tr;
  }
  function fillSelect(select, values, current) {
    select.replaceChildren(...values.map(v => { const o = el("option", v.label ?? v); o.value = v.value ?? v; return o; }));
    if (current !== undefined && values.some(v => String(v.value ?? v) === String(current))) select.value = current;
  }

  async function call(method, path, body, headers) {
    const init = { method, headers: { ...(headers || {}) } };
    if (body !== undefined) {
      init.body = typeof body === "string" ? body : JSON.stringify(body);
      init.headers["Content-Type"] = "application/json";
    }
    const res = await fetch(api(path), init);
    const text = await res.text();
    let data; try { data = JSON.parse(text); } catch { data = text; }
    return { status: res.status, data };
  }

  function show(label, request, response) {
    $("output").textContent = label + "\n\nRequest:\n" + JSON.stringify(request, null, 2)
      + "\n\nResponse (HTTP " + response.status + "):\n"
      + (typeof response.data === "string" ? response.data : JSON.stringify(response.data, null, 2));
  }

  async function refresh() {
    const res = await call("GET", "sync/state");
    if (res.status !== 200) { $("output").textContent = "Could not load state (HTTP " + res.status + "). In Azure, open this page with ?code=<function key>."; return; }
    state = res.data;
    render();
  }

  function render() {
    const o = state.options;
    $("config").textContent = "Outbound: Jira " + (state.config.jira_callback_url_set ? "URL set" : "recorded only")
      + " · monday.com " + (state.config.monday_callback_url_set ? "URL set" : "recorded only")
      + (state.config.signing_secret_is_ephemeral ? " · signing secret: temporary" : "");

    $("monday-rows").replaceChildren(...state.monday_items.map(i =>
      row([i.item_id, i.name, i.status, i.priority, i.assignee, i.jira_issue_key, time(i.updated_at)], "m" + i.item_id)));
    $("jira-rows").replaceChildren(...state.jira_issues.map(i =>
      row([i.key, i.summary, i.status, i.priority, i.assignee, i.monday_item_id, time(i.updated_at)], "j" + i.key)));

    const mSel = $("m-id").value, jSel = $("j-key").value;
    fillSelect($("m-id"), state.monday_items.map(i => ({ value: i.item_id, label: i.item_id + " – " + i.name })), mSel);
    fillSelect($("j-key"), state.jira_issues.map(i => ({ value: i.key, label: i.key + " – " + i.summary })), jSel);
    fillSelect($("m-status"), o.monday_statuses); fillSelect($("m-priority"), o.monday_priorities);
    fillSelect($("j-status"), o.jira_statuses); fillSelect($("j-priority"), o.jira_priorities);
    loadMondayForm(); loadJiraForm();

    $("event-rows").replaceChildren(...state.events.map(e => {
      const subs = (e.subscribers || []).map(s => s.subscriber + (s.ok ? " ✓" : " ✗ " + s.error)).join("\n");
      const ids = el("span", e.event_id.slice(0, 18) + "…\n" + (e.correlation_id || "").slice(0, 8) + "…", "mono");
      ids.style.whiteSpace = "pre"; ids.title = e.event_id + "\n" + e.correlation_id;
      const s = el("span", subs || "—"); s.style.whiteSpace = "pre";
      return row([time(e.occurred_at), e.topic + (e.action ? " (" + e.action + ")" : ""), e.origin, pill(e.status), s, ids]);
    }));
    $("delivery-rows").replaceChildren(...state.outbound_webhooks.map(d => {
      const p = d.payload, rec = p.issue ? p.issue.key : (p.event ? p.event.pulseId : "");
      const sig = el("span", d.headers["X-Signature-SHA256"].slice(0, 22) + "…", "mono");
      sig.title = d.headers["X-Signature-SHA256"];
      return row([time(d.sent_at), d.target_system, rec, pill(d.status + (d.http_status ? " " + d.http_status : "")), sig]);
    }));
  }

  function loadMondayForm() {
    const item = state.monday_items.find(i => String(i.item_id) === $("m-id").value);
    if (!item) return;
    $("m-name").value = item.name; $("m-status").value = item.status;
    $("m-priority").value = item.priority; $("m-assignee").value = item.assignee || "";
  }
  function loadJiraForm() {
    const issue = state.jira_issues.find(i => i.key === $("j-key").value);
    if (!issue) return;
    $("j-summary").value = issue.summary; $("j-status").value = issue.status;
    $("j-priority").value = issue.priority; $("j-assignee").value = issue.assignee || "";
  }

  async function sendWebhook(label, path, body, headers) {
    lastWebhook = { path, body, headers };
    const res = await call("POST", path, body, headers);
    show(label, { path: "/api/" + path, headers: headers || {}, body }, res);
    highlight = new Set();
    const rec = res.data && res.data.record;
    if (rec) highlight.add(rec.key ? "j" + rec.key : "m" + rec.item_id);
    for (const s of (res.data && res.data.syncs) || []) highlight.add(s.direction === "monday->jira" ? "j" + s.target_id : "m" + s.target_id);
    await refresh();
  }

  function mondayBody() {
    const id = Number($("m-id").value);
    const item = state.monday_items.find(i => i.item_id === id);
    return { event: {
      type: "update_column_value", boardId: item ? item.board_id : 5001, pulseId: id, pulseName: $("m-name").value,
      columnValues: { name: $("m-name").value, status: $("m-status").value, priority: $("m-priority").value, assignee: $("m-assignee").value || null },
      triggerUuid: uuid(), triggerTime: new Date().toISOString() } };
  }
  function jiraBody() {
    const key = $("j-key").value, a = $("j-assignee").value;
    return { webhookEvent: "jira:issue_updated", timestamp: Date.now(), issue: { key, fields: {
      summary: $("j-summary").value, status: { name: $("j-status").value }, priority: { name: $("j-priority").value },
      assignee: a ? { displayName: a } : null } } };
  }

  async function busy(button, fn) {
    button.disabled = true;
    try { await fn(); } catch (err) { $("output").textContent = "Request failed: " + err; } finally { button.disabled = false; }
  }

  $("m-id").addEventListener("change", loadMondayForm);
  $("j-key").addEventListener("change", loadJiraForm);
  $("monday-form").addEventListener("submit", ev => { ev.preventDefault();
    busy(ev.submitter, () => sendWebhook("monday.com webhook", "monday/webhook", mondayBody())); });
  $("jira-form").addEventListener("submit", ev => { ev.preventDefault();
    busy(ev.submitter, () => sendWebhook("Jira webhook", "jira/webhook", jiraBody(), { "X-Atlassian-Webhook-Identifier": uuid() })); });

  $("t-challenge").onclick = ev => busy(ev.target, () => sendWebhook("Challenge handshake", "monday/webhook", { challenge: "challenge-" + uuid().slice(0, 8) }));
  $("t-duplicate").onclick = ev => busy(ev.target, async () => {
    if (!lastWebhook) { $("output").textContent = "Fire a monday.com or Jira webhook first."; return; }
    await sendWebhook("Duplicate (same event ID)", lastWebhook.path, lastWebhook.body, lastWebhook.headers);
  });
  function echo(stripMetadata) {
    return ev => busy(ev.target, async () => {
      const d = state && state.outbound_webhooks[0];
      if (!d) { $("output").textContent = "No outbound webhook yet. Edit a linked record first."; return; }
      const body = JSON.parse(JSON.stringify(d.payload));
      const headers = {};
      if (stripMetadata) {
        delete body.sync_metadata;
        if (body.event) body.event.triggerUuid = uuid();
        else headers["X-Atlassian-Webhook-Identifier"] = uuid();
      } else {
        headers["X-Sync-Origin"] = d.headers["X-Sync-Origin"];
        headers["X-Correlation-Id"] = d.headers["X-Correlation-Id"];
      }
      const path = d.target_system === "jira" ? "jira/webhook" : "monday/webhook";
      await sendWebhook("Echo of outbound webhook " + (stripMetadata ? "(metadata stripped)" : "(with sync metadata)"), path, body, headers);
    });
  }
  $("t-echo-meta").onclick = echo(false);
  $("t-echo-plain").onclick = echo(true);
  $("t-malformed").onclick = ev => busy(ev.target, () => sendWebhook("Malformed JSON", "monday/webhook", "{\"event\": {\"pulseId\": 1001,"));
  $("t-missing").onclick = ev => busy(ev.target, () => sendWebhook("Missing item ID", "monday/webhook", { event: { columnValues: { status: "Done" }, triggerUuid: uuid() } }));
  $("refresh").onclick = ev => busy(ev.target, refresh);
  $("reset").onclick = ev => busy(ev.target, async () => {
    const res = await call("POST", "sync/reset");
    show("Reset sample data", { path: "/api/sync/reset" }, res); lastWebhook = null; highlight = new Set(); await refresh();
  });

  refresh();
})();
</script>
</body>
</html>
"""
