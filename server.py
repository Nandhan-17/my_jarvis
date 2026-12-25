"""FastAPI backend server for JARVIS personal AI assistant.

Endpoints:
  - GET  /health    Backend, persistent memory, and LLM API readiness status
  - GET  /memory    Profile summary, active facts, and recent decisions
  - POST /chat      Rules-enforced, memory-aware chat with strict language parity
  - POST /remember  Persist a confirmed fact into memory/facts.json
  - POST /decide    Run Decision Critic evaluation (optional confirmed logging)

Safety:
  No subprocess, shell execution, or auto-executing external actions exist
  anywhere in this server. Destructive/external requests trigger explicit
  human-in-the-loop confirmation flags and safety instructions.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from llm_client import LLMClient, LLMClientError
from memory_manager import MemoryManager, detect_language_mode

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("jarvis.server")

# ---------------------------------------------------------------------------
# Human-in-the-loop safety detection
# ---------------------------------------------------------------------------

DESTRUCTIVE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("destructive_file_delete", re.compile(r"\b(rm\s+-rf|rmdir\s+/s|remove-item\b.*-recurse|del\s+/f|unlink\s+all|wipe\s+(disk|drive|folder|memory))\b", re.I)),
    ("destructive_database", re.compile(r"\b(drop\s+(table|database|schema)|truncate\s+table|delete\s+from\s+\w+(?!.*where))\b", re.I)),
    ("destructive_git", re.compile(r"\b(git\s+push\s+(--force|-f)|git\s+reset\s+--hard|git\s+clean\s+-fd)\b", re.I)),
    ("system_power_or_format", re.compile(r"\b(format\s+[a-z]:|diskpart|shutdown\s+/[sr]|reg\s+delete|kill\s+-9)\b", re.I)),
    ("external_irreversible_action", re.compile(r"\b(send\s+(the\s+)?email\s+now|transfer\s+money|pay\s+invoice|deploy\s+to\s+prod|auto[- ]?execute|run\s+automatically)\b", re.I)),
    ("memory_wipe", re.compile(r"\b(delete|wipe|clear|reset|overwrite)\s+(all\s+)?(facts|decisions|profile|memory)\b", re.I)),
]


def detect_destructive_intent(text: str) -> dict[str, Any]:
    """Flag requests involving destructive commands or irreversible external actions."""
    flags = [name for name, pattern in DESTRUCTIVE_PATTERNS if pattern.search(text or "")]
    if not flags:
        return {"requires_confirmation": False, "risk_flags": [], "message": None}
    return {
        "requires_confirmation": True,
        "risk_flags": flags,
        "message": (
            "Human-in-the-loop gate triggered: this request involves potentially destructive "
            "or irreversible actions. JARVIS will never auto-execute them—review exact impact "
            "and rollback steps before confirming manually."
        ),
    }


LANGUAGE_DIRECTIVES = {
    "pure_tamil": (
        "ACTIVE LANGUAGE MODE: PURE TAMIL (தூய / இயல்பான தமிழ்).\n"
        "Respond strictly in natural, fluent, respectful Tamil using Tamil script. "
        "Do NOT awkwardly mix English words mid-sentence; keep exact technical identifiers, "
        "code, CLI commands, and product names only inside backticks when strictly necessary."
    ),
    "tanglish": (
        "ACTIVE LANGUAGE MODE: CLEAN TANGLISH.\n"
        "Respond strictly in natural, crisp Tanglish (Tamil written cleanly in Latin script). "
        "Do NOT use Tamil Unicode script and do NOT sound like a stiff word-for-word translation."
    ),
    "english": (
        "ACTIVE LANGUAGE MODE: FLUENT ENGLISH.\n"
        "Respond strictly in crisp, direct, executive-engineering English. Zero filler."
    ),
}

SAFETY_CONTRACT = (
    "HUMAN-IN-THE-LOOP SAFETY CONTRACT:\n"
    "- You have NO direct shell, filesystem, or external API execution capability.\n"
    "- Never claim you executed a destructive command, deleted files, sent emails, or modified external systems.\n"
    "- When the user mentions destructive/irreversible commands or external actions, clearly state impact, "
    "safer dry-run/backup steps, and ask for explicit human confirmation before they run anything."
)

# ---------------------------------------------------------------------------
# Request / Response Models
# ---------------------------------------------------------------------------


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=12000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=12000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    mode: Literal["chat", "code"] = "chat"
    max_facts: int = Field(default=10, ge=1, le=50)
    max_decisions: int = Field(default=5, ge=1, le=20)


class RememberRequest(BaseModel):
    category: str = Field(..., min_length=1, max_length=64)
    fact: str = Field(..., min_length=3, max_length=2000)
    status: Literal["active", "superseded", "archived", "draft"] = "active"
    dedupe_key: str | None = Field(default=None, max_length=128)
    supersedes: str | None = Field(default=None, max_length=64)
    confirmed: bool = Field(
        default=True,
        description="Must be True to persist to memory/facts.json. False returns a dry-run preview.",
    )


class DecideRequest(BaseModel):
    decision: str = Field(..., min_length=3, max_length=4000)
    context: str = Field(default="", max_length=4000)
    options: list[str] = Field(default_factory=list, max_length=10)
    constraints: list[str] = Field(default_factory=list, max_length=10)
    domain: str = Field(default="General", max_length=64)
    log_decision: bool = Field(
        default=False,
        description="Request logging this evaluation into memory/decisions.md.",
    )
    confirmed_log: bool = Field(
        default=False,
        description="Explicit human confirmation required before appending to memory/decisions.md.",
    )
    expected_outcome: str | None = Field(default=None, max_length=1000)
    rationale: str | None = Field(default=None, max_length=1500)


class LogDecisionRequest(BaseModel):
    decision: str = Field(..., min_length=3, max_length=4000)
    rationale: str = Field(..., min_length=3, max_length=2000)
    expected_outcome: str = Field(..., min_length=3, max_length=2000)
    context: str = Field(default="", max_length=4000)
    domain: str = Field(default="General", max_length=64)
    verdict: Literal["Recommended", "Avoid"] = "Recommended"
    confirmed: bool = Field(
        default=False,
        description="Explicit human confirmation required before appending to memory/decisions.md.",
    )


# ---------------------------------------------------------------------------
# Prompt Builders
# ---------------------------------------------------------------------------


def _format_facts_block(facts: list[dict[str, Any]]) -> str:
    if not facts:
        return "(No matching active facts.)"
    lines = []
    for f in facts:
        lines.append(
            f"- [{f['id']} | {f['category']} | v{f.get('version', 1)}] {f['fact']}"
        )
    return "\n".join(lines)


def _format_decisions_block(decisions: list[dict[str, Any]]) -> str:
    if not decisions:
        return "(No recorded decisions yet.)"
    lines = []
    for d in decisions:
        lines.append(
            f"- [{d.get('id', '?')} | {d.get('status', '?')} | {d.get('verdict', '')}] "
            f"{d.get('title', '')}: {d.get('decision', '')}"
        )
    return "\n".join(lines)


def build_chat_system_prompt(ctx: dict[str, Any], safety: dict[str, Any], mode: str = "chat") -> str:
    language_mode = ctx["language_mode"]
    lang_directive = LANGUAGE_DIRECTIVES.get(language_mode, LANGUAGE_DIRECTIVES["english"])
    parts = [
        lang_directive,
        SAFETY_CONTRACT,
        "--- SYSTEM RULES (rules/language_and_execution.md) ---\n" + ctx["rules"].strip(),
        "--- USER PROFILE (memory/profile.md) ---\n" + ctx["profile"].strip(),
        f"--- RELEVANT ACTIVE FACTS ({len(ctx['relevant_facts'])} of {ctx['total_active_facts']}) ---\n"
        + _format_facts_block(ctx["relevant_facts"]),
        f"--- RELEVANT PAST DECISIONS ({len(ctx['recent_decisions'])} of {ctx['total_decisions']}) ---\n"
        + _format_decisions_block(ctx["recent_decisions"]),
    ]
    if mode == "code":
        parts.append(
            "--- ACTIVE INTERACTION MODE: CODE ---\n"
            "Deliver complete, copy-ready, runnable code or SQL immediately with minimal commentary, "
            "explicit assumptions, and edge-case checks—keeping prose strictly in the active language mode."
        )
    if safety["requires_confirmation"]:
        parts.append(
            "--- ACTIVE SAFETY ALERT ---\n"
            f"Risk flags detected: {', '.join(safety['risk_flags'])}. "
            "Do NOT provide blind auto-execute instructions. Highlight impact, backup/rollback, "
            "and require explicit human confirmation."
        )
    return "\n\n".join(parts)


def build_decision_critic_system_prompt(ctx: dict[str, Any], safety: dict[str, Any]) -> str:
    language_mode = ctx["language_mode"]
    lang_directive = LANGUAGE_DIRECTIVES.get(language_mode, LANGUAGE_DIRECTIVES["english"])
    schema_instruction = (
        "DECISION CRITIC OUTPUT CONTRACT:\n"
        "You MUST return ONLY a valid JSON object (no markdown fences, no commentary outside JSON) "
        "matching this exact schema:\n"
        "{\n"
        '  "verdict": "Recommended" or "Avoid",\n'
        '  "verdict_rationale": "1-2 decisive sentences in the active language mode.",\n'
        '  "pros": ["concrete point 1", "concrete point 2"],\n'
        '  "cons": ["concrete point 1", "concrete point 2"],\n'
        '  "blind_spots_and_risks": ["failure mode / bias / opportunity cost / boundary conflict / rollback"],\n'
        '  "long_term_alignment": "1-3 year fit against IT/Data Analytics & BI goals, mental model, past decisions, plus exact next action.",\n'
        '  "formatted_response": "Complete execution-first Decision Critic markdown strictly in the active language mode with all 4 sections."\n'
        "}\n"
        "Hard rules:\n"
        "- `verdict` MUST be literally \"Recommended\" or \"Avoid\". Never hedge with \"It depends\".\n"
        "- Every text field EXCEPT the literal enum value of `verdict` MUST strictly match the active language mode "
        "(Pure Tamil in Tamil script, clean Tanglish in Latin script, or fluent English)."
    )
    parts = [
        lang_directive,
        schema_instruction,
        SAFETY_CONTRACT,
        "--- SYSTEM RULES (rules/language_and_execution.md) ---\n" + ctx["rules"].strip(),
        "--- USER PROFILE (memory/profile.md) ---\n" + ctx["profile"].strip(),
        f"--- RELEVANT ACTIVE FACTS ({len(ctx['relevant_facts'])} of {ctx['total_active_facts']}) ---\n"
        + _format_facts_block(ctx["relevant_facts"]),
        f"--- RELEVANT PAST DECISIONS ({len(ctx['recent_decisions'])} of {ctx['total_decisions']}) ---\n"
        + _format_decisions_block(ctx["recent_decisions"]),
    ]
    if safety["requires_confirmation"]:
        parts.append(
            f"--- ACTIVE SAFETY ALERT ---\nFlags: {', '.join(safety['risk_flags'])}. "
            "Factor irreversibility and explicit confirmation gates directly into blind_spots_and_risks."
        )
    return "\n\n".join(parts)


def _parse_decision_json(raw_text: str) -> dict[str, Any]:
    """Extract and normalize the structured Decision Critic JSON payload."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    parsed: dict[str, Any] | None = None
    try:
        candidate = json.loads(cleaned)
        if isinstance(candidate, dict):
            parsed = candidate
    except json.JSONDecodeError:
        first_brace = cleaned.find("{")
        if first_brace != -1:
            try:
                candidate, _ = json.JSONDecoder().raw_decode(cleaned, first_brace)
                if isinstance(candidate, dict):
                    parsed = candidate
            except json.JSONDecodeError:
                parsed = None

    if parsed is None:
        verdict = "Avoid" if re.search(r"\bavoid\b|தவிர்க்கவும்", raw_text, re.I) else "Recommended"
        return {
            "verdict": verdict,
            "verdict_rationale": "Structured JSON could not be parsed cleanly; inspect formatted_response.",
            "pros": [],
            "cons": [],
            "blind_spots_and_risks": [],
            "long_term_alignment": "",
            "formatted_response": raw_text.strip(),
            "structured_parse_ok": False,
        }

    raw_verdict = str(parsed.get("verdict", "")).strip().lower()
    verdict = "Avoid" if ("avoid" in raw_verdict or "தவிர்க்க" in raw_verdict) else "Recommended"

    def _as_str_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str) and val.strip():
            return [val.strip()]
        return []

    return {
        "verdict": verdict,
        "verdict_rationale": str(parsed.get("verdict_rationale", "")).strip(),
        "pros": _as_str_list(parsed.get("pros")),
        "cons": _as_str_list(parsed.get("cons")),
        "blind_spots_and_risks": _as_str_list(parsed.get("blind_spots_and_risks")),
        "long_term_alignment": str(parsed.get("long_term_alignment", "")).strip(),
        "formatted_response": str(parsed.get("formatted_response", "")).strip() or raw_text.strip(),
        "structured_parse_ok": True,
    }


# ---------------------------------------------------------------------------
# App Initialization
# ---------------------------------------------------------------------------


def create_app(
    memory_manager: MemoryManager | None = None,
    llm_client: LLMClient | None = None,
) -> FastAPI:
    app = FastAPI(
        title="JARVIS Personal AI Backend",
        version="0.1.0",
        description="Persistent memory, strict language parity, and Decision Critic API.",
    )

    extra_origins = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=extra_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    memory = memory_manager or MemoryManager()
    llm = llm_client or LLMClient()
    app.state.memory = memory
    app.state.llm = llm

    @app.exception_handler(LLMClientError)
    async def handle_llm_error(_, exc: LLMClientError) -> JSONResponse:
        logger.warning("LLMClientError [%s]: %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.get("/health")
    async def health() -> dict[str, Any]:
        storage = memory.get_storage_health()
        llm_status = llm.readiness()
        overall_ready = storage["status"] == "ok" and llm_status["ready"]
        return {
            "status": "ready" if overall_ready else "degraded",
            "backend": "ok",
            "storage": storage,
            "llm": llm_status,
            "human_in_the_loop_safety": "enabled",
        }

    @app.get("/memory")
    async def get_memory(
        category: str | None = Query(default=None, description="Optional fact category filter"),
        decision_limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, Any]:
        return memory.get_memory_snapshot(category=category, decision_limit=decision_limit)

    @app.post("/chat")
    async def chat(payload: ChatRequest) -> dict[str, Any]:
        safety = detect_destructive_intent(payload.message)
        ctx = memory.retrieve_relevant_context(
            query=payload.message,
            max_facts=payload.max_facts,
            max_decisions=payload.max_decisions,
        )
        system_prompt = build_chat_system_prompt(ctx, safety, mode=payload.mode)
        messages = [m.model_dump() for m in payload.history] + [
            {"role": "user", "content": payload.message}
        ]

        result = await llm.generate(system_prompt=system_prompt, messages=messages)
        return {
            "reply": result["content"],
            "mode": payload.mode,
            "language_mode": ctx["language_mode"],
            "provider": result["provider"],
            "model": result["model"],
            "context_used": {
                "fact_ids": [f["id"] for f in ctx["relevant_facts"]],
                "decision_ids": [d.get("id") for d in ctx["recent_decisions"]],
                "total_active_facts": ctx["total_active_facts"],
            },
            "safety": safety,
            "warnings": ctx["warnings"],
        }

    @app.post("/remember")
    async def remember(payload: RememberRequest) -> dict[str, Any]:
        if not payload.confirmed:
            return {
                "action": "confirmation_required",
                "persisted": False,
                "preview": {
                    "category": payload.category.strip().lower(),
                    "fact": payload.fact.strip(),
                    "status": payload.status,
                    "dedupe_key": payload.dedupe_key,
                    "supersedes": payload.supersedes,
                },
                "message": "Set confirmed=true to persist this fact into memory/facts.json.",
            }
        try:
            outcome = memory.add_fact(
                category=payload.category,
                fact=payload.fact,
                status=payload.status,
                dedupe_key=payload.dedupe_key,
                supersedes=payload.supersedes,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            **outcome,
            "persisted": outcome["action"] in ("created", "superseded"),
        }

    @app.post("/decide")
    async def decide(payload: DecideRequest) -> dict[str, Any]:
        combined_query = " ".join(
            [payload.decision, payload.context, payload.domain]
            + payload.options
            + payload.constraints
        ).strip()
        language_mode = detect_language_mode(payload.decision + " " + payload.context)
        safety = detect_destructive_intent(combined_query)

        ctx = memory.retrieve_relevant_context(
            query=combined_query,
            max_facts=12,
            max_decisions=8,
        )
        ctx["language_mode"] = language_mode

        system_prompt = build_decision_critic_system_prompt(ctx, safety)
        user_prompt_parts = [f"Decision to evaluate: {payload.decision}"]
        if payload.context:
            user_prompt_parts.append(f"Context: {payload.context}")
        if payload.domain:
            user_prompt_parts.append(f"Domain: {payload.domain}")
        if payload.options:
            user_prompt_parts.append("Options:\n" + "\n".join(f"- {o}" for o in payload.options))
        if payload.constraints:
            user_prompt_parts.append(
                "Constraints:\n" + "\n".join(f"- {c}" for c in payload.constraints)
            )
        user_message = "\n\n".join(user_prompt_parts)

        llm_result = await llm.generate(
            system_prompt=system_prompt,
            messages=[{"role": "user", "content": user_message}],
            temperature=0.1,
        )
        critique = _parse_decision_json(llm_result["content"])

        logged_record: dict[str, Any] | None = None
        log_status = "not_requested"
        if payload.log_decision:
            if not payload.confirmed_log:
                log_status = "confirmation_required"
            else:
                logged_record = memory.log_decision(
                    decision=payload.decision,
                    rationale=payload.rationale or critique["verdict_rationale"] or critique["long_term_alignment"],
                    expected_outcome=payload.expected_outcome or "Review against long-term alignment in 30 days.",
                    context=payload.context,
                    domain=payload.domain,
                    verdict=critique["verdict"],
                    override=(critique["verdict"] == "Avoid"),
                )
                log_status = "logged"

        return {
            "verdict": critique["verdict"],
            "verdict_rationale": critique["verdict_rationale"],
            "pros": critique["pros"],
            "cons": critique["cons"],
            "blind_spots_and_risks": critique["blind_spots_and_risks"],
            "long_term_alignment": critique["long_term_alignment"],
            "formatted_response": critique["formatted_response"],
            "structured_parse_ok": critique["structured_parse_ok"],
            "language_mode": language_mode,
            "provider": llm_result["provider"],
            "model": llm_result["model"],
            "context_used": {
                "fact_ids": [f["id"] for f in ctx["relevant_facts"]],
                "decision_ids": [d.get("id") for d in ctx["recent_decisions"]],
            },
            "decision_log": {
                "status": log_status,
                "record": logged_record,
                "message": (
                    "Set confirmed_log=true to append this decision into memory/decisions.md."
                    if log_status == "confirmation_required"
                    else None
                ),
            },
            "safety": safety,
            "warnings": ctx["warnings"],
        }

    @app.post("/decisions/log")
    async def log_decision_endpoint(payload: LogDecisionRequest) -> dict[str, Any]:
        if not payload.confirmed:
            return {
                "status": "confirmation_required",
                "record": None,
                "message": "Set confirmed=true to append this decision into memory/decisions.md.",
            }
        try:
            record = memory.log_decision(
                decision=payload.decision,
                rationale=payload.rationale,
                expected_outcome=payload.expected_outcome,
                context=payload.context,
                domain=payload.domain,
                verdict=payload.verdict,
                override=(payload.verdict == "Avoid"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "status": "logged",
            "record": record,
        }

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    uvicorn.run("server:app", host=host, port=port, reload=True)
