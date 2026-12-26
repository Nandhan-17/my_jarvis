const API_BASE =
  window.JARVIS_API_BASE ||
  localStorage.getItem("jarvis_api_base") ||
  "https://my-jarvis-backend-wn65.onrender.com";

const FEED_SELECTOR = ".chat-feed, .messages, .conversation, .chat-history";
const INPUT_SELECTOR = "textarea, .prompt-input, input[type='text']";
const MODE_SELECTOR = "[data-mode], .mode-btn, .mode-pill";

let currentMode = "chat";
let userScrolledUp = false;
let isSending = false;

function getFeedEl() {
  return document.querySelector(FEED_SELECTOR);
}

function getInputEl() {
  return document.querySelector(INPUT_SELECTOR);
}

function isNearBottom(el, threshold = 80) {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold;
}

function scrollChatToBottom(force = false) {
  const feed = getFeedEl();
  if (!feed) return;
  if (force || !userScrolledUp) {
    requestAnimationFrame(() => {
      feed.scrollTop = feed.scrollHeight;
    });
  }
}

function bindScrollGuard() {
  const feed = getFeedEl();
  if (!feed || feed.dataset.scrollBound === "1") return;
  feed.dataset.scrollBound = "1";
  feed.addEventListener(
    "scroll",
    () => {
      userScrolledUp = !isNearBottom(feed);
    },
    { passive: true }
  );
}

function appendMessage(role, text, meta = "") {
  const feed = getFeedEl();
  if (!feed) return;

  const row = document.createElement("div");
  row.className = `message chat-row msg-card ${role === "user" ? "user-msg" : "jarvis-msg"}`;

  if (meta) {
    const metaEl = document.createElement("div");
    metaEl.className = "message-meta";
    metaEl.textContent = meta;
    row.appendChild(metaEl);
  }

  const bodyEl = document.createElement("div");
  bodyEl.className = "message-body";
  bodyEl.textContent = text;
  row.appendChild(bodyEl);

  feed.appendChild(row);
  scrollChatToBottom(role === "user");
}

function syncJarvisExactCopy() {
  // 1. IDLE / ONLINE / STANDBY -> JARVIS (style & Arc Reactor untouched)
  document
    .querySelectorAll(".idle-badge, [data-status-badge], .status-pill")
    .forEach((el) => {
      if (el.dataset.jarvisDone === "1") return;
      const txt = (el.textContent || "").trim().toUpperCase();
      if (txt === "IDLE" || txt === "ONLINE" || txt === "STANDBY") {
        el.dataset.jarvisDone = "1";
        el.classList.add("jarvis-pill-label");
        el.textContent = "JARVIS";
      }
    });

  // 2. "Awaiting directive..." -> exact font/style preserved
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const parent = node.parentElement;
    if (!parent || parent.closest("script, style, textarea, input")) continue;
    if (/awaiting directive/i.test(node.nodeValue || "")) {
      textNodes.push(node);
    }
  }
  textNodes.forEach((node) => {
    node.nodeValue = "I am JARVIS, Virtual Artificial Intelligence.";
  });

  // 3. Ready for Execution / presets -> Welcome home dialogue
  const readyBlock = document.querySelector(
    ".ready-screen, .empty-state, .preset-grid"
  );
  if (readyBlock && readyBlock.dataset.welcomeDone !== "1") {
    readyBlock.dataset.welcomeDone = "1";
    readyBlock.className = "jarvis-welcome-box";
    readyBlock.innerHTML =
      "<div><strong>Welcome home, sir.</strong></div><div>Systems online. Awaiting your command.</div>";
  }

  // 4. Placeholder
  const input = getInputEl();
  if (input && input.placeholder !== "Ready for your command") {
    input.placeholder = "Ready for your command";
  }
}

async function checkHealth() {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 12000);
    const res = await fetch(`${API_BASE}/health`, { signal: controller.signal });
    clearTimeout(timer);
    return res.ok;
  } catch {
    return false;
  }
}

async function sendMessage() {
  const input = getInputEl();
  if (!input || isSending) return;

  const message = input.value.trim();
  if (!message) return;

  isSending = true;
  input.value = "";
  appendMessage("user", message, "YOU · " + currentMode.toUpperCase());

  const start = performance.now();
  try {
    const res = await fetch(`${API_BASE}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, mode: currentMode }),
    });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    const elapsed = Math.round(performance.now() - start);
    const reply =
      data.reply || data.response || data.message || JSON.stringify(data);
    const lang = (data.language || "JARVIS").toUpperCase();
    appendMessage("jarvis", reply, `JARVIS · ${lang} · ${elapsed} ms`);
  } catch (err) {
    appendMessage(
      "jarvis",
      `SYSTEM FAULT: Cannot reach backend at ${API_BASE}. (${err.message})`,
      "STATUS"
    );
  } finally {
    isSending = false;
  }
}

async function saveFact(fact) {
  const trimmed = (fact || "").trim();
  if (!trimmed) return null;
  const res = await fetch(`${API_BASE}/remember`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fact: trimmed }),
  });
  return res.ok ? res.json() : null;
}

function bindControls() {
  document.querySelectorAll(MODE_SELECTOR).forEach((btn) => {
    btn.addEventListener("click", () => {
      currentMode = (btn.dataset.mode || btn.textContent || "chat")
        .trim()
        .toLowerCase();
    });
  });

  const sendBtn = document.querySelector(
    ".send-btn, [data-send], button[type='submit']"
  );
  if (sendBtn && sendBtn.dataset.bound !== "1") {
    sendBtn.dataset.bound = "1";
    sendBtn.addEventListener("click", sendMessage);
  }

  const input = getInputEl();
  if (input && input.dataset.bound !== "1") {
    input.dataset.bound = "1";
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
      }
    });
  }
}

let syncScheduled = false;
const observer = new MutationObserver(() => {
  if (syncScheduled) return;
  syncScheduled = true;
  requestAnimationFrame(() => {
    syncScheduled = false;
    syncJarvisExactCopy();
    bindScrollGuard();
    bindControls();
  });
});

document.addEventListener("DOMContentLoaded", async () => {
  syncJarvisExactCopy();
  bindScrollGuard();
  bindControls();
  await checkHealth();
});

observer.observe(document.body, { childList: true, subtree: true });
window.jarvisSaveFact = saveFact;
