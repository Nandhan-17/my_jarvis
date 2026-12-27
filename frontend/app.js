/* =====================================================================
   J.A.R.V.I.S. Command Interface — Frontend Controller
   Wired to FastAPI backend (default: https://my-jarvis-backend-wn65.onrender.com)
   ===================================================================== */

(() => {
  "use strict";

  const DEFAULT_API_BASE = "https://my-jarvis-backend-wn65.onrender.com";
  const STORAGE_KEY_API = "jarvis_api_base";

  const state = {
    apiBase: (localStorage.getItem(STORAGE_KEY_API) || DEFAULT_API_BASE).replace(/\/+$/, ""),
    mode: "chat", // "chat" | "code" | "decide"
    history: [], // [{ role: "user" | "assistant", content: string }]
    activeFacts: [],
    recentDecisions: [],
    selectedCategory: "all",
    lastDecision: null, // structured response from POST /decide
    lastDecisionRequest: null,
    latencyHistory: [], // last 14 request timings in ms
    isSending: false,
    timerId: null,
    timerStart: 0,
  };

  // -------------------------------------------------------------------
  // DOM References
  // -------------------------------------------------------------------
  const el = {
    headerHealthDot: document.getElementById("headerHealthDot"),
    headerHealthLabel: document.getElementById("headerHealthLabel"),
    headerModelValue: document.getElementById("headerModelValue"),
    headerLangValue: document.getElementById("headerLangValue"),
    refreshAllBtn: document.getElementById("refreshAllBtn"),
    apiSettingsBtn: document.getElementById("apiSettingsBtn"),
    apiConfigPopover: document.getElementById("apiConfigPopover"),
    closePopoverBtn: document.getElementById("closePopoverBtn"),
    apiBaseInput: document.getElementById("apiBaseInput"),
    saveApiBaseBtn: document.getElementById("saveApiBaseBtn"),

    leftPanel: document.getElementById("leftPanel"),
    rightPanel: document.getElementById("rightPanel"),
    toggleLeftBtn: document.getElementById("toggleLeftBtn"),
    toggleRightBtn: document.getElementById("toggleRightBtn"),
    drawerBackdrop: document.getElementById("drawerBackdrop"),

    statActiveFacts: document.getElementById("statActiveFacts"),
    statSupersededFacts: document.getElementById("statSupersededFacts"),
    statDecisions: document.getElementById("statDecisions"),
    categoryChips: document.getElementById("categoryChips"),
    factsList: document.getElementById("factsList"),
    decisionsList: document.getElementById("decisionsList"),
    factsTabView: document.getElementById("factsTabView"),
    decisionsTabView: document.getElementById("decisionsTabView"),
    miniTabs: document.querySelectorAll(".mini-tab"),

    rememberForm: document.getElementById("rememberForm"),
    factCategorySelect: document.getElementById("factCategorySelect"),
    factDedupeInput: document.getElementById("factDedupeInput"),
    factTextInput: document.getElementById("factTextInput"),
    rememberSubmitBtn: document.getElementById("rememberSubmitBtn"),
    rememberFeedback: document.getElementById("rememberFeedback"),

    reactorCore: document.getElementById("reactorCore"),
    reactorStateLabel: document.getElementById("reactorStateLabel"),
    reactorTimer: document.getElementById("reactorTimer"),
    reactorCaption: document.getElementById("reactorCaption"),
    reactorWaveBars: document.getElementById("reactorWaveBars"),

    chatStream: document.getElementById("chatStream"),
    welcomeState: document.getElementById("welcomeState"),
    commandForm: document.getElementById("commandForm"),
    commandInput: document.getElementById("commandInput"),
    sendBtn: document.getElementById("sendBtn"),
    clearChatBtn: document.getElementById("clearChatBtn"),
    modeButtons: document.querySelectorAll(".mode-btn"),

    telemetryStatusBadge: document.getElementById("telemetryStatusBadge"),
    teleProvider: document.getElementById("teleProvider"),
    teleModel: document.getElementById("teleModel"),
    teleApiKey: document.getElementById("teleApiKey"),
    teleLatency: document.getElementById("teleLatency"),
    storageRow: document.getElementById("storageRow"),
    latencyBars: document.getElementById("latencyBars"),
    telemetryAlerts: document.getElementById("telemetryAlerts"),

    criticVerdictBadge: document.getElementById("criticVerdictBadge"),
    criticContainer: document.getElementById("criticContainer"),
    toastStack: document.getElementById("toastStack"),
  };

  // -------------------------------------------------------------------
  // Utilities: HTML escaping, safe markdown rendering, toasts, time
  // -------------------------------------------------------------------

  function escapeHtml(raw) {
    return String(raw ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInlineMarkdown(escapedLine) {
    return escapedLine
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  }

  function renderSafeMarkdown(text) {
    const src = String(text ?? "").replace(/\r\n/g, "\n");
    const codeBlocks = [];
    const placeholderText = src.replace(/```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      const safeLang = escapeHtml(lang || "code");
      const safeCode = escapeHtml(code.replace(/\n$/, ""));
      codeBlocks.push(
        `<div class="code-block-wrap">` +
          `<div class="code-block-head"><span>${safeLang}</span>` +
          `<button class="copy-btn" type="button" data-copy-idx="${idx}">COPY</button></div>` +
          `<pre><code>${safeCode}</code></pre>` +
        `</div>`
      );
      return `@@CODEBLOCK_${idx}@@`;
    });

    const lines = placeholderText.split("\n");
    const html = [];
    let inList = false;

    const closeList = () => {
      if (inList) {
        html.push("</ul>");
        inList = false;
      }
    };

    for (const rawLine of lines) {
      const trimmed = rawLine.trim();
      if (!trimmed) {
        closeList();
        continue;
      }

      const codeMatch = trimmed.match(/^@@CODEBLOCK_(\d+)@@$/);
      if (codeMatch) {
        closeList();
        html.push(codeBlocks[Number(codeMatch[1])] || "");
        continue;
      }

      if (/^#{1,4}\s+/.test(trimmed)) {
        closeList();
        const heading = trimmed.replace(/^#{1,4}\s+/, "");
        html.push(`<h4>${formatInlineMarkdown(escapeHtml(heading))}</h4>`);
        continue;
      }

      if (/^[-*•]\s+/.test(trimmed) || /^\d+\.\s+/.test(trimmed)) {
        if (!inList) {
          html.push("<ul>");
          inList = true;
        }
        const item = trimmed.replace(/^(?:[-*•]|\d+\.)\s+/, "");
        html.push(`<li>${formatInlineMarkdown(escapeHtml(item))}</li>`);
        continue;
      }

      closeList();
      html.push(`<p>${formatInlineMarkdown(escapeHtml(trimmed))}</p>`);
    }
    closeList();

    // Restore any inline codeblock tokens that weren't alone on a line
    let finalHtml = html.join("");
    codeBlocks.forEach((block, i) => {
      finalHtml = finalHtml.replace(`@@CODEBLOCK_${i}@@`, block);
    });

    // Attach raw code payloads via data attribute helper later using DOM walk
    return { html: finalHtml, codeBlocks };
  }

  function showToast(message, tone = "info") {
    const node = document.createElement("div");
    node.className = `toast ${tone === "warn" ? "warn" : tone === "err" ? "err" : ""}`;
    node.textContent = message;
    el.toastStack.appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transition = "opacity 0.25s ease";
      setTimeout(() => node.remove(), 260);
    }, 3600);
  }

  function formatLangLabel(mode) {
    if (mode === "pure_tamil") return "PURE TAMIL";
    if (mode === "tanglish") return "TANGLISH";
    return "ENGLISH";
  }

  function formatShortDate(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    return d.toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
  }

  function recordLatency(ms) {
    const rounded = Math.max(1, Math.round(ms));
    state.latencyHistory.push(rounded);
    if (state.latencyHistory.length > 14) state.latencyHistory.shift();
    el.teleLatency.textContent = `${rounded} ms`;
    el.teleLatency.className = `tele-v mono ${rounded > 3500 ? "warn" : "ok"}`;
    renderLatencyBars();
  }

  function renderLatencyBars() {
    el.latencyBars.innerHTML = "";
    const list = state.latencyHistory;
    if (!list.length) return;
    const maxVal = Math.max(...list, 400);
    for (const ms of list) {
      const bar = document.createElement("div");
      bar.className = `lat-bar ${ms > 3500 ? "slow" : ""}`;
      const pct = Math.max(14, Math.min(100, Math.round((ms / maxVal) * 100)));
      bar.style.height = `${pct}%`;
      bar.title = `${ms} ms`;
      el.latencyBars.appendChild(bar);
    }
  }

  // -------------------------------------------------------------------
  // Arc-Reactor State Controller
  // -------------------------------------------------------------------

  function setCoreState(coreState, caption) {
    el.reactorCore.dataset.state = coreState;
    el.reactorStateLabel.className = `state-chip mono ${coreState === "idle" ? "" : coreState}`;
    el.reactorWaveBars.className = `wave-bars ${
      coreState === "responding" ? "active" : coreState === "thinking" ? "thinking" : coreState === "error" ? "error" : ""
    }`;

    const labels = {
      idle: "IDLE",
      thinking: "THINKING",
      responding: "RESPONDING",
      error: "ERROR",
    };
    const defaultCaptions = {
      idle: "Awaiting directive — persistent memory & strict language parity active.",
      thinking: "Loading rules, active facts, and evaluating context…",
      responding: "Directive output streamed and verified.",
      error: "Backend or LLM fault detected — inspect System Telemetry.",
    };

    el.reactorStateLabel.textContent = labels[coreState] || "IDLE";
    el.reactorCaption.textContent = caption || defaultCaptions[coreState] || "";

    if (coreState === "thinking") {
      state.timerStart = performance.now();
      clearInterval(state.timerId);
      state.timerId = setInterval(() => {
        const elapsed = ((performance.now() - state.timerStart) / 1000).toFixed(1);
        el.reactorTimer.textContent = `${elapsed}s`;
      }, 100);
    } else {
      clearInterval(state.timerId);
      state.timerId = null;
      if (coreState === "idle") {
        el.reactorTimer.textContent = "STANDBY";
      } else if (coreState === "error") {
        el.reactorTimer.textContent = "ALERT";
      }
    }
  }

  // -------------------------------------------------------------------
  // Network Helper
  // -------------------------------------------------------------------

  async function apiFetch(path, options = {}, timeoutMs = 65000) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    const t0 = performance.now();
    try {
      const resp = await fetch(`${state.apiBase}${path}`, {
        ...options,
        headers: {
          "Content-Type": "application/json",
          ...(options.headers || {}),
        },
        signal: controller.signal,
      });
      const elapsed = performance.now() - t0;
      let data = null;
      try {
        data = await resp.json();
      } catch {
        data = null;
      }
      if (!resp.ok) {
        const msg =
          (data && (data.message || data.detail)) ||
          `Request failed (HTTP ${resp.status})`;
        const hint = data && data.hint ? String(data.hint) : "";
        const err = new Error(hint ? `${msg} — ${hint}` : msg);
        err.status = resp.status;
        err.payload = data;
        throw err;
      }
      return { data, elapsed };
    } catch (err) {
      if (err.name === "AbortError") {
        throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s. Check backend & LLM responsiveness.`);
      }
      if (err instanceof TypeError) {
        throw new Error(`Cannot reach backend at ${state.apiBase}. Ensure FastAPI server is running.`);
      }
      throw err;
    } finally {
      clearTimeout(timeout);
    }
  }

  // -------------------------------------------------------------------
  // Telemetry & Health
  // -------------------------------------------------------------------

  async function loadHealth() {
    try {
      const { data, elapsed } = await apiFetch("/health", { method: "GET" }, 8000);
      recordLatency(elapsed);

      const isReady = data.status === "ready";
      const llm = data.llm || {};
      const storage = data.storage || {};

      el.headerHealthDot.className = `status-dot ${isReady ? "dot-ready" : "dot-degraded"}`;
      el.headerHealthLabel.textContent = isReady ? "ONLINE" : "DEGRADED";
      el.headerModelValue.textContent = llm.model || "—";

      el.telemetryStatusBadge.textContent = isReady ? "READY" : "DEGRADED";
      el.telemetryStatusBadge.className = `mono telemetry-badge ${isReady ? "ready" : "degraded"}`;

      el.teleProvider.textContent = (llm.provider || "—").toUpperCase();
      el.teleModel.textContent = llm.model || "—";
      el.teleApiKey.textContent = llm.api_key_required === false
        ? "NOT REQUIRED"
        : llm.api_key_configured
          ? "CONFIGURED"
          : "MISSING";
      el.teleApiKey.className = `tele-v mono ${
        llm.api_key_required === false || llm.api_key_configured ? "ok" : "warn"
      }`;

      const files = storage.files || {};
      el.storageRow.querySelectorAll(".store-pill").forEach((pill) => {
        const key = pill.dataset.file;
        const info = files[key];
        pill.className = `store-pill mono ${info && info.exists ? "ok" : "missing"}`;
      });

      const alerts = [...(llm.issues || []), ...(storage.warnings || [])];
      if (alerts.length) {
        el.telemetryAlerts.textContent = alerts.join(" • ");
        el.telemetryAlerts.classList.remove("hidden");
      } else {
        el.telemetryAlerts.classList.add("hidden");
      }

      if (el.reactorCore.dataset.state === "error" && isReady) {
        setCoreState("idle");
      }
    } catch (err) {
      el.headerHealthDot.className = "status-dot dot-offline";
      el.headerHealthLabel.textContent = "OFFLINE";
      el.telemetryStatusBadge.textContent = "OFFLINE";
      el.telemetryStatusBadge.className = "mono telemetry-badge offline";
      el.teleProvider.textContent = "—";
      el.teleModel.textContent = "—";
      el.teleApiKey.textContent = "—";
      el.teleApiKey.className = "tele-v mono";
      el.storageRow.querySelectorAll(".store-pill").forEach((pill) => {
        pill.className = "store-pill mono";
      });
      el.telemetryAlerts.textContent = err.message;
      el.telemetryAlerts.classList.remove("hidden");
    }
  }

  // -------------------------------------------------------------------
  // Memory Feed (GET /memory + POST /remember)
  // -------------------------------------------------------------------

  async function loadMemory() {
    try {
      const { data } = await apiFetch("/memory", { method: "GET" }, 8000);
      state.activeFacts = Array.isArray(data.active_facts) ? data.active_facts : [];
      state.recentDecisions = Array.isArray(data.recent_decisions) ? data.recent_decisions : [];

      const stats = data.stats || {};
      el.statActiveFacts.textContent = String(stats.active_facts ?? state.activeFacts.length);
      el.statSupersededFacts.textContent = String(stats.superseded_facts ?? 0);
      el.statDecisions.textContent = String(stats.total_decisions ?? state.recentDecisions.length);

      renderCategoryChips();
      renderFactsList();
      renderDecisionsList();
    } catch (err) {
      el.statActiveFacts.textContent = "—";
      el.statSupersededFacts.textContent = "—";
      el.statDecisions.textContent = "—";
      el.factsList.innerHTML = `<div class="empty-state-sm">${escapeHtml(err.message)}</div>`;
      el.decisionsList.innerHTML = `<div class="empty-state-sm">${escapeHtml(err.message)}</div>`;
    }
  }

  function renderCategoryChips() {
    const categories = Array.from(new Set(state.activeFacts.map((f) => f.category))).sort();
    const allCats = ["all", ...categories];
    if (!allCats.includes(state.selectedCategory)) state.selectedCategory = "all";

    el.categoryChips.innerHTML = "";
    for (const cat of allCats) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `cat-chip ${state.selectedCategory === cat ? "active" : ""}`;
      btn.textContent = cat;
      btn.addEventListener("click", () => {
        state.selectedCategory = cat;
        renderCategoryChips();
        renderFactsList();
      });
      el.categoryChips.appendChild(btn);
    }
  }

  function renderFactsList() {
    const filtered = state.selectedCategory === "all"
      ? state.activeFacts
      : state.activeFacts.filter((f) => f.category === state.selectedCategory);

    if (!filtered.length) {
      el.factsList.innerHTML = `<div class="empty-state-sm">No active facts in this view.</div>`;
      return;
    }

    el.factsList.innerHTML = "";
    const sorted = [...filtered].reverse();
    for (const f of sorted) {
      const card = document.createElement("article");
      card.className = "fact-card";

      const top = document.createElement("div");
      top.className = "fact-card-top";

      const badge = document.createElement("span");
      badge.className = "cat-badge";
      badge.dataset.cat = f.category;
      badge.textContent = f.category;

      const ver = document.createElement("span");
      ver.className = "fact-ver";
      ver.textContent = `v${f.version || 1}`;

      top.append(badge, ver);

      const body = document.createElement("p");
      body.className = "fact-body";
      body.textContent = f.fact;

      const meta = document.createElement("div");
      meta.className = "fact-meta";
      const idSpan = document.createElement("span");
      idSpan.textContent = f.id;
      const dateSpan = document.createElement("span");
      dateSpan.textContent = formatShortDate(f.date);
      meta.append(idSpan, dateSpan);

      card.append(top, body, meta);
      el.factsList.appendChild(card);
    }
  }

  function renderDecisionsList() {
    if (!state.recentDecisions.length) {
      el.decisionsList.innerHTML = `<div class="empty-state-sm">No recorded decisions yet.</div>`;
      return;
    }
    el.decisionsList.innerHTML = "";
    for (const d of state.recentDecisions) {
      const card = document.createElement("article");
      card.className = "decision-log-card";

      const top = document.createElement("div");
      top.className = "fact-card-top";

      const idBadge = document.createElement("span");
      idBadge.className = "cat-badge";
      idBadge.textContent = d.id || "DEC";

      const status = document.createElement("span");
      status.className = "fact-ver";
      status.textContent = d.status || "Active";
      top.append(idBadge, status);

      const title = document.createElement("h4");
      title.className = "decision-log-title";
      title.textContent = d.title || "Decision";

      const body = document.createElement("p");
      body.className = "decision-log-body";
      body.textContent = d.decision || "";

      card.append(top, title, body);
      el.decisionsList.appendChild(card);
    }
  }

  async function handleRememberSubmit(evt) {
    evt.preventDefault();
    const category = el.factCategorySelect.value;
    const fact = el.factTextInput.value.trim();
    const dedupeKey = el.factDedupeInput.value.trim();

    if (fact.length < 3) {
      el.rememberFeedback.textContent = "Min 3 characters";
      el.rememberFeedback.className = "remember-feedback err";
      return;
    }

    el.rememberSubmitBtn.disabled = true;
    el.rememberFeedback.textContent = "Saving…";
    el.rememberFeedback.className = "remember-feedback";

    try {
      const payload = { category, fact, confirmed: true };
      if (dedupeKey) payload.dedupe_key = dedupeKey;
      const { data } = await apiFetch("/remember", {
        method: "POST",
        body: JSON.stringify(payload),
      }, 10000);

      if (data.action === "duplicate") {
        el.rememberFeedback.textContent = "Duplicate skipped";
        el.rememberFeedback.className = "remember-feedback warn";
        showToast(data.message || "Fact already exists.", "warn");
      } else if (data.action === "superseded") {
        el.rememberFeedback.textContent = `Updated (${data.fact.id})`;
        el.rememberFeedback.className = "remember-feedback";
        showToast(`Versioned fact saved (${data.superseded_id} → ${data.fact.id}).`);
        el.factTextInput.value = "";
        el.factDedupeInput.value = "";
      } else {
        el.rememberFeedback.textContent = `Saved (${data.fact.id})`;
        el.rememberFeedback.className = "remember-feedback";
        showToast(`Stored ${data.fact.id} in facts.json.`);
        el.factTextInput.value = "";
        el.factDedupeInput.value = "";
      }
      await loadMemory();
    } catch (err) {
      el.rememberFeedback.textContent = "Failed";
      el.rememberFeedback.className = "remember-feedback err";
      showToast(err.message, "err");
    } finally {
      el.rememberSubmitBtn.disabled = false;
    }
  }

  // -------------------------------------------------------------------
  // Chat Stream Rendering
  // -------------------------------------------------------------------

  function hideWelcome() {
    if (el.welcomeState) el.welcomeState.classList.add("hidden");
  }

  function scrollChatBottom() {
    el.chatStream.scrollTop = el.chatStream.scrollHeight;
  }

  function appendMessage({ role, text, meta = {}, safety = null, verdict = null, isError = false }) {
    hideWelcome();
    const wrap = document.createElement("article");
    const extraClass = isError
      ? "msg-error"
      : role === "user"
        ? "msg-user"
        : `msg-assistant ${verdict === "Avoid" ? "verdict-avoid" : verdict === "Recommended" ? "verdict-recommended" : ""}`;
    wrap.className = `msg ${extraClass}`;

    const head = document.createElement("div");
    head.className = "msg-header";

    const roleSpan = document.createElement("span");
    roleSpan.className = "msg-role";
    roleSpan.textContent = isError ? "SYSTEM FAULT" : role === "user" ? "YOU" : "JARVIS";
    head.appendChild(roleSpan);

    if (meta.language_mode) {
      const langBadge = document.createElement("span");
      langBadge.className = "msg-badge";
      langBadge.textContent = formatLangLabel(meta.language_mode);
      head.appendChild(langBadge);
    }

    if (meta.modeLabel) {
      const modeBadge = document.createElement("span");
      modeBadge.className = `msg-badge ${meta.modeLabel === "DECIDE" ? "amber" : ""}`;
      modeBadge.textContent = meta.modeLabel;
      head.appendChild(modeBadge);
    }

    if (verdict) {
      const vBadge = document.createElement("span");
      vBadge.className = `msg-badge ${verdict === "Avoid" ? "amber" : "green"}`;
      vBadge.textContent = verdict.toUpperCase();
      head.appendChild(vBadge);
    }

    if (meta.latencyMs) {
      const lat = document.createElement("span");
      lat.textContent = `${Math.round(meta.latencyMs)} ms`;
      head.appendChild(lat);
    }

    wrap.appendChild(head);

    const content = document.createElement("div");
    content.className = "msg-content";
    if (role === "user" || isError) {
      content.textContent = text;
    } else {
      const rendered = renderSafeMarkdown(text);
      content.innerHTML = rendered.html;
      // Bind copy buttons safely
      content.querySelectorAll(".copy-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const pre = btn.closest(".code-block-wrap")?.querySelector("pre code");
          if (!pre) return;
          navigator.clipboard?.writeText(pre.textContent || "").then(() => {
            btn.textContent = "COPIED";
            setTimeout(() => (btn.textContent = "COPY"), 1400);
          });
        });
      });
    }
    wrap.appendChild(content);

    if (safety && safety.requires_confirmation) {
      const banner = document.createElement("div");
      banner.className = "safety-banner";
      const title = document.createElement("strong");
      title.textContent = `HUMAN CONFIRMATION REQUIRED · ${(safety.risk_flags || []).join(", ")}`;
      const msg = document.createElement("span");
      msg.textContent = safety.message || "Potentially destructive action detected. Never auto-executed.";
      banner.append(title, msg);
      wrap.appendChild(banner);
    }

    el.chatStream.appendChild(wrap);
    scrollChatBottom();
  }

  // -------------------------------------------------------------------
  // Decision Critic Right Panel Renderer
  // -------------------------------------------------------------------

  function renderDecisionCritic(data, originalDecision, logState = "idle") {
    state.lastDecision = data;
    state.lastDecisionRequest = originalDecision;

    const isAvoid = String(data.verdict || "").toLowerCase() === "avoid";
    const cls = isAvoid ? "avoid" : "recommended";

    el.criticVerdictBadge.textContent = isAvoid ? "AVOID" : "RECOMMENDED";
    el.criticVerdictBadge.className = `verdict-pill mono ${cls}`;

    const container = el.criticContainer;
    container.innerHTML = "";

    const card = document.createElement("div");
    card.className = "critic-card";

    // Verdict banner
    const banner = document.createElement("div");
    banner.className = `verdict-banner ${cls}`;
    const vTitle = document.createElement("div");
    vTitle.className = "verdict-heading";
    vTitle.textContent = isAvoid ? "VERDICT: AVOID" : "VERDICT: RECOMMENDED";
    const vRat = document.createElement("p");
    vRat.textContent = data.verdict_rationale || "";
    banner.append(vTitle, vRat);
    card.appendChild(banner);

    const buildListBlock = (title, items, extraClass) => {
      if (!Array.isArray(items) || !items.length) return null;
      const block = document.createElement("div");
      block.className = `critic-block ${extraClass}`;
      const h = document.createElement("h4");
      h.textContent = title;
      const ul = document.createElement("ul");
      for (const item of items) {
        const li = document.createElement("li");
        li.textContent = item;
        ul.appendChild(li);
      }
      block.append(h, ul);
      return block;
    };

    const prosBlock = buildListBlock("PROS", data.pros, "pros");
    const consBlock = buildListBlock("CONS", data.cons, "cons");
    const risksBlock = buildListBlock("BLIND SPOTS & RISKS", data.blind_spots_and_risks, "risks");
    if (prosBlock) card.appendChild(prosBlock);
    if (consBlock) card.appendChild(consBlock);
    if (risksBlock) card.appendChild(risksBlock);

    if (data.long_term_alignment) {
      const alignBlock = document.createElement("div");
      alignBlock.className = "critic-block";
      const h = document.createElement("h4");
      h.textContent = "LONG-TERM ALIGNMENT";
      const p = document.createElement("p");
      p.textContent = data.long_term_alignment;
      alignBlock.append(h, p);
      card.appendChild(alignBlock);
    }

    // Human-in-the-loop Decision Log button
    const actions = document.createElement("div");
    actions.className = "critic-log-actions";

    if (logState === "logged") {
      const doneBtn = document.createElement("button");
      doneBtn.type = "button";
      doneBtn.className = "btn btn-primary sm";
      doneBtn.disabled = true;
      doneBtn.textContent = "Logged to decisions.md";
      actions.appendChild(doneBtn);
    } else if (logState === "saving") {
      const busyBtn = document.createElement("button");
      busyBtn.type = "button";
      busyBtn.className = "btn btn-amber sm";
      busyBtn.disabled = true;
      busyBtn.textContent = "Logging…";
      actions.appendChild(busyBtn);
    } else if (logState === "confirm") {
      const strip = document.createElement("div");
      strip.className = "confirm-strip";
      const txt = document.createElement("span");
      txt.textContent = "Append this to memory/decisions.md?";
      const yesBtn = document.createElement("button");
      yesBtn.type = "button";
      yesBtn.className = "btn btn-amber sm";
      yesBtn.textContent = "Confirm";
      yesBtn.addEventListener("click", () => confirmLogDecision());
      const noBtn = document.createElement("button");
      noBtn.type = "button";
      noBtn.className = "btn btn-ghost sm";
      noBtn.textContent = "Cancel";
      noBtn.addEventListener("click", () => renderDecisionCritic(data, originalDecision, "idle"));
      strip.append(txt, yesBtn, noBtn);
      actions.appendChild(strip);
    } else {
      const logBtn = document.createElement("button");
      logBtn.type = "button";
      logBtn.className = "btn btn-amber sm";
      logBtn.textContent = "Log to decisions.md";
      logBtn.addEventListener("click", () => renderDecisionCritic(data, originalDecision, "confirm"));
      actions.appendChild(logBtn);
    }

    card.appendChild(actions);
    container.appendChild(card);
  }

  async function confirmLogDecision() {
    if (!state.lastDecision || !state.lastDecisionRequest) return;
    renderDecisionCritic(state.lastDecision, state.lastDecisionRequest, "saving");
    try {
      const { data } = await apiFetch("/decisions/log", {
        method: "POST",
        body: JSON.stringify({
          decision: state.lastDecisionRequest,
          rationale: state.lastDecision.verdict_rationale || state.lastDecision.long_term_alignment || "Logged after Decision Critic review.",
          expected_outcome: state.lastDecision.long_term_alignment || "Review in 30 days.",
          verdict: state.lastDecision.verdict || "Recommended",
          confirmed: true,
        }),
      }, 10000);
      if (data.status === "logged") {
        const recId = data.record?.id || "DEC";
        showToast(`Logged ${recId} to memory/decisions.md.`);
        renderDecisionCritic(state.lastDecision, state.lastDecisionRequest, "logged");
        await loadMemory();
      } else {
        showToast("Decision log requires confirmation.", "warn");
        renderDecisionCritic(state.lastDecision, state.lastDecisionRequest, "idle");
      }
    } catch (err) {
      showToast(err.message, "err");
      renderDecisionCritic(state.lastDecision, state.lastDecisionRequest, "idle");
    }
  }

  // -------------------------------------------------------------------
  // Send Command (Chat / Code / Decide)
  // -------------------------------------------------------------------

  async function sendDirective(rawText, overrideMode = null) {
    const text = String(rawText ?? el.commandInput.value).trim();
    if (!text || state.isSending) return;

    const activeMode = overrideMode || state.mode;
    if (overrideMode) setMode(overrideMode);

    state.isSending = true;
    el.sendBtn.disabled = true;
    el.commandInput.value = "";
    autoResizeInput();

    appendMessage({
      role: "user",
      text,
      meta: { modeLabel: activeMode.toUpperCase() },
    });

    setCoreState(
      "thinking",
      activeMode === "decide"
        ? "Running Decision Critic against profile, active facts & history…"
        : activeMode === "code"
          ? "Synthesizing execution-first engineering output…"
          : "Loading rules, persistent memory & language parity…"
    );

    try {
      if (activeMode === "decide") {
        const { data, elapsed } = await apiFetch("/decide", {
          method: "POST",
          body: JSON.stringify({
            decision: text,
            log_decision: false,
            confirmed_log: false,
          }),
        });
        recordLatency(elapsed);
        el.headerLangValue.textContent = formatLangLabel(data.language_mode);
        el.headerModelValue.textContent = data.model || el.headerModelValue.textContent;
        el.reactorTimer.textContent = `${Math.round(elapsed)} ms`;

        setCoreState("responding", `Decision Critic complete — Verdict: ${data.verdict}.`);

        appendMessage({
          role: "assistant",
          text: data.formatted_response || data.verdict_rationale || "Evaluation complete.",
          meta: {
            language_mode: data.language_mode,
            modeLabel: "DECIDE",
            latencyMs: elapsed,
          },
          safety: data.safety,
          verdict: data.verdict,
        });

        renderDecisionCritic(data, text, "idle");
        if (window.innerWidth <= 960) openDrawer("right");

        state.history.push({ role: "user", content: text });
        state.history.push({ role: "assistant", content: data.formatted_response || data.verdict_rationale || "" });
      } else {
        const { data, elapsed } = await apiFetch("/chat", {
          method: "POST",
          body: JSON.stringify({
            message: text,
            mode: activeMode === "code" ? "code" : "chat",
            history: state.history.slice(-10),
          }),
        });
        recordLatency(elapsed);
        el.headerLangValue.textContent = formatLangLabel(data.language_mode);
        el.headerModelValue.textContent = data.model || el.headerModelValue.textContent;
        el.reactorTimer.textContent = `${Math.round(elapsed)} ms`;

        setCoreState("responding", `Response delivered (${formatLangLabel(data.language_mode)}).`);

        appendMessage({
          role: "assistant",
          text: data.reply,
          meta: {
            language_mode: data.language_mode,
            modeLabel: activeMode.toUpperCase(),
            latencyMs: elapsed,
          },
          safety: data.safety,
        });

        state.history.push({ role: "user", content: text });
        state.history.push({ role: "assistant", content: data.reply });
      }

      // Gently return core to breathing idle after active wave pulse
      setTimeout(() => {
        if (!state.isSending && el.reactorCore.dataset.state === "responding") {
          setCoreState("idle");
        }
      }, 2400);
    } catch (err) {
      setCoreState("error", err.message);
      appendMessage({ role: "assistant", text: err.message, isError: true });
      showToast(err.message, "err");
      await loadHealth();
    } finally {
      state.isSending = false;
      el.sendBtn.disabled = false;
      el.commandInput.focus();
    }
  }

  // -------------------------------------------------------------------
  // UI Controls & Event Wiring
  // -------------------------------------------------------------------

  function setMode(mode) {
    state.mode = mode;
    el.modeButtons.forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    const placeholders = {
      chat: "Issue a directive in English, Tanglish, or தமிழ்…",
      code: "Describe the code, SQL query, or script to build…",
      decide: "Describe the decision to audit (Verdict, Pros/Cons, Risks, Alignment)…",
    };
    el.commandInput.placeholder = placeholders[mode] || placeholders.chat;
  }

  function autoResizeInput() {
    el.commandInput.style.height = "auto";
    el.commandInput.style.height = `${Math.min(el.commandInput.scrollHeight, 140)}px`;
  }

  function openDrawer(side) {
    closeDrawers();
    if (side === "left") el.leftPanel.classList.add("open");
    if (side === "right") el.rightPanel.classList.add("open");
    el.drawerBackdrop.classList.remove("hidden");
  }

  function closeDrawers() {
    el.leftPanel.classList.remove("open");
    el.rightPanel.classList.remove("open");
    el.drawerBackdrop.classList.add("hidden");
  }

  function initEvents() {
    el.modeButtons.forEach((btn) => {
      btn.addEventListener("click", () => setMode(btn.dataset.mode));
    });

    el.miniTabs.forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.dataset.memTab;
        el.miniTabs.forEach((t) => {
          const isActive = t.dataset.memTab === target;
          t.classList.toggle("active", isActive);
          t.setAttribute("aria-selected", String(isActive));
        });
        el.factsTabView.classList.toggle("hidden", target !== "facts");
        el.decisionsTabView.classList.toggle("hidden", target !== "decisions");
      });
    });

    el.commandForm.addEventListener("submit", (e) => {
      e.preventDefault();
      sendDirective();
    });

    el.commandInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendDirective();
      }
    });

    el.commandInput.addEventListener("input", autoResizeInput);

    el.clearChatBtn.addEventListener("click", () => {
      state.history = [];
      el.chatStream.querySelectorAll(".msg").forEach((m) => m.remove());
      el.welcomeState?.classList.remove("hidden");
      setCoreState("idle", "View cleared — persistent memory files remain untouched.");
    });

    document.querySelectorAll(".starter-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        sendDirective(chip.dataset.prompt, chip.dataset.mode);
      });
    });

    el.rememberForm.addEventListener("submit", handleRememberSubmit);

    el.refreshAllBtn.addEventListener("click", async () => {
      await Promise.all([loadHealth(), loadMemory()]);
      showToast("Telemetry & persistent memory synced.");
    });

    // API URL configuration popover
    el.apiBaseInput.value = state.apiBase;
    el.apiSettingsBtn.addEventListener("click", () => {
      el.apiBaseInput.value = state.apiBase;
      el.apiConfigPopover.classList.toggle("hidden");
    });
    el.closePopoverBtn.addEventListener("click", () => el.apiConfigPopover.classList.add("hidden"));
    el.saveApiBaseBtn.addEventListener("click", async () => {
      const next = el.apiBaseInput.value.trim().replace(/\/+$/, "");
      if (!/^https?:\/\//i.test(next)) {
        showToast("Enter a valid http:// or https:// URL.", "warn");
        return;
      }
      state.apiBase = next;
      localStorage.setItem(STORAGE_KEY_API, next);
      el.apiConfigPopover.classList.add("hidden");
      showToast(`Endpoint updated to ${next}`);
      await Promise.all([loadHealth(), loadMemory()]);
    });

    // Mobile drawers
    el.toggleLeftBtn.addEventListener("click", () => openDrawer("left"));
    el.toggleRightBtn.addEventListener("click", () => openDrawer("right"));
    el.drawerBackdrop.addEventListener("click", closeDrawers);
  }

  // -------------------------------------------------------------------
  // Boot
  // -------------------------------------------------------------------
  async function boot() {
    initEvents();
    setCoreState("idle");
    await Promise.all([loadHealth(), loadMemory()]);
    setInterval(loadHealth, 30000);
  }

  boot();
})();
const input = document.querySelector("textarea, .prompt-input, input[type='text']");
if (input) input.placeholder = "Welcome home, sir.";

const empty = document.querySelector(".ready-screen, .empty-state, .preset-grid, .starter-cards");
if (empty) empty.innerHTML = "Welcome home, sir.";
/* === Iron Man Welcome HUD Toggle (Uses Existing SVG Reactor) === */
(() => {
  const welcomeEl = document.getElementById("welcomeState");
  const streamEl = document.getElementById("chatStream");
  const sourceSvg = document.querySelector("#reactorCore .reactor-svg");
  if (!welcomeEl || !streamEl) return;

 /* === Iron Man PNG + Center Arc Reactor Slot (Auto-hides on chat) === */
(() => {
  const welcomeEl = document.getElementById("welcomeState");
  const streamEl = document.getElementById("chatStream");
  const sourceSvg = document.querySelector("#reactorCore .reactor-svg");
  if (!welcomeEl || !streamEl) return;

  function buildWelcomeHud() {
    if (welcomeEl.dataset.imHudReady === "1") return;
    welcomeEl.dataset.imHudReady = "1";

    const clonedSvg = sourceSvg ? sourceSvg.cloneNode(true) : null;
    welcomeEl.innerHTML = `
      <div class="im-hud-stage">
        <div class="im-hud-layer" aria-hidden="true"></div>
        <div class="im-hud-reactor" aria-hidden="true"></div>
      </div>
      <div class="im-hud-greeting">Welcome home, sir.</div>
      <div class="im-hud-sub">Systems online. Awaiting your command.</div>
    `;

    const mount = welcomeEl.querySelector(".im-hud-reactor");
    if (mount && clonedSvg) {
      clonedSvg.removeAttribute("id");
      mount.appendChild(clonedSvg);
    }
  }

  function syncWelcomeVisibility() {
    const hasMessages = Array.from(streamEl.children).some(
      (child) => child.id !== "welcomeState" && !child.classList.contains("hidden")
    );

    if (hasMessages) {
      welcomeEl.classList.add("hidden");
    } else {
      buildWelcomeHud();
      welcomeEl.classList.remove("hidden");
    }
  }

  syncWelcomeVisibility();
  new MutationObserver(syncWelcomeVisibility).observe(streamEl, {
    childList: true,
    subtree: false,
  });

  const form = document.getElementById("commandForm");
  if (form) {
    form.addEventListener("submit", () => {
      welcomeEl.classList.add("hidden");
    });
  }
})();
