/* ═══════════════════════════════════════════════════════════════════════════
   PR Review Agent — Frontend Application
   Handles: SSE streaming, diff rendering, findings display, export
   ═══════════════════════════════════════════════════════════════════════════ */

// ── State ───────────────────────────────────────────────────────────────────
let appState = {
  mode: "url",        // "url" | "diff"
  reviewData: null,   // full result from backend
  activeFile: null,   // currently selected file index
  activeFilter: "all",
};

// ── Persistence: restore API keys from localStorage ─────────────────────────
(function restoreKeys() {
  const gk = localStorage.getItem("pr_review_gemini_key");
  const gt = localStorage.getItem("pr_review_github_token");
  if (gk) document.getElementById("gemini-key").value = gk;
  if (gt) document.getElementById("github-token").value = gt;
})();

// ── Mode Toggle ─────────────────────────────────────────────────────────────
function toggleMode(mode) {
  appState.mode = mode;
  document.querySelectorAll(".toggle-row button").forEach(b => b.classList.toggle("active", b.dataset.mode === mode));
  document.getElementById("url-group").classList.toggle("section-hidden", mode !== "url");
  document.getElementById("diff-group").classList.toggle("section-hidden", mode !== "diff");
}

// ── Settings Toggle ─────────────────────────────────────────────────────────
function toggleSettings() {
  const panel = document.getElementById("settings-panel");
  const btn = document.getElementById("settings-toggle");
  panel.classList.toggle("open");
  btn.classList.toggle("open");
}

// ── Section Visibility ──────────────────────────────────────────────────────
function showSection(id) {
  ["input-section", "analyzing-section", "results-section"].forEach(s => {
    document.getElementById(s).classList.toggle("section-hidden", s !== id);
  });
  document.getElementById("new-review-btn").style.display = id === "results-section" ? "" : "none";
}

// ── Reset ───────────────────────────────────────────────────────────────────
function resetApp() {
  appState.reviewData = null;
  appState.activeFile = null;
  appState.activeFilter = "all";
  showSection("input-section");
  document.getElementById("error-banner").classList.add("section-hidden");

  // Reset agent rows
  document.querySelectorAll(".agent-row").forEach(row => {
    row.classList.remove("active", "done");
    row.querySelector(".agent-status").textContent = "Waiting…";
    row.querySelector(".agent-spinner").style.display = "none";
  });
}
document.getElementById("new-review-btn").addEventListener("click", resetApp);

// ── Show Error ──────────────────────────────────────────────────────────────
function showError(msg) {
  document.getElementById("error-message").textContent = msg;
  document.getElementById("error-banner").classList.remove("section-hidden");
}

// ── Start Review ────────────────────────────────────────────────────────────
async function startReview() {
  const geminiKey = document.getElementById("gemini-key").value.trim();
  if (!geminiKey) {
    // Auto-open settings if key missing
    if (!document.getElementById("settings-panel").classList.contains("open")) toggleSettings();
    document.getElementById("gemini-key").focus();
    showError("Please provide your Gemini API key in Settings.");
    return;
  }

  // Save keys
  localStorage.setItem("pr_review_gemini_key", geminiKey);
  const ghToken = document.getElementById("github-token").value.trim();
  if (ghToken) localStorage.setItem("pr_review_github_token", ghToken);

  const payload = { gemini_api_key: geminiKey };
  if (appState.mode === "url") {
    const url = document.getElementById("pr-url").value.trim();
    if (!url) { document.getElementById("pr-url").focus(); showError("Enter a PR URL."); return; }
    payload.pr_url = url;
  } else {
    const diff = document.getElementById("diff-text").value.trim();
    if (!diff) { document.getElementById("diff-text").focus(); showError("Paste a diff."); return; }
    payload.diff_text = diff;
  }

  document.getElementById("error-banner").classList.add("section-hidden");
  showSection("analyzing-section");

  try {
    const resp = await fetch("/api/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      const text = await resp.text();
      showError(`Server error: ${resp.status} — ${text}`);
      showSection("input-section");
      return;
    }

    // ── Read SSE stream ───────────────────────────────────────────
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // Parse complete SSE events
      const parts = buffer.split("\n\n");
      buffer = parts.pop(); // keep incomplete part

      for (const part of parts) {
        for (const line of part.split("\n")) {
          if (!line.startsWith("data: ")) continue;
          try {
            const event = JSON.parse(line.slice(6));
            handleSSEEvent(event);
          } catch (e) { /* ignore malformed */ }
        }
      }
    }
  } catch (err) {
    showError(`Connection failed: ${err.message}`);
    showSection("input-section");
  }
}

// ── SSE Event Handler ───────────────────────────────────────────────────────
const NODE_MAP = {
  fetch_pr: "agent-fetch",
  parse_diff: "agent-parse",
  review_agents: "agent-review",
  summarize: "agent-summary",
};

function handleSSEEvent(event) {
  if (event.type === "progress") {
    const elId = NODE_MAP[event.node];
    if (!elId) return;
    const row = document.getElementById(elId);
    if (!row) return;

    if (event.status === "running") {
      row.classList.add("active");
      row.classList.remove("done");
      row.querySelector(".agent-status").textContent = "Analyzing…";
      row.querySelector(".agent-spinner").style.display = "";
    } else if (event.status === "done") {
      row.classList.remove("active");
      row.classList.add("done");
      row.querySelector(".agent-spinner").style.display = "none";

      // Build status message from agent_logs
      if (event.agent_logs && event.agent_logs.length) {
        const parts = event.agent_logs.map(l => {
          if (l.finding_count > 0) return `${l.agent}: ${l.finding_count} finding(s)`;
          return l.message || "Done";
        });
        row.querySelector(".agent-status").textContent = parts.join(" · ");
      } else {
        row.querySelector(".agent-status").textContent = "Done";
      }
    }
  } else if (event.type === "complete") {
    appState.reviewData = event.result;
    renderResults(event.result);
    showSection("results-section");
  } else if (event.type === "error") {
    showError(event.message);
    showSection("input-section");
  }
}

// ── Render Results ──────────────────────────────────────────────────────────
function renderResults(data) {
  // Score badge
  const score = data.overall_score || 0;
  const badge = document.getElementById("score-badge");
  badge.textContent = score;
  badge.className = "score-badge " + (score >= 75 ? "high" : score >= 50 ? "mid" : "low");

  // PR Title & meta
  const meta = data.pr_metadata || {};
  document.getElementById("pr-title").textContent = meta.title || "Review Results";
  const metaEl = document.getElementById("pr-meta");
  metaEl.innerHTML = "";
  if (meta.author) addMeta(metaEl, "👤", meta.author);
  if (meta.base_branch && meta.base_branch !== "—") addMeta(metaEl, "🔀", `${meta.head_branch} → ${meta.base_branch}`);
  if (meta.changed_files) addMeta(metaEl, "📁", `${meta.changed_files} file(s)`);
  if (meta.additions || meta.deletions) addMeta(metaEl, "±", `+${meta.additions || 0} / −${meta.deletions || 0}`);

  // Summary
  document.getElementById("summary-text").textContent = data.summary || "No summary available.";
  const pills = document.getElementById("meta-pills");
  pills.innerHTML = "";
  if (data.change_type) pills.innerHTML += `<span class="pill">${data.change_type}</span>`;
  if (data.risk_level) pills.innerHTML += `<span class="pill risk-${data.risk_level}">${data.risk_level} risk</span>`;

  // File tabs
  renderFileTabs(data.parsed_files || []);

  // Findings
  renderFindings(data.findings || []);

  // Update tab counts
  updateTabCounts(data.findings || []);
}

function addMeta(parent, icon, text) {
  const el = document.createElement("span");
  el.textContent = `${icon} ${text}`;
  parent.appendChild(el);
}

// ── File Tabs ───────────────────────────────────────────────────────────────
function renderFileTabs(files) {
  const container = document.getElementById("file-tabs");
  container.innerHTML = "";
  if (!files.length) return;

  files.forEach((file, idx) => {
    const btn = document.createElement("button");
    btn.className = "file-tab" + (idx === 0 ? " active" : "");
    const status = file.status || "modified";
    btn.innerHTML = `<span class="status-dot ${status}"></span>${basename(file.filename)}`;
    btn.title = file.filename;
    btn.onclick = () => selectFile(idx);
    container.appendChild(btn);
  });

  selectFile(0);
}

function basename(path) {
  return path ? path.split("/").pop() : path;
}

function selectFile(idx) {
  appState.activeFile = idx;
  document.querySelectorAll(".file-tab").forEach((t, i) => t.classList.toggle("active", i === idx));
  const files = appState.reviewData?.parsed_files || [];
  if (files[idx]) renderDiff(files[idx]);
}

// ── Diff Renderer ───────────────────────────────────────────────────────────
function renderDiff(file) {
  const container = document.getElementById("diff-view");
  container.innerHTML = "";

  if (!file.hunks || !file.hunks.length) {
    container.innerHTML = `<div class="diff-empty">No diff content for this file</div>`;
    return;
  }

  const findings = appState.reviewData?.findings || [];
  // Build a map: filename+line → findings
  const annotationMap = {};
  findings.forEach(f => {
    if (f.file && f.line) {
      const key = f.line;
      if (!annotationMap[key]) annotationMap[key] = [];
      annotationMap[key].push(f);
    }
  });

  file.hunks.forEach(hunk => {
    // Hunk header
    const header = document.createElement("div");
    header.className = "diff-hunk-header";
    header.textContent = `@@ −${hunk.old_start},${hunk.old_count} +${hunk.new_start},${hunk.new_count} @@ ${hunk.header || ""}`;
    container.appendChild(header);

    // Lines
    hunk.lines.forEach(line => {
      const row = document.createElement("div");
      row.className = `diff-line ${line.type}`;

      // Line numbers
      const oldNum = document.createElement("span");
      oldNum.className = "line-num";
      oldNum.textContent = line.old_line ?? "";

      const newNum = document.createElement("span");
      newNum.className = "line-num";
      newNum.textContent = line.new_line ?? "";

      const content = document.createElement("span");
      content.className = "line-content";
      content.textContent = line.content;

      row.appendChild(oldNum);
      row.appendChild(newNum);
      row.appendChild(content);

      // Annotation markers
      const lineNo = line.new_line || line.old_line;
      const fileFindings = findings.filter(f =>
        f.line === lineNo && (!f.file || file.filename.endsWith(f.file) || f.file.endsWith(basename(file.filename)))
      );
      if (fileFindings.length) {
        const marker = document.createElement("span");
        marker.className = `annotation-marker ${fileFindings[0].severity}`;
        marker.title = fileFindings.map(f => `[${f.severity}] ${f.title}`).join("\n");
        row.appendChild(marker);
        row.style.cursor = "pointer";
        row.onclick = () => scrollToFinding(fileFindings[0]);
      }

      container.appendChild(row);
    });
  });
}

// ── Findings Renderer ───────────────────────────────────────────────────────
function renderFindings(findings) {
  const container = document.getElementById("findings-list");
  document.getElementById("findings-count").textContent = findings.length;

  if (!findings.length) {
    container.innerHTML = `<div class="empty-state"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="m5 12 5 5L20 7"/></svg><span>No issues found — clean code!</span></div>`;
    return;
  }

  // Sort: critical > high > medium > low > info
  const order = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };
  const sorted = [...findings].sort((a, b) => (order[a.severity] ?? 5) - (order[b.severity] ?? 5));

  container.innerHTML = "";
  sorted.forEach((f, i) => {
    const card = document.createElement("div");
    card.className = `finding-card animate-in delay-${Math.min(i, 4)}`;
    card.dataset.agent = f.agent || "";
    card.dataset.severity = f.severity || "";
    card.id = `finding-${i}`;

    const agentLabel = { security: "🛡️ Security", bugs: "🐛 Bugs", style: "✨ Style" }[f.agent] || f.agent;

    card.innerHTML = `
      <div class="finding-top">
        <span class="severity-badge ${f.severity}">${f.severity}</span>
        <span class="finding-title">${esc(f.title)}</span>
      </div>
      <div class="finding-desc">${esc(f.description)}</div>
      <div class="finding-meta">
        <span>${agentLabel}</span>
        ${f.file ? `<code>${esc(f.file)}${f.line ? `:${f.line}` : ""}</code>` : ""}
      </div>
      ${f.suggestion ? `<div class="finding-suggestion">💡 ${esc(f.suggestion)}</div>` : ""}
    `;

    // Click to jump to file/line
    if (f.file) {
      card.style.cursor = "pointer";
      card.addEventListener("click", () => jumpToFile(f));
    }

    container.appendChild(card);
  });

  applyFilter(appState.activeFilter);
}

function updateTabCounts(findings) {
  const counts = { all: findings.length, security: 0, bugs: 0, style: 0 };
  findings.forEach(f => { if (counts[f.agent] !== undefined) counts[f.agent]++; });

  document.querySelectorAll(".findings-tab").forEach(tab => {
    const filter = tab.dataset.filter;
    const existing = tab.querySelector(".tab-count");
    if (existing) existing.remove();
    if (counts[filter] !== undefined) {
      const badge = document.createElement("span");
      badge.className = "tab-count";
      badge.textContent = counts[filter];
      tab.appendChild(badge);
    }
  });
}

function filterFindings(filter) {
  appState.activeFilter = filter;
  document.querySelectorAll(".findings-tab").forEach(t => t.classList.toggle("active", t.dataset.filter === filter));
  applyFilter(filter);
}

function applyFilter(filter) {
  document.querySelectorAll(".finding-card").forEach(card => {
    const show = filter === "all" || card.dataset.agent === filter;
    card.style.display = show ? "" : "none";
  });
}

function jumpToFile(finding) {
  const files = appState.reviewData?.parsed_files || [];
  const idx = files.findIndex(f => f.filename === finding.file || finding.file.endsWith(basename(f.filename)));
  if (idx >= 0 && idx !== appState.activeFile) selectFile(idx);

  // Try scrolling to the line
  setTimeout(() => {
    const lines = document.querySelectorAll(".diff-line");
    for (const line of lines) {
      const nums = line.querySelectorAll(".line-num");
      if (nums[1] && nums[1].textContent == finding.line) {
        line.scrollIntoView({ behavior: "smooth", block: "center" });
        line.style.background = "var(--primary-muted)";
        setTimeout(() => line.style.background = "", 2000);
        break;
      }
    }
  }, 100);
}

function scrollToFinding(finding) {
  const findings = appState.reviewData?.findings || [];
  const idx = findings.indexOf(finding);
  const el = document.getElementById(`finding-${idx}`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.style.borderColor = "var(--primary)";
    setTimeout(() => el.style.borderColor = "", 2000);
  }
}

// ── Export ───────────────────────────────────────────────────────────────────
function exportMarkdown() {
  const data = appState.reviewData;
  if (!data) return;

  const meta = data.pr_metadata || {};
  const lines = [
    `# PR Review: ${meta.title || "Review"}`,
    "",
    `**Score:** ${data.overall_score}/100 · **Risk:** ${data.risk_level} · **Type:** ${data.change_type}`,
    "",
    `## Summary`,
    data.summary || "N/A",
    "",
    `## Findings (${(data.findings || []).length})`,
    "",
  ];

  (data.findings || []).forEach((f, i) => {
    lines.push(`### ${i + 1}. [${f.severity.toUpperCase()}] ${f.title}`);
    lines.push(`- **Agent:** ${f.agent}`);
    if (f.file) lines.push(`- **File:** \`${f.file}${f.line ? `:${f.line}` : ""}\``);
    lines.push(`- ${f.description}`);
    if (f.suggestion) lines.push(`- 💡 **Fix:** ${f.suggestion}`);
    lines.push("");
  });

  const blob = new Blob([lines.join("\n")], { type: "text/markdown" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `pr-review-${Date.now()}.md`;
  a.click();
  URL.revokeObjectURL(url);
}

// ── Util ────────────────────────────────────────────────────────────────────
function esc(str) {
  if (!str) return "";
  const d = document.createElement("div");
  d.textContent = str;
  return d.innerHTML;
}
