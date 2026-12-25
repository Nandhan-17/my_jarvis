# J.A.R.V.I.S. — Personal AI Command Interface (Phase 1)

File-first, persistent-memory AI assistant built with **FastAPI**, strict **Pure Tamil / Clean Tanglish / Fluent English** language parity, execution-first behavior, **Decision Critic** mode, and a dark glassmorphism web UI—without heavy vector databases or premature voice/STT/TTS loops.

---

## 1. Folder Structure

```text
my_jarvis/
├── config.example.env          # Environment variable template (never hardcode secrets)
├── requirements.txt            # Minimal Python dependencies
├── memory_manager.py           # Atomic file-first memory, versioning, dedupe & retrieval
├── llm_client.py               # Provider-agnostic async LLM wrapper (Gemini/OpenAI/Anthropic/Ollama)
├── server.py                   # FastAPI API server with CORS & human-in-the-loop safety
├── memory/
│   ├── profile.md              # Identity, IT/Data Analytics & BI focus, hard boundaries
│   ├── facts.json              # Timestamped, versioned permanent facts (no silent overwrites)
│   └── decisions.md            # Append-only decision log & outcomes
├── rules/
│   └── language_and_execution.md  # Language parity, execution-first, Decision Critic rules
├── frontend/
│   ├── index.html              # Responsive 3-panel command UI
│   ├── style.css               # Obsidian glassmorphism + Arc-Reactor state animations
│   └── app.js                  # Wired directly to FastAPI endpoints
└── tests/
    └── smoke_test.py           # Offline (mock LLM) + --live end-to-end verification
```

---

## 2. Quick Setup (Windows PowerShell)

All commands run from the `my_jarvis/` directory (or adjust paths accordingly).

### Step 1: Create `.env` from template

```powershell
cd my_jarvis
Copy-Item config.example.env .env
```

Open `.env` and set:

```dotenv
LLM_PROVIDER=gemini
LLM_API_KEY=your_real_provider_api_key
MODEL_NAME=gemini-2.5-flash
```

Supported `LLM_PROVIDER` values:
- `gemini` — Google Generative Language API (`x-goog-api-key` header)
- `openai` — OpenAI Chat Completions API
- `anthropic` — Anthropic Messages API
- `ollama` — Local Ollama server (`LLM_API_KEY` not required; defaults to `http://127.0.0.1:11434`)
- `openai_compatible` — Any OpenAI-style API (requires `LLM_BASE_URL`)

> **Security:** `.env` is listed in `.gitignore`. Never commit or paste real API keys into source files or `memory/`.

### Step 2: Install Python dependencies

```powershell
python -m pip install -r requirements.txt
```

### Step 3: Start the FastAPI backend

```powershell
uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

Or run directly:

```powershell
python server.py
```

Verify readiness at `http://127.0.0.1:8000/health` (or interactive docs at `http://127.0.0.1:8000/docs`).

### Step 4: Open the Frontend UI

Open a **second** terminal inside `my_jarvis/` and serve the static frontend over HTTP (recommended so CORS origin matches `http://127.0.0.1:5500`):

```powershell
python -m http.server 5500 --directory frontend
```

Visit **`http://127.0.0.1:5500`** in your browser.

> If your backend runs on a different host/port, click the gear icon in the top-right header and update the **FastAPI Base URL**.

---

## 3. API Reference

| Method & Path | Purpose |
| --- | --- |
| `GET /health` | Backend, storage file integrity, and LLM API key readiness (never exposes secrets). |
| `GET /memory` | Profile summary, hard boundaries, active facts (`?category=`), stats, and recent decisions. |
| `POST /chat` | Loads rules + relevant memory, enforces Pure Tamil / Tanglish / English parity, supports `mode: "chat" \| "code"`. |
| `POST /remember` | Persists a confirmed fact into `memory/facts.json` (`confirmed: false` returns dry-run preview; deduplicates & versions instead of overwriting). |
| `POST /decide` | Decision Critic evaluation returning `verdict` (`Recommended` / `Avoid`), `pros`, `cons`, `blind_spots_and_risks`, and `long_term_alignment`. |
| `POST /decisions/log` | Appends an already-evaluated decision to `memory/decisions.md` only when `confirmed: true` (zero duplicate LLM calls). |

---

## 4. Verification & Smoke Tests

### A. Offline Smoke Test (No API Key Required)

Runs in an isolated temporary directory with a mock LLM client—never modifies your real `memory/` files:

```powershell
python tests/smoke_test.py
```

Covers: `GET /health`, `GET /memory`, CORS preflight, `POST /remember` + persistence after simulated server restart, `POST /decisions/log` confirmation gate, `POST /chat` in **Pure Tamil**, **Clean Tanglish**, and **Fluent English** (plus `code` mode Tamil safety), `POST /decide` schema validation (including noisy trailing braces), destructive safety detection, and corrupt `facts.json` backup deduplication.

### B. Live End-to-End Test (Against Running Server + Real `.env`)

With `server.py` running and a valid `LLM_API_KEY` set in `.env`:

```powershell
python tests/smoke_test.py --live --base-url http://127.0.0.1:8000
```

> Note: `--live` appends a timestamped test fact to `memory/facts.json` when verifying `POST /remember`. Pass `--skip-remember` to run read/LLM-only checks without touching `facts.json`.

### C. Quick Manual PowerShell / curl Checks

```powershell
# Health & readiness
Invoke-RestMethod http://127.0.0.1:8000/health

# Memory snapshot
Invoke-RestMethod http://127.0.0.1:8000/memory

# Pure Tamil chat check
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/chat `
  -ContentType "application/json; charset=utf-8" `
  -Body ([System.Text.Encoding]::UTF8.GetBytes('{"message":"தரவு மாதிரியாக்கத்தில் முக்கிய விதி எது?"}'))
```

---

## 5. Troubleshooting

| Symptom | Cause & Fix |
| --- | --- |
| `DEGRADED` / `missing_api_key` on `/health` | Copy `config.example.env` to `.env`, add a real `LLM_API_KEY`, and restart `server.py`. |
| `OFFLINE` in UI | Backend isn't running on `http://127.0.0.1:8000`. Start `uvicorn server:app --host 127.0.0.1 --port 8000 --reload`. |
| `HTTP 404` / `model_not_found` | Check `MODEL_NAME` in `.env` (for Gemini, e.g. `gemini-2.5-flash`; leading `models/` is stripped automatically). |
| `HTTP 401/403` / `auth_failed` | Verify `LLM_API_KEY` is active and has access to `MODEL_NAME`. |
| `Malformed facts.json` warning | `MemoryManager` automatically backed up the corrupt file to `memory/facts.json.corrupt.<timestamp>.bak` and blocked overwrites until repaired. |
| Frontend CORS error | Serve `frontend/` over `http://127.0.0.1:5500` instead of opening `index.html` directly via `file://`, or add your origin to `CORS_ORIGINS` in `.env`. |

---

## 6. Manual Personalization Checklist

- [ ] Replace `[REPLACE_WITH_NAME]` in `memory/profile.md`.
- [ ] Copy `config.example.env` → `.env` and insert a valid `LLM_API_KEY`.
- [ ] Run `python tests/smoke_test.py` (offline) and `python tests/smoke_test.py --live` (with real key).
- [ ] Voice/STT/TTS and vector DBs remain intentionally deferred in Phase 1.
