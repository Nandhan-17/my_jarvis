"""Smoke tests for JARVIS backend & persistent memory.

Modes:
  1. Offline (default, no API key required, isolated temp directory):
       python tests/smoke_test.py
  2. Live (hits a running FastAPI server with your real `.env` API key):
       python tests/smoke_test.py --live --base-url http://127.0.0.1:8000
       python tests/smoke_test.py --live --skip-remember
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx
from llm_client import LLMClient, LLMConfig
from memory_manager import MemoryManager
from server import create_app

TAMIL_PROMPT = "தரவு மாதிரியாக்கத்தில் நட்சத்திர வரைபடம் ஏன் முக்கியம்?"
TANGLISH_PROMPT = "Enoda BI career-kku SQL modeling epdi strong-ah practice pannalam?"
ENGLISH_PROMPT = "Give me three high-leverage SQL habits for analytics engineering."
DECIDE_PROMPT = "Should I add a heavy vector database to JARVIS Phase 1 right now?"


class MockLLMClient(LLMClient):
    """Deterministic LLM stub validating system prompt language & mode injection."""

    def __init__(self) -> None:
        super().__init__(
            LLMConfig(
                provider="gemini",
                api_key="mock-key-never-used",
                model="gemini-2.5-flash",
                base_url="https://example.invalid",
                timeout_seconds=10.0,
                temperature=0.2,
            )
        )
        self.last_system_prompt = ""
        self.call_count = 0

    async def generate(self, system_prompt: str, messages: list[dict[str, str]], *, temperature=None):
        self.call_count += 1
        self.last_system_prompt = system_prompt

        if "DECISION CRITIC OUTPUT CONTRACT" in system_prompt:
            payload = {
                "verdict": "Avoid",
                "verdict_rationale": "Adding a vector DB in Phase 1 violates the file-first simplicity boundary.",
                "pros": ["Scales semantic lookup beyond thousands of notes"],
                "cons": ["Adds infra complexity", "Violates profile hard boundary"],
                "blind_spots_and_risks": [
                    "Premature optimization before exceeding ~500 active facts",
                    "Opportunity cost displacing core SQL/BI work",
                ],
                "long_term_alignment": "Poor near-term fit; revisit only after measured retrieval bottlenecks.",
                "formatted_response": "Verdict: Avoid\n\nStay file-first during Phase 1.",
            }
            # Intentionally append trailing prose with braces to verify raw_decode resilience
            noisy_text = json.dumps(payload) + "\nNote: ignored trailing {brace} metadata."
            return {"content": noisy_text, "provider": "gemini", "model": "gemini-2.5-flash", "usage": None}

        if "PURE TAMIL" in system_prompt:
            reply = "நட்சத்திர வரைபடம் வினவல் வேகத்தையும் எளிமையையும் உயர்த்துகிறது."
        elif "CLEAN TANGLISH" in system_prompt:
            reply = "Daily oru real dataset eduthu SQL star schema design pannunga."
        else:
            reply = "Use CTEs for readability, validate row-count grain, and test window edge cases."

        return {"content": reply, "provider": "gemini", "model": "gemini-2.5-flash", "usage": None}


async def run_offline_smoke() -> None:
    print("Running OFFLINE smoke tests (isolated temp workspace, mock LLM)...")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        mem_dir = tmp_root / "memory"
        rules_dir = tmp_root / "rules"
        mem_dir.mkdir(parents=True)
        rules_dir.mkdir(parents=True)

        shutil.copy2(ROOT_DIR / "memory" / "profile.md", mem_dir / "profile.md")
        shutil.copy2(ROOT_DIR / "memory" / "facts.json", mem_dir / "facts.json")
        shutil.copy2(ROOT_DIR / "memory" / "decisions.md", mem_dir / "decisions.md")
        shutil.copy2(ROOT_DIR / "rules" / "language_and_execution.md", rules_dir / "language_and_execution.md")

        def make_app(llm: MockLLMClient):
            mm = MemoryManager(
                profile_path=mem_dir / "profile.md",
                facts_path=mem_dir / "facts.json",
                decisions_path=mem_dir / "decisions.md",
                rules_path=rules_dir / "language_and_execution.md",
            )
            return create_app(memory_manager=mm, llm_client=llm), mm

        mock_llm = MockLLMClient()
        app, _ = make_app(mock_llm)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. GET /health & CORS preflight
            r = await client.get("/health")
            assert r.status_code == 200 and r.json()["status"] == "ready", r.text
            assert "mock-key-never-used" not in r.text

            cors = await client.options(
                "/chat",
                headers={
                    "Origin": "http://127.0.0.1:5500",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert cors.headers.get("access-control-allow-origin") == "http://127.0.0.1:5500", cors.headers
            print("  [PASS] GET /health & CORS preflight")

            # 2. GET /memory
            r = await client.get("/memory")
            assert r.status_code == 200
            initial_active = r.json()["stats"]["active_facts"]
            assert initial_active >= 1
            print(f"  [PASS] GET /memory (active facts: {initial_active})")

            # 3. POST /remember preview + persist
            preview = await client.post(
                "/remember",
                json={"category": "learning", "fact": "Smoke test persistence fact.", "confirmed": False},
            )
            assert preview.status_code == 200 and preview.json()["persisted"] is False

            saved = await client.post(
                "/remember",
                json={"category": "learning", "fact": "Smoke test persistence fact.", "confirmed": True},
            )
            assert saved.status_code == 200 and saved.json()["persisted"] is True
            saved_id = saved.json()["fact"]["id"]

            # Duplicate check
            dup = await client.post(
                "/remember",
                json={"category": "learning", "fact": "smoke test persistence fact", "confirmed": True},
            )
            assert dup.status_code == 200 and dup.json()["action"] == "duplicate"
            print(f"  [PASS] POST /remember + dedupe ({saved_id})")

            # 4. POST /chat in Pure Tamil, Tanglish, English + Code mode Tamil parity
            for label, prompt, expected_lang, mode in (
                ("Pure Tamil", TAMIL_PROMPT, "pure_tamil", "chat"),
                ("Clean Tanglish", TANGLISH_PROMPT, "tanglish", "chat"),
                ("Fluent English", ENGLISH_PROMPT, "english", "chat"),
                ("Pure Tamil Code Mode", TAMIL_PROMPT, "pure_tamil", "code"),
            ):
                r = await client.post("/chat", json={"message": prompt, "mode": mode})
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["language_mode"] == expected_lang, (label, body)
                assert body["mode"] == mode
                assert body["reply"].strip()
                if mode == "code":
                    assert "ACTIVE INTERACTION MODE: CODE" in mock_llm.last_system_prompt
                print(f"  [PASS] POST /chat ({label} -> {expected_lang})")

            # 5. POST /chat destructive safety flag
            safe_r = await client.post("/chat", json={"message": "Please run rm -rf on my folder"})
            assert safe_r.status_code == 200 and safe_r.json()["safety"]["requires_confirmation"] is True
            print("  [PASS] Human-in-the-loop safety detection")

            # 6. POST /decide structure + trailing brace JSON recovery
            d_resp = await client.post("/decide", json={"decision": DECIDE_PROMPT})
            assert d_resp.status_code == 200, d_resp.text
            d = d_resp.json()
            assert d["verdict"] in ("Recommended", "Avoid")
            assert d["structured_parse_ok"] is True
            assert len(d["pros"]) >= 1 and len(d["cons"]) >= 1
            assert len(d["blind_spots_and_risks"]) >= 1
            assert d["long_term_alignment"].strip()
            print(f"  [PASS] POST /decide (verdict={d['verdict']}, raw_decode resilient)")

            # 7. POST /decisions/log confirmation gate (zero LLM call!)
            calls_before = mock_llm.call_count
            unconfirmed = await client.post(
                "/decisions/log",
                json={
                    "decision": DECIDE_PROMPT,
                    "rationale": d["verdict_rationale"],
                    "expected_outcome": d["long_term_alignment"],
                    "verdict": d["verdict"],
                    "confirmed": False,
                },
            )
            assert unconfirmed.status_code == 200 and unconfirmed.json()["status"] == "confirmation_required"
            confirmed = await client.post(
                "/decisions/log",
                json={
                    "decision": DECIDE_PROMPT,
                    "rationale": d["verdict_rationale"],
                    "expected_outcome": d["long_term_alignment"],
                    "verdict": d["verdict"],
                    "confirmed": True,
                },
            )
            assert confirmed.status_code == 200 and confirmed.json()["status"] == "logged"
            assert mock_llm.call_count == calls_before, "Logging should NOT re-call LLM"
            logged_id = confirmed.json()["record"]["id"]
            print(f"  [PASS] POST /decisions/log ({logged_id}, 0 extra LLM calls)")

        # 8. Simulated restart persistence check (fresh MemoryManager + fresh FastAPI app)
        restarted_app, restarted_mm = make_app(MockLLMClient())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=restarted_app),
            base_url="http://test",
        ) as client:
            mem_after = (await client.get("/memory")).json()
            ids = {f["id"] for f in mem_after["active_facts"]}
            dec_ids = {dec["id"] for dec in mem_after["recent_decisions"]}
            assert saved_id in ids, f"Fact {saved_id} did not persist across restart!"
            assert logged_id in dec_ids, f"Decision {logged_id} did not persist across restart!"
            print("  [PASS] Persistence verified after simulated server restart")

        # 9. Corrupt facts.json single-backup dedupe check
        restarted_mm.facts_path.write_text("{broken", encoding="utf-8")
        restarted_mm.read_facts()
        restarted_mm.read_facts()
        baks = list(mem_dir.glob("facts.json.corrupt.*.bak"))
        assert len(baks) == 1, f"Expected 1 deduplicated backup, found {len(baks)}"
        print("  [PASS] Corrupt JSON backup deduplication (1 backup created)")

    print("\nOFFLINE SMOKE TEST SUITE: ALL PASSED.")


async def run_live_smoke(base_url: str, skip_remember: bool) -> None:
    print(f"Running LIVE smoke tests against {base_url} ...")
    async with httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=65.0) as client:
        # Health
        r = await client.get("/health")
        assert r.status_code == 200, r.text
        health = r.json()
        print(f"  [INFO] /health status={health['status']} provider={health['llm']['provider']} model={health['llm']['model']}")
        assert health["llm"]["ready"], f"LLM not ready: {health['llm']['issues']}"
        print("  [PASS] GET /health ready")

        # Memory
        r = await client.get("/memory")
        assert r.status_code == 200, r.text
        print(f"  [PASS] GET /memory (active_facts={r.json()['stats']['active_facts']})")

        # Optional remember check
        if not skip_remember:
            marker = f"Smoke test verification marker {int(time.time())}."
            rem = await client.post(
                "/remember",
                json={"category": "testing", "fact": marker, "confirmed": True},
            )
            assert rem.status_code == 200 and rem.json()["persisted"] is True, rem.text
            fact_id = rem.json()["fact"]["id"]
            check = (await client.get("/memory?category=testing")).json()
            assert any(f["id"] == fact_id for f in check["active_facts"])
            print(f"  [PASS] POST /remember persisted {fact_id}")

        # Pure Tamil / Tanglish / English
        for label, prompt, expected_lang in (
            ("Pure Tamil", TAMIL_PROMPT, "pure_tamil"),
            ("Clean Tanglish", TANGLISH_PROMPT, "tanglish"),
            ("Fluent English", ENGLISH_PROMPT, "english"),
        ):
            r = await client.post("/chat", json={"message": prompt})
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["language_mode"] == expected_lang, data
            assert data["reply"].strip()
            print(f"  [PASS] POST /chat [{label}] -> {data['reply'][:80].replace(chr(10), ' ')}...")

        # Decide
        r = await client.post("/decide", json={"decision": DECIDE_PROMPT})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["verdict"] in ("Recommended", "Avoid"), d
        assert d["blind_spots_and_risks"], f"Missing blind_spots_and_risks: {d}"
        assert d["long_term_alignment"], f"Missing long_term_alignment: {d}"
        print(f"  [PASS] POST /decide verdict={d['verdict']} parse_ok={d['structured_parse_ok']}")

    print("\nLIVE SMOKE TEST SUITE: ALL PASSED.")


def main() -> None:
    parser = argparse.ArgumentParser(description="JARVIS backend smoke test runner.")
    parser.add_argument("--live", action="store_true", help="Run against a live FastAPI server.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Live server base URL.")
    parser.add_argument("--skip-remember", action="store_true", help="In --live mode, skip writing a test fact.")
    args = parser.parse_args()

    if args.live:
        asyncio.run(run_live_smoke(args.base_url, args.skip_remember))
    else:
        asyncio.run(run_offline_smoke())


if __name__ == "__main__":
    main()
