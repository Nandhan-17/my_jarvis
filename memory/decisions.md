# Decision Log

> **Purpose:** Durable record of meaningful technical, career, learning, and system-architecture decisions.
> **Rule:** Never delete or silently rewrite historical entries. To reverse a decision, append a new entry referencing the superseded ID in `Context` and mark the prior entry's `Status` as `Superseded by DEC-YYYYMMDD-XX`.
> **Decision Critic Integration:** Always scan recent and active entries here before issuing a new Verdict to enforce consistency and surface recurring blind spots.

---

## Status Values

- `Planned` — Approved, not yet executed
- `Active` — Executed and currently in effect; outcome pending or under review
- `Validated` — Actual outcome recorded and reviewed against expected outcome
- `Superseded` — Replaced by a newer decision ID
- `Reverted` — Rolled back due to negative outcome or invalid assumption

---

## Entry Template (Copy for New Decisions)

```markdown
### [DEC-YYYYMMDD-01] Concise Decision Title

- **Date:** YYYY-MM-DD
- **Domain:** Architecture | Career | Learning | Analytics/BI | System | Personal
- **Status:** Planned | Active | Validated | Superseded | Reverted
- **Review Date:** YYYY-MM-DD
- **Decision Critic Verdict:** Recommended | Avoid (Override: Yes/No)

- **Decision:** Clear, single-sentence statement of the exact choice made and scope boundaries.
- **Context:** Triggering problem, constraints, active facts (`fact-...`), and alternatives considered.
- **Rationale:** Why this choice wins over alternatives—trade-offs accepted, first-principles reasoning, and alignment with `profile.md`.
- **Expected Outcome:** Measurable success criteria, target timeline, and explicit kill/rollback trigger.
- **Actual Outcome:** `[PENDING — fill on Review Date]` Record observable results, delta vs. expected outcome, and lessons learned.
```

---

## Recorded Decisions

### [DEC-20261224-01] File-First Persistent Memory Architecture for JARVIS Phase 1

- **Date:** 2026-12-24
- **Domain:** Architecture
- **Status:** Active
- **Review Date:** 2027-01-24
- **Decision Critic Verdict:** Recommended (Override: No)

- **Decision:** Build JARVIS Phase 1 on structured local files (`memory/profile.md`, `memory/facts.json`, `memory/decisions.md`, `rules/language_and_execution.md`) with minimal Python dependencies—no vector database and no voice/STT/TTS loops.
- **Context:** Need a reliable personal assistant foundation that does not lose context across transient chat sessions while remaining auditable, portable, fast to iterate on, and free of premature infrastructure overhead. Referenced facts: `fact-20261224-0003`, `fact-20261224-0006`. Alternatives considered: (a) ChromaDB/Qdrant vector store from day one, (b) SQLite-only opaque storage, (c) voice-first desktop daemon.
- **Rationale:** Human-readable Markdown and versioned JSON provide deterministic prompt injection, git-diffable history, zero operational maintenance, and direct control over language/execution rules. At personal-assistant Phase 1 scale (tens to hundreds of facts), full-context injection of curated files outperforms fuzzy vector retrieval in accuracy and debuggability.
- **Expected Outcome:** Within 30 days, every assistant session loads profile, active facts, decision history, and rules cleanly with zero reliance on chat scrollback, zero secret leakage, and clean fact superseding instead of overwrites. Revisit vector/SQLite indexing only if `facts.json` exceeds ~500 active entries or retrieval latency/token cost degrades noticeably.
- **Actual Outcome:** `[PENDING — review on 2027-01-24]` Verify number of active facts, superseding events logged, language-parity compliance, and token overhead per request.
