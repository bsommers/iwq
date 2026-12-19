"""Embedded zero-dependency Web Frontend assets (HTML, CSS, JS) served by iwq-httpd."""

from __future__ import annotations

INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>IWQ — Idea Work Queue</title>
  <link rel="stylesheet" href="/ui/app.css" />
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <span class="badge">IWQ</span>
      <h1>Idea Work Queue</h1>
      <span id="sse-indicator" class="pill pill-muted">connecting...</span>
    </div>
    <div class="top-actions">
      <button id="btn-refresh" type="button" class="btn btn-secondary">Refresh</button>
      <button id="btn-reap" type="button" class="btn btn-warning">Reap Expired</button>
    </div>
  </header>

  <main class="layout">
    <section class="panel capture-panel">
      <h2>Capture Idea</h2>
      <form id="capture-form">
        <label>
          <span>Title *</span>
          <input id="f-title" type="text" maxlength="160" required placeholder="e.g., Rust JSON Diff CLI" />
        </label>

        <div class="row-2">
          <label>
            <span>Target Profile</span>
            <select id="f-profile">
              <option value="auto">auto</option>
              <option value="darkos-cvm">darkos-cvm</option>
              <option value="bilterm-claude">bilterm-claude</option>
              <option value="bilterm-agy">bilterm-agy</option>
              <option value="mad-routed">mad-routed</option>
              <option value="devvm">devvm</option>
              <option value="om1-remote">om1-remote</option>
            </select>
          </label>
          <label>
            <span>Priority: <strong id="f-priority-val">50</strong></span>
            <input id="f-priority" type="range" min="0" max="100" value="50" />
          </label>
        </div>

        <div class="row-2">
          <label>
            <span>Target Repo (optional)</span>
            <input id="f-repo" type="text" placeholder="~/src/projects/my-tool" />
          </label>
          <label>
            <span>Starter Template</span>
            <select id="f-template">
              <option value="blank">Blank</option>
              <option value="cli">CLI Tool</option>
              <option value="service">HTTP + MCP Service</option>
              <option value="bugfix">Bugfix / Refactor</option>
              <option value="vm">Cross-OS VM Build</option>
            </select>
          </label>
        </div>

        <div class="row-2">
          <label>
            <span>Tags (comma-separated)</span>
            <input id="f-tags" type="text" placeholder="rust, cli, tools" />
          </label>
          <label>
            <span>Capabilities Required</span>
            <input id="f-caps" type="text" placeholder="cvm, bilterm" />
          </label>
        </div>

        <label>
          <span>Specification (Markdown)</span>
          <textarea id="f-spec" rows="8" placeholder="Describe goals, constraints, interfaces, and verification gates..."></textarea>
        </label>

        <div class="form-actions">
          <button type="submit" class="btn btn-primary">Enqueue Idea (Ctrl+Enter)</button>
          <span id="form-status" class="status-msg"></span>
        </div>
      </form>
    </section>

    <section class="panel board-panel">
      <div class="board-header">
        <h2>Queue</h2>
        <input id="f-search" type="search" placeholder="Search title, ID, tags..." />
      </div>
      <div id="status-filters" class="filter-bar">
        <button type="button" class="chip active" data-status="">all</button>
        <button type="button" class="chip" data-status="pending">pending</button>
        <button type="button" class="chip" data-status="leased">leased</button>
        <button type="button" class="chip" data-status="building">building</button>
        <button type="button" class="chip" data-status="completed">completed</button>
        <button type="button" class="chip" data-status="dead_letter">dead_letter</button>
        <button type="button" class="chip" data-status="cancelled">cancelled</button>
      </div>
      <div id="idea-list" class="idea-list"></div>
    </section>

    <section class="panel detail-panel">
      <div class="detail-header">
        <h2>Details &amp; Audit Events</h2>
        <button id="btn-cancel-idea" type="button" class="btn btn-danger" disabled>Cancel Idea</button>
      </div>
      <div id="detail-empty" class="muted">Select an idea from the queue to inspect its spec, lease, and audit events.</div>
      <div id="detail-body" class="hidden">
        <div class="meta-grid">
          <div><span class="k">ID</span> <code id="d-id"></code></div>
          <div><span class="k">Status</span> <strong id="d-status"></strong></div>
          <div><span class="k">Profile</span> <span id="d-profile"></span></div>
          <div><span class="k">Priority</span> <span id="d-priority"></span></div>
          <div><span class="k">Lease Owner</span> <span id="d-owner"></span></div>
          <div><span class="k">Lease Epoch</span> <span id="d-epoch"></span></div>
        </div>
        <h3 id="d-title"></h3>
        <pre id="d-spec" class="spec-box"></pre>
        <h4>Audit Events</h4>
        <ul id="d-events" class="event-list"></ul>
      </div>
    </section>
  </main>

  <script src="/ui/app.js"></script>
</body>
</html>
"""

APP_CSS = """:root {
  --bg: #0b1120;
  --panel: #111827;
  --border: #1f2937;
  --text: #e5e7eb;
  --muted: #9ca3af;
  --accent: #38bdf8;
  --ok: #22c55e;
  --warn: #f59e0b;
  --danger: #ef4444;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
  background: var(--bg);
  color: var(--text);
}
.topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
  background: #0f172a;
}
.brand { display: flex; align-items: center; gap: 12px; }
.brand h1 { font-size: 1.1rem; margin: 0; }
.badge {
  background: var(--accent);
  color: #082f49;
  font-weight: 700;
  padding: 3px 8px;
  border-radius: 6px;
  font-size: 0.85rem;
}
.layout {
  display: grid;
  grid-template-columns: 360px 1fr 1fr;
  gap: 14px;
  padding: 14px;
  min-height: calc(100vh - 58px);
}
@media (max-width: 1120px) {
  .layout { grid-template-columns: 1fr; }
}
.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.panel h2 { margin: 0; font-size: 1rem; color: var(--accent); }
label { display: flex; flex-direction: column; gap: 4px; font-size: 0.85rem; color: var(--muted); }
input, select, textarea {
  background: #0b1220;
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 7px 9px;
  font: inherit;
}
.row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.btn {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 7px 12px;
  cursor: pointer;
  font-weight: 600;
  color: var(--text);
  background: #1e293b;
}
.btn-primary { background: #0284c7; border-color: #0369a1; }
.btn-warning { background: #b45309; border-color: #92400e; }
.btn-danger { background: #b91c1c; border-color: #991b1b; }
.btn:disabled { opacity: 0.45; cursor: not-allowed; }
.form-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.status-msg { font-size: 0.82rem; color: var(--ok); }
.board-header, .detail-header { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.filter-bar { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  background: #0b1220;
  border: 1px solid var(--border);
  color: var(--muted);
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 0.78rem;
  cursor: pointer;
}
.chip.active { background: #0369a1; color: #fff; border-color: var(--accent); }
.idea-list { display: flex; flex-direction: column; gap: 8px; overflow-y: auto; max-height: 70vh; }
.idea-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px;
  background: #0b1220;
  cursor: pointer;
}
.idea-card.selected { border-color: var(--accent); }
.idea-top { display: flex; justify-content: space-between; font-size: 0.78rem; color: var(--muted); }
.idea-title { font-weight: 600; margin-top: 4px; }
.pill { font-size: 0.75rem; padding: 2px 8px; border-radius: 999px; background: #1e293b; }
.pill-live { background: #14532d; color: #86efac; }
.pill-muted { color: var(--muted); }
.meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; font-size: 0.82rem; }
.k { color: var(--muted); margin-right: 4px; }
.spec-box {
  background: #0b1220;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 10px;
  white-space: pre-wrap;
  max-height: 220px;
  overflow-y: auto;
  font-size: 0.84rem;
}
.event-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 5px; max-height: 220px; overflow-y: auto; }
.event-list li { background: #0b1220; border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 0.78rem; }
.hidden { display: none; }
.muted { color: var(--muted); font-size: 0.88rem; }
"""

APP_JS = """(() => {
  const TEMPLATES = {
    blank: "",
    cli: "## Goal\\nBuild a single-purpose CLI utility.\\n\\n## Acceptance\\n- Zero-dependency or minimal runtime\\n- `--json` output flag\\n- Unit and smoke tests passing via `scripts/verify.sh`\\n",
    service: "## Goal\\nBuild a loopback HTTP + Streamable MCP service.\\n\\n## Acceptance\\n- `/health` endpoint and OpenAPI spec\\n- Loopback Host guard\\n- Automated integration test suite\\n",
    bugfix: "## Problem\\nDescribe the observed failure and reproduction steps.\\n\\n## Acceptance\\n- Regression test failing before fix, passing after fix\\n",
    vm: "## Goal\\nCross-OS build and verification using prov-vm / *-devvm.\\n\\n## Acceptance\\n- Verified inside target VM guest\\n"
  };

  let allIdeas = [];
  let selectedId = null;
  let statusFilter = "";

  const $ = (id) => document.getElementById(id);

  $("f-priority").addEventListener("input", () => {
    $("f-priority-val").textContent = $("f-priority").value;
  });

  $("f-template").addEventListener("change", () => {
    const key = $("f-template").value;
    if (TEMPLATES[key] !== undefined && !$("f-spec").value.trim()) {
      $("f-spec").value = TEMPLATES[key];
    } else if (TEMPLATES[key]) {
      $("f-spec").value = TEMPLATES[key];
    }
  });

  async function api(path, opts = {}) {
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function splitCsv(raw) {
    return raw.split(",").map((s) => s.trim()).filter(Boolean);
  }

  async function refreshList() {
    const qs = statusFilter ? `?status=${encodeURIComponent(statusFilter)}&limit=100` : "?limit=100";
    const data = await api(`/v1/ideas${qs}`);
    allIdeas = data.ideas || [];
    renderList();
    if (selectedId) {
      await loadDetail(selectedId);
    }
  }

  function renderList() {
    const q = $("f-search").value.trim().toLowerCase();
    const listEl = $("idea-list");
    listEl.textContent = "";
    const filtered = allIdeas.filter((it) => {
      if (!q) return true;
      const hay = `${it.idea_id} ${it.title} ${(it.tags || []).join(" ")}`.toLowerCase();
      return hay.includes(q);
    });
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "No ideas match the current filter.";
      listEl.appendChild(empty);
      return;
    }
    for (const it of filtered) {
      const card = document.createElement("div");
      card.className = `idea-card${it.idea_id === selectedId ? " selected" : ""}`;
      card.addEventListener("click", () => loadDetail(it.idea_id));

      const top = document.createElement("div");
      top.className = "idea-top";
      const left = document.createElement("span");
      left.textContent = `${it.idea_id} · p=${it.priority}`;
      const right = document.createElement("span");
      right.className = "pill";
      right.textContent = it.status;
      top.append(left, right);

      const title = document.createElement("div");
      title.className = "idea-title";
      title.textContent = it.title;

      card.append(top, title);
      listEl.appendChild(card);
    }
  }

  async function loadDetail(ideaId) {
    selectedId = ideaId;
    renderList();
    try {
      const [{ idea }, { events }] = await Promise.all([
        api(`/v1/ideas/${encodeURIComponent(ideaId)}`),
        api(`/v1/ideas/${encodeURIComponent(ideaId)}/events?limit=100`)
      ]);
      $("detail-empty").classList.add("hidden");
      $("detail-body").classList.remove("hidden");
      $("d-id").textContent = idea.idea_id;
      $("d-status").textContent = idea.status;
      $("d-profile").textContent = idea.target_profile;
      $("d-priority").textContent = String(idea.priority);
      $("d-owner").textContent = idea.lease_owner || "-";
      $("d-epoch").textContent = String(idea.lease_epoch);
      $("d-title").textContent = idea.title;
      $("d-spec").textContent = idea.spec_markdown || "(empty spec)";

      const terminal = ["completed", "failed", "dead_letter", "cancelled"].includes(idea.status);
      $("btn-cancel-idea").disabled = terminal;

      const evList = $("d-events");
      evList.textContent = "";
      for (const ev of events || []) {
        const li = document.createElement("li");
        li.textContent = `#${ev.event_id} [${ev.event_type}] actor=${ev.actor} epoch=${ev.lease_epoch} @ ${ev.created_at}`;
        evList.appendChild(li);
      }
    } catch (err) {
      $("form-status").textContent = err.message;
    }
  }

  async function submitIdea(ev) {
    if (ev) ev.preventDefault();
    const title = $("f-title").value.trim();
    if (!title) return;
    $("form-status").textContent = "Submitting...";
    try {
      const res = await api("/v1/ideas", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          spec_markdown: $("f-spec").value,
          priority: Number($("f-priority").value),
          target_profile: $("f-profile").value,
          repo_target: $("f-repo").value.trim(),
          tags: splitCsv($("f-tags").value),
          capabilities_required: splitCsv($("f-caps").value),
          actor: "web-ui"
        })
      });
      $("form-status").textContent = res.deduplicated
        ? `Deduplicated: ${res.idea.idea_id}`
        : `Queued: ${res.idea.idea_id}`;
      $("f-title").value = "";
      $("f-spec").value = "";
      selectedId = res.idea.idea_id;
      await refreshList();
    } catch (err) {
      $("form-status").textContent = `Error: ${err.message}`;
    }
  }

  $("capture-form").addEventListener("submit", submitIdea);
  $("f-spec").addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.key === "Enter") submitIdea(e);
  });
  $("f-search").addEventListener("input", renderList);
  $("btn-refresh").addEventListener("click", refreshList);
  $("btn-reap").addEventListener("click", async () => {
    await api("/v1/reap", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    await refreshList();
  });
  $("btn-cancel-idea").addEventListener("click", async () => {
    if (!selectedId) return;
    await api(`/v1/ideas/${encodeURIComponent(selectedId)}/cancel`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: "cancelled from web ui", actor: "web-ui" })
    });
    await refreshList();
  });

  for (const btn of $("status-filters").querySelectorAll(".chip")) {
    btn.addEventListener("click", () => {
      for (const b of $("status-filters").querySelectorAll(".chip")) b.classList.remove("active");
      btn.classList.add("active");
      statusFilter = btn.dataset.status || "";
      refreshList();
    });
  }

  function connectSse() {
    const ind = $("sse-indicator");
    const src = new EventSource("/v1/events/stream");
    src.onopen = () => {
      ind.textContent = "live SSE";
      ind.className = "pill pill-live";
    };
    src.onmessage = () => {
      refreshList();
    };
    src.onerror = () => {
      ind.textContent = "reconnecting...";
      ind.className = "pill pill-muted";
    };
  }

  refreshList();
  connectSse();
})();
"""
