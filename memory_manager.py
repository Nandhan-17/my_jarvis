"""Persistent memory manager for JARVIS.

Stores dynamic memory (facts and decisions) in PostgreSQL via `DATABASE_URL`
and the `jarvis_memory` table using `psycopg`, with local file fallback when
`DATABASE_URL` is not configured. Profile and system rules remain managed in:
  - memory/profile.md
  - rules/language_and_execution.md

No vector database and no silent overwrites. All writes use an in-process
re-entrant lock plus PostgreSQL transaction-scoped advisory locks (or atomic
file replacement in file-fallback mode).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv
from psycopg import sql

logger = logging.getLogger("jarvis.memory")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_TABLE_NAME = "jarvis_memory"

REQUIRED_FACT_KEYS = {"id", "category", "fact", "date", "status"}
VALID_FACT_STATUSES = {"active", "superseded", "archived", "draft"}
VALID_DECISION_STATUSES = {"Planned", "Active", "Validated", "Superseded", "Reverted"}

# Common Tanglish words (Tamil written in Latin script) used for mode detection.
TANGLISH_MARKERS = {
    "enna", "epdi", "eppadi", "eppo", "sollunga", "sollu", "solren", "pannunga",
    "pannu", "panna", "pannren", "pannalama", "panlam", "pannalam", "irukku",
    "irukka", "irukkum", "irukkuma", "irundha", "indha", "andha", "ungaloda",
    "enoda", "nalla", "romba", "venum", "venuma", "vendaam", "vendam",
    "vendaama", "mudivu", "kidaikkum", "kidaikkuma", "theva", "thevai", "aana",
    "illa", "illai", "vaanga", "ponga", "paaru", "paarunga", "pathi", "konjam",
    "kandippa", "mukkiyam", "idhu", "adhu", "namma", "naan", "neenga",
    "ungakitta", "evlo", "ethu", "yen", "yaar", "seriya", "sari", "seri",
    "thappa", "thappu", "neram", "kaasu", "velai", "padippu", "thittam",
    "vaippu", "kuzhappam", "thelivu", "mudiyuma", "mudiyadhu", "podunga",
    "edunga", "kudunga", "varum", "varuma", "pogum", "poguma", "sollalaam",
    "theriyum", "theriyuma", "theriyala", "puriyudhu", "puriyuma", "puriyala",
    "unga", "enga", "avanga", "ippadi", "appadi", "kudukka", "poga", "vara",
    "paakka", "paarkalam", "paarkalama", "seiya", "seiyunga", "seiyalam",
    "seiyalama", "aagum", "aaga", "aachu", "panniten", "sonnen", "vachirukken",
    "irundhuchu", "ellam", "ellaam", "ellame", "konja", "mattum", "kooda",
    "koodadhu", "sollama", "edha", "yedha", "ingae", "angae", "ippo", "appo",
}

STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to",
    "of", "in", "for", "on", "with", "at", "by", "from", "as", "into", "that",
    "this", "these", "those", "it", "its", "or", "and", "but", "if", "not",
    "do", "does", "did", "have", "has", "had", "will", "would", "can", "could",
    "should", "may", "might", "i", "me", "my", "you", "your", "we", "our",
    "about", "what", "which", "who", "how", "when", "where", "why", "please",
    "give", "tell", "need", "want", "make", "use", "like", "just", "very",
    "enna", "epdi", "eppadi", "indha", "andha", "idhu", "adhu", "irukku",
}

DEFAULT_PROFILE_CONTENT = """# User Profile & Operating Context

## 1. Identity
- **Name / Callsign:** `[REPLACE_WITH_NAME]`
- **Assistant Callsign:** JARVIS
- **Primary Timezone:** `Asia/Kolkata` (IST, UTC+05:30)

## 2. Career & Technical Focus
- **Domain:** IT / Data Analytics & Business Intelligence (BI)

## 3. Learning & Work Style
- Project-driven, first-principles, rapid feedback loops.

## 4. Mental Model
- First principles, asymmetric leverage, evidence over intuition, single source of truth.

## 5. Hard "Do Not Recommend" Boundaries
1. No hype-driven over-engineering (heavy vector DBs, unnecessary microservices).
2. No premature voice/STT/TTS loops.
3. No silent overwrites or hardcoded secrets.
4. No low-signal filler or vague placeholders.
"""

DEFAULT_DECISIONS_CONTENT = """# Decision Log

> **Rule:** Never delete or silently rewrite historical entries.

## Recorded Decisions
"""

DEFAULT_RULES_CONTENT = """# System Rules: Language Discipline, Execution & Decision Critic

1. Match user input mode strictly: natural Pure Tamil, clean Tanglish, or fluent English.
2. Never stumble, sound robotic, or awkwardly mix Tamil script and English mid-sentence.
3. Execution-first: deliver complete, structured, high-signal output immediately with no filler.
4. Decision Critic format: Verdict (Recommended / Avoid), Pros & Cons, Risks & Blind Spots, Long-Term Alignment.
5. Human-in-the-loop safety: never auto-execute destructive file/system commands or external actions without explicit confirmation.
"""


def _now_ist() -> datetime:
    return datetime.now(IST)


def _now_iso() -> str:
    return _now_ist().isoformat(timespec="seconds")


def _normalize_text(text: str) -> str:
    """Normalize text for reliable deduplication matching."""
    return re.sub(r"\s+", " ", text.strip().lower()).rstrip(".")


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    return (slug[:max_len].rstrip("_")) or "general"


def _tokenize(text: str) -> set[str]:
    """Extract lowercase alphanumeric and Tamil Unicode word tokens."""
    raw = re.findall(r"[\w\u0B80-\u0BFF]+", text.lower(), flags=re.UNICODE)
    return {tok for tok in raw if len(tok) >= 2 and tok not in STOPWORDS}


def detect_language_mode(text: str) -> str:
    """Classify user input into 'pure_tamil', 'tanglish', or 'english'."""
    if not text or not text.strip():
        return "english"

    tamil_chars = len(re.findall(r"[\u0B80-\u0BFF]", text))
    latin_chars = len(re.findall(r"[A-Za-z]", text))
    total_alpha = tamil_chars + latin_chars

    if tamil_chars >= 2 and total_alpha > 0 and (tamil_chars / total_alpha) >= 0.25:
        return "pure_tamil"

    words = re.findall(r"[a-z]+", text.lower())
    if words:
        hits = sum(1 for w in words if w in TANGLISH_MARKERS)
        if hits >= 2 or (hits == 1 and len(words) <= 4):
            return "tanglish"

    return "english"


def _resolve_path(env_key: str, default_relative: str) -> Path:
    raw = os.getenv(env_key, "").strip()
    if not raw:
        return (BASE_DIR / default_relative).resolve()
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate.resolve()
    return (BASE_DIR / candidate).resolve()


def _format_dt_ist(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(IST).isoformat(timespec="seconds")
    if value:
        return str(value).strip()
    return _now_iso()


def _parse_datetime_ist(raw: str | None) -> datetime:
    if not raw:
        return _now_ist()
    text = str(raw).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except ValueError:
        pass
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=IST)
    except ValueError:
        return _now_ist()


def _safe_db_error(exc: Exception) -> str:
    """Return a concise DB error message without exposing connection secrets."""
    msg = re.sub(r"postgres(?:ql)?://\S+", "postgresql://[REDACTED]", str(exc), flags=re.I)
    msg = re.sub(r"password\s*=\s*\S+", "password=[REDACTED]", msg, flags=re.I)
    msg = re.sub(r"\s+", " ", msg).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _fact_to_content_json(entry: dict[str, Any]) -> str:
    payload = {
        "id": entry["id"],
        "fact": entry["fact"],
        "date": entry["date"],
        "version": entry.get("version", 1),
        "dedupe_key": entry.get("dedupe_key", f"{entry['category']}.{_slugify(entry['fact'])}"),
        "supersedes": entry.get("supersedes"),
        "superseded_by": entry.get("superseded_by"),
    }
    return json.dumps(payload, ensure_ascii=False)


def _decision_to_content_json(entry: dict[str, Any]) -> str:
    payload = {
        "id": entry["id"],
        "title": entry["title"],
        "date": entry.get("date", ""),
        "domain": entry.get("domain", "General"),
        "status": entry.get("status", "Active"),
        "review_date": entry.get("review_date", ""),
        "verdict": entry.get("verdict", ""),
        "decision": entry.get("decision", ""),
        "context": entry.get("context", ""),
        "rationale": entry.get("rationale", ""),
        "expected_outcome": entry.get("expected_outcome", ""),
        "actual_outcome": entry.get("actual_outcome", ""),
    }
    return json.dumps(payload, ensure_ascii=False)


def _decision_to_markdown(entry: dict[str, Any]) -> str:
    return (
        f"\n### [{entry['id']}] {entry['title']}\n\n"
        f"- **Date:** {entry.get('date', '')}\n"
        f"- **Domain:** {entry.get('domain', 'General')}\n"
        f"- **Status:** {entry.get('status', 'Active')}\n"
        f"- **Review Date:** {entry.get('review_date', '')}\n"
        f"- **Decision Critic Verdict:** {entry.get('verdict', '')}\n\n"
        f"- **Decision:** {entry.get('decision', '')}\n"
        f"- **Context:** {entry.get('context', '')}\n"
        f"- **Rationale:** {entry.get('rationale', '')}\n"
        f"- **Expected Outcome:** {entry.get('expected_outcome', '')}\n"
        f"- **Actual Outcome:** {entry.get('actual_outcome', '')}\n"
    )


class MemoryManager:
    """Safe, lock-guarded manager for JARVIS persistent memory (PostgreSQL + local rules/profile)."""

    def __init__(
        self,
        profile_path: Path | None = None,
        facts_path: Path | None = None,
        decisions_path: Path | None = None,
        rules_path: Path | None = None,
        database_url: str | None = None,
        table_name: str = DEFAULT_TABLE_NAME,
        seed_from_files: bool = True,
    ) -> None:
        self.profile_path = (profile_path or _resolve_path("PROFILE_PATH", "memory/profile.md")).resolve()
        self.facts_path = (facts_path or _resolve_path("FACTS_PATH", "memory/facts.json")).resolve()
        self.decisions_path = (decisions_path or _resolve_path("DECISIONS_PATH", "memory/decisions.md")).resolve()
        self.rules_path = (rules_path or _resolve_path("RULES_PATH", "rules/language_and_execution.md")).resolve()

        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
            raise ValueError(f"Invalid PostgreSQL table name: '{table_name}'.")
        self.table_name = table_name
        self._table_ident = sql.Identifier(self.table_name)
        self._advisory_lock_key = f"jarvis_memory:{self.table_name}"

        raw_db_url = os.getenv("DATABASE_URL", "").strip() if database_url is None else str(database_url).strip()
        self.database_url = raw_db_url
        self.use_postgres = bool(self.database_url)
        self.seed_from_files = seed_from_files
        self._db_initialized = False

        self._lock = threading.RLock()
        if not self.use_postgres:
            logger.warning("DATABASE_URL is not set; using local file fallback for facts and decisions.")
        self.ensure_initialized()

    # ------------------------------------------------------------------
    # PostgreSQL connection & table initialization helpers
    # ------------------------------------------------------------------

    def _connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.database_url, connect_timeout=5, autocommit=False)

    def _acquire_xact_lock(self, cur: psycopg.Cursor[Any]) -> None:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self._advisory_lock_key,))

    def _ensure_db_table_and_seed(self) -> None:
        """Ensure jarvis_memory exists and seed empty kinds from starter files once."""
        if not self.use_postgres:
            return
        create_stmt = sql.SQL(
            """
            CREATE TABLE IF NOT EXISTS {table} (
                id BIGSERIAL PRIMARY KEY,
                kind TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        ).format(table=self._table_ident)

        with self._connect() as conn:
            with conn.cursor() as cur:
                self._acquire_xact_lock(cur)
                cur.execute(create_stmt)

                if self.seed_from_files:
                    cur.execute(
                        sql.SQL("SELECT 1 FROM {table} WHERE kind = 'fact' LIMIT 1").format(
                            table=self._table_ident
                        )
                    )
                    if cur.fetchone() is None and self.facts_path.exists():
                        seed_facts, seed_warnings = self._read_facts_from_file(backup_on_corrupt=False)
                        for w in seed_warnings:
                            logger.warning("Seed facts.json warning: %s", w)
                        for entry in seed_facts:
                            cur.execute(
                                sql.SQL(
                                    "INSERT INTO {table} (kind, category, content, status, created_at) "
                                    "VALUES ('fact', %s, %s, %s, %s)"
                                ).format(table=self._table_ident),
                                (
                                    entry["category"],
                                    _fact_to_content_json(entry),
                                    entry["status"],
                                    _parse_datetime_ist(entry.get("date")),
                                ),
                            )
                        if seed_facts:
                            logger.info("Seeded %d facts into PostgreSQL table '%s'.", len(seed_facts), self.table_name)

                    cur.execute(
                        sql.SQL("SELECT 1 FROM {table} WHERE kind = 'decision' LIMIT 1").format(
                            table=self._table_ident
                        )
                    )
                    if cur.fetchone() is None and self.decisions_path.exists():
                        try:
                            raw_dec = self.decisions_path.read_text(encoding="utf-8")
                        except (OSError, UnicodeDecodeError) as exc:
                            raw_dec = ""
                            logger.warning("Could not read decisions.md for seeding: %s", exc)
                        if raw_dec.strip():
                            seed_decisions, _ = self._parse_decisions_markdown(raw_dec)
                            for entry in seed_decisions:
                                cur.execute(
                                    sql.SQL(
                                        "INSERT INTO {table} (kind, category, content, status, created_at) "
                                        "VALUES ('decision', %s, %s, %s, %s)"
                                    ).format(table=self._table_ident),
                                    (
                                        entry.get("domain") or "General",
                                        _decision_to_content_json(entry),
                                        entry.get("status") or "Active",
                                        _parse_datetime_ist(entry.get("date")),
                                    ),
                                )
                            if seed_decisions:
                                logger.info(
                                    "Seeded %d decisions into PostgreSQL table '%s'.",
                                    len(seed_decisions),
                                    self.table_name,
                                )

        self._db_initialized = True

    def _ensure_db_ready(self) -> None:
        if self.use_postgres and not self._db_initialized:
            self._ensure_db_table_and_seed()

    # ------------------------------------------------------------------
    # Safe initialization, reading, atomic writes, and validation
    # ------------------------------------------------------------------

    def _atomic_write_text(self, target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise

    def _backup_corrupt_file(self, path: Path) -> Path | None:
        if not path.exists():
            return None
        try:
            current_bytes = path.read_bytes()
            existing_backups = sorted(
                path.parent.glob(f"{path.name}.corrupt.*.bak"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if existing_backups and existing_backups[0].read_bytes() == current_bytes:
                return existing_backups[0]
        except OSError:
            pass
        stamp = _now_ist().strftime("%Y%m%dT%H%M%S")
        backup_path = path.with_name(f"{path.name}.corrupt.{stamp}.bak")
        try:
            shutil.copy2(path, backup_path)
            logger.warning("Backed up malformed file %s -> %s", path, backup_path)
            return backup_path
        except OSError as exc:
            logger.error("Failed to back up corrupt file %s: %s", path, exc)
            return None

    def ensure_initialized(self) -> list[str]:
        """Ensure starter profile/rules files exist and initialize jarvis_memory when using PostgreSQL."""
        created: list[str] = []
        with self._lock:
            for path, default_content in (
                (self.profile_path, DEFAULT_PROFILE_CONTENT),
                (self.rules_path, DEFAULT_RULES_CONTENT),
            ):
                if not path.exists():
                    self._atomic_write_text(path, default_content)
                    created.append(str(path))

            if self.use_postgres:
                try:
                    self._ensure_db_table_and_seed()
                except psycopg.Error as exc:
                    logger.error(
                        "PostgreSQL initialization failed for table '%s' (%s). Will retry on next request.",
                        self.table_name,
                        _safe_db_error(exc),
                    )
            else:
                if not self.decisions_path.exists():
                    self._atomic_write_text(self.decisions_path, DEFAULT_DECISIONS_CONTENT)
                    created.append(str(self.decisions_path))
                if not self.facts_path.exists():
                    self._atomic_write_text(self.facts_path, "[]\n")
                    created.append(str(self.facts_path))
        return created

    def read_profile(self) -> tuple[str, list[str]]:
        warnings: list[str] = []
        with self._lock:
            if not self.profile_path.exists():
                self._atomic_write_text(self.profile_path, DEFAULT_PROFILE_CONTENT)
                warnings.append(f"Missing profile file recreated at {self.profile_path.name}.")
            try:
                content = self.profile_path.read_text(encoding="utf-8")
                if not content.strip():
                    warnings.append("profile.md is empty; using minimal fallback context.")
                    return DEFAULT_PROFILE_CONTENT, warnings
                return content, warnings
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"Failed to read profile.md ({exc}); using fallback.")
                return DEFAULT_PROFILE_CONTENT, warnings

    def read_rules(self) -> tuple[str, list[str]]:
        warnings: list[str] = []
        with self._lock:
            if not self.rules_path.exists():
                self._atomic_write_text(self.rules_path, DEFAULT_RULES_CONTENT)
                warnings.append(f"Missing rules file recreated at {self.rules_path.name}.")
            try:
                content = self.rules_path.read_text(encoding="utf-8")
                if not content.strip():
                    warnings.append("language_and_execution.md is empty; using fallback rules.")
                    return DEFAULT_RULES_CONTENT, warnings
                return content, warnings
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"Failed to read rules file ({exc}); using fallback rules.")
                return DEFAULT_RULES_CONTENT, warnings

    def _validate_and_normalize_fact(self, entry: Any, index: int) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(entry, dict):
            return None, f"facts.json[{index}] is not an object; skipped."
        missing = REQUIRED_FACT_KEYS - set(entry.keys())
        if missing:
            return None, f"facts.json[{index}] missing required keys {sorted(missing)}; skipped."

        fact_text = str(entry.get("fact", "")).strip()
        category = str(entry.get("category", "")).strip().lower()
        fact_id = str(entry.get("id", "")).strip()
        date_val = str(entry.get("date", "")).strip()
        status = str(entry.get("status", "active")).strip().lower()

        if not fact_id or not category or not fact_text:
            return None, f"facts.json[{index}] has empty id/category/fact; skipped."
        if status not in VALID_FACT_STATUSES:
            return None, f"facts.json[{index}] has invalid status '{status}'; normalized to 'active'."

        normalized = {
            "id": fact_id,
            "category": category,
            "fact": fact_text,
            "date": date_val or _now_iso(),
            "status": status if status in VALID_FACT_STATUSES else "active",
            "version": int(entry["version"]) if isinstance(entry.get("version"), int) and entry["version"] >= 1 else 1,
            "dedupe_key": str(entry.get("dedupe_key") or f"{category}.{_slugify(fact_text)}").strip(),
            "supersedes": entry.get("supersedes") or None,
            "superseded_by": entry.get("superseded_by") or None,
        }
        return normalized, None

    def _decode_fact_row(
        self,
        row_id: int,
        category: str,
        content: str,
        status: str,
        created_at: Any,
    ) -> tuple[dict[str, Any] | None, str | None]:
        cat_norm = str(category or "general").strip().lower() or "general"
        status_norm = str(status or "active").strip().lower() or "active"
        raw_content = str(content or "").strip()
        if not raw_content:
            return None, f"{self.table_name}[id={row_id}] has empty fact content; skipped."

        parsed: dict[str, Any] | None = None
        if raw_content.startswith("{"):
            try:
                candidate = json.loads(raw_content)
                if isinstance(candidate, dict):
                    parsed = candidate
            except json.JSONDecodeError:
                return None, f"{self.table_name}[id={row_id}] has malformed JSON fact content; skipped."

        if parsed is not None:
            if "fact" not in parsed:
                return None, f"{self.table_name}[id={row_id}] JSON fact payload missing 'fact' key; skipped."
            raw_entry = {
                "id": parsed.get("id") or f"fact-db-{row_id}",
                "category": cat_norm,
                "fact": parsed.get("fact", ""),
                "date": parsed.get("date") or _format_dt_ist(created_at),
                "status": status_norm,
                "version": parsed.get("version", 1),
                "dedupe_key": parsed.get("dedupe_key"),
                "supersedes": parsed.get("supersedes"),
                "superseded_by": parsed.get("superseded_by"),
            }
        else:
            raw_entry = {
                "id": f"fact-db-{row_id}",
                "category": cat_norm,
                "fact": raw_content,
                "date": _format_dt_ist(created_at),
                "status": status_norm,
                "version": 1,
                "dedupe_key": f"{cat_norm}.{_slugify(raw_content)}",
                "supersedes": None,
                "superseded_by": None,
            }

        normalized, err = self._validate_and_normalize_fact(raw_entry, row_id)
        if err:
            err = err.replace(f"facts.json[{row_id}]", f"{self.table_name}[id={row_id}]")
        return normalized, err

    def _fetch_facts_with_row_ids(
        self,
        cur: psycopg.Cursor[Any],
    ) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
        cur.execute(
            sql.SQL(
                "SELECT id, category, content, status, created_at "
                "FROM {table} WHERE kind = 'fact' ORDER BY id ASC"
            ).format(table=self._table_ident)
        )
        valid_facts: list[dict[str, Any]] = []
        db_id_by_fact_id: dict[str, int] = {}
        warnings: list[str] = []
        for row_id, category, content, status, created_at in cur.fetchall():
            normalized, err = self._decode_fact_row(row_id, category, content, status, created_at)
            if err:
                warnings.append(err)
            if normalized is not None:
                if normalized["id"] in db_id_by_fact_id:
                    warnings.append(
                        f"Duplicate fact id '{normalized['id']}' at {self.table_name}[id={row_id}]; skipped."
                    )
                    continue
                db_id_by_fact_id[normalized["id"]] = int(row_id)
                valid_facts.append(normalized)
        return valid_facts, db_id_by_fact_id, warnings

    def _read_facts_from_db(self) -> tuple[list[dict[str, Any]], list[str]]:
        try:
            self._ensure_db_ready()
            with self._connect() as conn:
                with conn.cursor() as cur:
                    facts, _, warnings = self._fetch_facts_with_row_ids(cur)
                    return facts, warnings
        except psycopg.Error as exc:
            err_msg = _safe_db_error(exc)
            logger.error("Failed reading facts from PostgreSQL '%s': %s", self.table_name, err_msg)
            return [], [f"PostgreSQL read failed for facts ({err_msg})."]

    def _read_facts_from_file(self, backup_on_corrupt: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
        warnings: list[str] = []
        if not self.facts_path.exists():
            self._atomic_write_text(self.facts_path, "[]\n")
            warnings.append("Missing facts.json initialized as empty array.")
            return [], warnings

        try:
            raw_text = self.facts_path.read_text(encoding="utf-8")
            if not raw_text.strip():
                warnings.append("facts.json was empty; treated as [].")
                return [], warnings
            payload = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            backup = self._backup_corrupt_file(self.facts_path) if backup_on_corrupt else None
            backup_note = f" Backed up to {backup.name}." if backup else ""
            warnings.append(f"Malformed facts.json ({exc}).{backup_note} Returning empty list until repaired.")
            return [], warnings

        if not isinstance(payload, list):
            backup = self._backup_corrupt_file(self.facts_path) if backup_on_corrupt else None
            backup_note = f" Backed up to {backup.name}." if backup else ""
            warnings.append(f"facts.json root must be a JSON array.{backup_note} Returning empty list.")
            return [], warnings

        valid_facts: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(payload):
            normalized, err = self._validate_and_normalize_fact(item, idx)
            if err:
                warnings.append(err)
            if normalized is not None:
                if normalized["id"] in seen_ids:
                    warnings.append(f"Duplicate fact id '{normalized['id']}' at index {idx}; skipped.")
                    continue
                seen_ids.add(normalized["id"])
                valid_facts.append(normalized)
        return valid_facts, warnings

    def read_facts(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Read and validate facts from PostgreSQL jarvis_memory (or facts.json fallback)."""
        with self._lock:
            if self.use_postgres:
                return self._read_facts_from_db()
            return self._read_facts_from_file(backup_on_corrupt=True)

    def _save_facts(self, facts: list[dict[str, Any]]) -> None:
        serialized = json.dumps(facts, indent=2, ensure_ascii=False) + "\n"
        self._atomic_write_text(self.facts_path, serialized)

    def _decode_decision_row(
        self,
        row_id: int,
        category: str,
        content: str,
        status: str,
        created_at: Any,
    ) -> tuple[dict[str, Any] | None, str | None]:
        raw_content = str(content or "").strip()
        if not raw_content:
            return None, f"{self.table_name}[id={row_id}] has empty decision content; skipped."

        domain_val = str(category or "General").strip() or "General"
        status_val = str(status or "Active").strip() or "Active"

        if raw_content.startswith("{"):
            try:
                parsed = json.loads(raw_content)
                if isinstance(parsed, dict):
                    decision_text = str(parsed.get("decision", "")).strip()
                    title_text = str(parsed.get("title", "")).strip() or (
                        decision_text[:68].rstrip(" .,;") + ("..." if len(decision_text) > 68 else "")
                    )
                    return {
                        "id": str(parsed.get("id") or f"DEC-DB-{row_id}").strip(),
                        "title": title_text or f"Decision {row_id}",
                        "date": str(parsed.get("date") or _format_dt_ist(created_at)[:10]).strip(),
                        "domain": domain_val if domain_val else str(parsed.get("domain") or "General"),
                        "status": status_val if status_val else str(parsed.get("status") or "Active"),
                        "review_date": str(parsed.get("review_date") or "").strip(),
                        "verdict": str(parsed.get("verdict") or "").strip(),
                        "decision": decision_text,
                        "context": str(parsed.get("context") or "").strip(),
                        "rationale": str(parsed.get("rationale") or "").strip(),
                        "expected_outcome": str(parsed.get("expected_outcome") or "").strip(),
                        "actual_outcome": str(parsed.get("actual_outcome") or "").strip(),
                    }, None
            except json.JSONDecodeError:
                return None, f"{self.table_name}[id={row_id}] has malformed JSON decision content; skipped."

        if "### [DEC-" in raw_content:
            parsed_entries, parse_warnings = self._parse_decisions_markdown(raw_content)
            if parsed_entries:
                return parsed_entries[0], (parse_warnings[0] if parse_warnings else None)

        return {
            "id": f"DEC-DB-{row_id}",
            "title": raw_content[:68].rstrip(" .,;") + ("..." if len(raw_content) > 68 else ""),
            "date": _format_dt_ist(created_at)[:10],
            "domain": domain_val,
            "status": status_val,
            "review_date": "",
            "verdict": "",
            "decision": raw_content,
            "context": "",
            "rationale": "",
            "expected_outcome": "",
            "actual_outcome": "",
        }, None

    def _fetch_decisions(self, cur: psycopg.Cursor[Any]) -> tuple[list[dict[str, Any]], list[str]]:
        cur.execute(
            sql.SQL(
                "SELECT id, category, content, status, created_at "
                "FROM {table} WHERE kind = 'decision' ORDER BY id ASC"
            ).format(table=self._table_ident)
        )
        entries: list[dict[str, Any]] = []
        warnings: list[str] = []
        for row_id, category, content, status, created_at in cur.fetchall():
            entry, err = self._decode_decision_row(row_id, category, content, status, created_at)
            if err:
                warnings.append(err)
            if entry is not None:
                entries.append(entry)
        return entries, warnings

    def _read_decisions_from_db(self) -> tuple[list[dict[str, Any]], list[str]]:
        try:
            self._ensure_db_ready()
            with self._connect() as conn:
                with conn.cursor() as cur:
                    return self._fetch_decisions(cur)
        except psycopg.Error as exc:
            err_msg = _safe_db_error(exc)
            logger.error("Failed reading decisions from PostgreSQL '%s': %s", self.table_name, err_msg)
            return [], [f"PostgreSQL read failed for decisions ({err_msg})."]

    def read_decisions_raw(self) -> tuple[str, list[str]]:
        warnings: list[str] = []
        with self._lock:
            if self.use_postgres:
                entries, warnings = self._read_decisions_from_db()
                blocks = [_decision_to_markdown(entry) for entry in entries]
                content = DEFAULT_DECISIONS_CONTENT.rstrip() + "\n" + "".join(blocks)
                return content, warnings
            if not self.decisions_path.exists():
                self._atomic_write_text(self.decisions_path, DEFAULT_DECISIONS_CONTENT)
                warnings.append("Missing decisions.md recreated from starter template.")
            try:
                content = self.decisions_path.read_text(encoding="utf-8")
                return content, warnings
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"Failed to read decisions.md ({exc}); using fallback.")
                return DEFAULT_DECISIONS_CONTENT, warnings

    def _parse_decisions_markdown(self, raw_markdown: str) -> tuple[list[dict[str, Any]], list[str]]:
        """Parse structured decision entries under '### [DEC-...] Title'."""
        # Ignore any fenced code blocks (such as the copy-ready template block)
        cleaned = re.sub(r"```[\s\S]*?```", "", raw_markdown)
        pattern = re.compile(r"^###\s+\[(DEC-[^\]]+)\]\s*(.+?)\s*$", re.MULTILINE)
        matches = list(pattern.finditer(cleaned))

        entries: list[dict[str, Any]] = []
        for idx, match in enumerate(matches):
            dec_id = match.group(1).strip()
            title = match.group(2).strip()
            start = match.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cleaned)
            body = cleaned[start:end].strip()

            def _extract_field(label: str) -> str:
                m = re.search(rf"-\s+\*\*{re.escape(label)}:\*\*\s*(.+?)(?=\n-\s+\*\*|\n###|\Z)", body, flags=re.DOTALL)
                return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""

            entries.append(
                {
                    "id": dec_id,
                    "title": title,
                    "date": _extract_field("Date"),
                    "domain": _extract_field("Domain"),
                    "status": _extract_field("Status"),
                    "review_date": _extract_field("Review Date"),
                    "verdict": _extract_field("Decision Critic Verdict"),
                    "decision": _extract_field("Decision"),
                    "context": _extract_field("Context"),
                    "rationale": _extract_field("Rationale"),
                    "expected_outcome": _extract_field("Expected Outcome"),
                    "actual_outcome": _extract_field("Actual Outcome"),
                }
            )
        return entries, []

    def parse_decisions(self, raw_markdown: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
        """Read structured decision records from PostgreSQL or parse supplied Markdown."""
        if raw_markdown is None:
            with self._lock:
                if self.use_postgres:
                    return self._read_decisions_from_db()
                raw_markdown, warnings = self.read_decisions_raw()
            entries, parse_warnings = self._parse_decisions_markdown(raw_markdown)
            return entries, warnings + parse_warnings
        return self._parse_decisions_markdown(raw_markdown)

    # ------------------------------------------------------------------
    # Write operations: add_fact & log_decision
    # ------------------------------------------------------------------

    def _next_fact_id(self, facts: list[dict[str, Any]], date_stamp: str) -> str:
        prefix = f"fact-{date_stamp}-"
        max_seq = 0
        for item in facts:
            fid = str(item.get("id", ""))
            if fid.startswith(prefix):
                tail = fid[len(prefix):]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
        return f"{prefix}{max_seq + 1:04d}"

    def _resolve_fact_mutation(
        self,
        facts: list[dict[str, Any]],
        clean_category: str,
        clean_fact: str,
        clean_status: str,
        norm_fact: str,
        resolved_key: str,
        supersedes: str | None,
        warnings: list[str],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
        """Compute duplicate hit, or (new_entry, target_prior) for creation/superseding."""
        # 1. Exact duplicate check against active facts
        for existing in facts:
            if existing["status"] != "active":
                continue
            same_text = _normalize_text(existing["fact"]) == norm_fact
            same_key = bool(resolved_key) and existing["dedupe_key"].lower() == resolved_key
            if (same_text and existing["category"] == clean_category) or (same_key and same_text):
                return (
                    {
                        "action": "duplicate",
                        "fact": existing,
                        "superseded_id": None,
                        "message": f"Skipped duplicate; already stored as active fact {existing['id']}.",
                        "warnings": warnings,
                    },
                    None,
                    None,
                )

        # 2. Versioning check (explicit `supersedes` OR matching active `dedupe_key` with new text)
        target_prior: dict[str, Any] | None = None
        if supersedes:
            for existing in facts:
                if existing["id"] == supersedes.strip():
                    target_prior = existing
                    break
            if target_prior is None:
                raise ValueError(f"Cannot supersede unknown fact id '{supersedes}'.")
        elif resolved_key:
            for existing in facts:
                if existing["status"] == "active" and existing["dedupe_key"].lower() == resolved_key:
                    target_prior = existing
                    break

        now = _now_ist()
        new_id = self._next_fact_id(facts, now.strftime("%Y%m%d"))
        final_key = (
            resolved_key
            or (target_prior["dedupe_key"] if target_prior else f"{clean_category}.{_slugify(clean_fact)}")
        )
        new_version = (target_prior["version"] + 1) if target_prior else 1

        new_entry: dict[str, Any] = {
            "id": new_id,
            "category": clean_category,
            "fact": clean_fact,
            "date": now.isoformat(timespec="seconds"),
            "status": clean_status,
            "version": new_version,
            "dedupe_key": final_key,
            "supersedes": target_prior["id"] if target_prior else None,
            "superseded_by": None,
        }
        return None, new_entry, target_prior

    def add_fact(
        self,
        category: str,
        fact: str,
        status: str = "active",
        dedupe_key: str | None = None,
        supersedes: str | None = None,
    ) -> dict[str, Any]:
        """Persist a timestamped fact with deduplication and non-destructive versioning.

        Returns a dict containing:
          - action: "created" | "superseded" | "duplicate"
          - fact: the persisted or matched fact record
          - superseded_id: prior fact ID if versioned, else None
          - message: concise summary
          - warnings: list of any validation warnings encountered while reading
        """
        clean_category = str(category).strip().lower()
        clean_fact = re.sub(r"\s+", " ", str(fact).strip())
        clean_status = str(status or "active").strip().lower()

        if not clean_category:
            raise ValueError("Fact 'category' must not be empty.")
        if not clean_fact:
            raise ValueError("Fact 'fact' text must not be empty.")
        if clean_status not in VALID_FACT_STATUSES:
            raise ValueError(
                f"Invalid status '{clean_status}'. Allowed: {sorted(VALID_FACT_STATUSES)}."
            )

        norm_fact = _normalize_text(clean_fact)
        resolved_key = (dedupe_key or "").strip().lower()

        with self._lock:
            if self.use_postgres:
                try:
                    self._ensure_db_ready()
                    with self._connect() as conn:
                        with conn.cursor() as cur:
                            self._acquire_xact_lock(cur)
                            facts, db_id_by_fact_id, warnings = self._fetch_facts_with_row_ids(cur)
                            dup_result, new_entry, target_prior = self._resolve_fact_mutation(
                                facts,
                                clean_category,
                                clean_fact,
                                clean_status,
                                norm_fact,
                                resolved_key,
                                supersedes,
                                warnings,
                            )
                            if dup_result is not None:
                                return dup_result
                            assert new_entry is not None

                            if target_prior is not None:
                                prior_row_id = db_id_by_fact_id.get(target_prior["id"])
                                if prior_row_id is None:
                                    raise RuntimeError(
                                        f"Database row not found for prior fact '{target_prior['id']}'."
                                    )
                                target_prior["status"] = "superseded"
                                target_prior["superseded_by"] = new_entry["id"]
                                cur.execute(
                                    sql.SQL(
                                        "UPDATE {table} SET status = 'superseded', content = %s "
                                        "WHERE id = %s AND kind = 'fact'"
                                    ).format(table=self._table_ident),
                                    (_fact_to_content_json(target_prior), prior_row_id),
                                )
                                action = "superseded"
                                message = (
                                    f"Stored {new_entry['id']} (v{new_entry['version']}) and marked prior fact "
                                    f"{target_prior['id']} as superseded."
                                )
                            else:
                                action = "created"
                                message = (
                                    f"Stored new active fact {new_entry['id']}."
                                    if clean_status == "active"
                                    else f"Stored fact {new_entry['id']} ({clean_status})."
                                )

                            cur.execute(
                                sql.SQL(
                                    "INSERT INTO {table} (kind, category, content, status, created_at) "
                                    "VALUES ('fact', %s, %s, %s, %s)"
                                ).format(table=self._table_ident),
                                (
                                    new_entry["category"],
                                    _fact_to_content_json(new_entry),
                                    new_entry["status"],
                                    _parse_datetime_ist(new_entry["date"]),
                                ),
                            )
                    return {
                        "action": action,
                        "fact": new_entry,
                        "superseded_id": target_prior["id"] if target_prior else None,
                        "message": message,
                        "warnings": warnings,
                    }
                except psycopg.Error as exc:
                    err_msg = _safe_db_error(exc)
                    logger.error("Failed storing fact in PostgreSQL '%s': %s", self.table_name, err_msg)
                    raise RuntimeError(f"Database error while storing fact: {err_msg}") from exc

            facts, warnings = self._read_facts_from_file(backup_on_corrupt=True)
            # Prevent mutating on top of an unreadable/corrupt JSON file silently
            if any("Malformed facts.json" in w or "root must be a JSON array" in w for w in warnings):
                raise RuntimeError(
                    "Refusing to write because facts.json is malformed. Repair it from the .corrupt.*.bak backup first."
                )

            dup_result, new_entry, target_prior = self._resolve_fact_mutation(
                facts,
                clean_category,
                clean_fact,
                clean_status,
                norm_fact,
                resolved_key,
                supersedes,
                warnings,
            )
            if dup_result is not None:
                return dup_result
            assert new_entry is not None

            if target_prior is not None:
                target_prior["status"] = "superseded"
                target_prior["superseded_by"] = new_entry["id"]
                action = "superseded"
                message = (
                    f"Stored {new_entry['id']} (v{new_entry['version']}) and marked prior fact "
                    f"{target_prior['id']} as superseded."
                )
            else:
                action = "created"
                message = (
                    f"Stored new active fact {new_entry['id']}."
                    if clean_status == "active"
                    else f"Stored fact {new_entry['id']} ({clean_status})."
                )

            facts.append(new_entry)
            self._save_facts(facts)

            return {
                "action": action,
                "fact": new_entry,
                "superseded_id": target_prior["id"] if target_prior else None,
                "message": message,
                "warnings": warnings,
            }

    def _next_decision_id(self, entries: list[dict[str, Any]], date_stamp: str) -> str:
        prefix = f"DEC-{date_stamp}-"
        max_seq = 0
        for item in entries:
            did = str(item.get("id", ""))
            if did.startswith(prefix):
                tail = did[len(prefix):]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
        return f"{prefix}{max_seq + 1:02d}"

    def log_decision(
        self,
        decision: str,
        rationale: str,
        expected_outcome: str,
        context: str = "",
        domain: str = "General",
        verdict: str = "Recommended",
        override: bool = False,
        status: str = "Active",
        review_days: int = 30,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Append a structured decision record to PostgreSQL jarvis_memory (or decisions.md fallback) without altering history."""
        clean_decision = re.sub(r"\s+", " ", str(decision).strip())
        clean_rationale = re.sub(r"\s+", " ", str(rationale).strip())
        clean_expected = re.sub(r"\s+", " ", str(expected_outcome).strip())
        clean_context = re.sub(r"\s+", " ", str(context or "").strip()) or "Logged via JARVIS backend API."
        clean_domain = str(domain or "General").strip()
        clean_status = str(status or "Active").strip()
        clean_verdict = "Avoid" if "avoid" in str(verdict).lower() else "Recommended"

        if not clean_decision:
            raise ValueError("Decision statement must not be empty.")
        if not clean_rationale:
            raise ValueError("Decision rationale must not be empty.")
        if not clean_expected:
            raise ValueError("Expected outcome must not be empty.")
        if clean_status not in VALID_DECISION_STATUSES:
            clean_status = "Active"

        now = _now_ist()
        date_str = now.strftime("%Y-%m-%d")
        review_date = (now + timedelta(days=max(1, int(review_days)))).strftime("%Y-%m-%d")
        heading_title = (title or "").strip() or (
            clean_decision[:68].rstrip(" .,;") + ("..." if len(clean_decision) > 68 else "")
        )
        override_label = "Yes" if override else "No"
        verdict_label = f"{clean_verdict} (Override: {override_label})"

        with self._lock:
            if self.use_postgres:
                try:
                    self._ensure_db_ready()
                    with self._connect() as conn:
                        with conn.cursor() as cur:
                            self._acquire_xact_lock(cur)
                            existing, warnings = self._fetch_decisions(cur)
                            dec_id = self._next_decision_id(existing, now.strftime("%Y%m%d"))
                            entry = {
                                "id": dec_id,
                                "title": heading_title,
                                "date": date_str,
                                "domain": clean_domain,
                                "status": clean_status,
                                "review_date": review_date,
                                "verdict": verdict_label,
                                "decision": clean_decision,
                                "context": clean_context,
                                "rationale": clean_rationale,
                                "expected_outcome": clean_expected,
                                "actual_outcome": f"`[PENDING — review on {review_date}]`",
                            }
                            cur.execute(
                                sql.SQL(
                                    "INSERT INTO {table} (kind, category, content, status, created_at) "
                                    "VALUES ('decision', %s, %s, %s, %s)"
                                ).format(table=self._table_ident),
                                (
                                    clean_domain,
                                    _decision_to_content_json(entry),
                                    clean_status,
                                    now,
                                ),
                            )
                    return {
                        "id": dec_id,
                        "title": heading_title,
                        "date": date_str,
                        "domain": clean_domain,
                        "status": clean_status,
                        "review_date": review_date,
                        "verdict": verdict_label,
                        "decision": clean_decision,
                        "context": clean_context,
                        "rationale": clean_rationale,
                        "expected_outcome": clean_expected,
                        "warnings": warnings,
                    }
                except psycopg.Error as exc:
                    err_msg = _safe_db_error(exc)
                    logger.error("Failed logging decision in PostgreSQL '%s': %s", self.table_name, err_msg)
                    raise RuntimeError(f"Database error while logging decision: {err_msg}") from exc

            raw, warnings = self.read_decisions_raw()
            existing, parse_warnings = self._parse_decisions_markdown(raw)
            warnings.extend(parse_warnings)

            dec_id = self._next_decision_id(existing, now.strftime("%Y%m%d"))
            entry = {
                "id": dec_id,
                "title": heading_title,
                "date": date_str,
                "domain": clean_domain,
                "status": clean_status,
                "review_date": review_date,
                "verdict": verdict_label,
                "decision": clean_decision,
                "context": clean_context,
                "rationale": clean_rationale,
                "expected_outcome": clean_expected,
                "actual_outcome": f"`[PENDING — review on {review_date}]`",
            }
            updated = raw.rstrip() + "\n" + _decision_to_markdown(entry)
            self._atomic_write_text(self.decisions_path, updated)

            return {
                "id": dec_id,
                "title": heading_title,
                "date": date_str,
                "domain": clean_domain,
                "status": clean_status,
                "review_date": review_date,
                "verdict": verdict_label,
                "decision": clean_decision,
                "context": clean_context,
                "rationale": clean_rationale,
                "expected_outcome": clean_expected,
                "warnings": warnings,
            }

    # ------------------------------------------------------------------
    # Retrieval & summary helpers
    # ------------------------------------------------------------------

    def _extract_profile_summary(self, profile_text: str) -> dict[str, Any]:
        """Extract concise section summaries and hard boundaries from profile.md."""
        sections: dict[str, str] = {}
        current_heading = "Overview"
        buffer: list[str] = []

        for line in profile_text.splitlines():
            heading_match = re.match(r"^##\s+(?:\d+\.\s*)?(.+?)\s*$", line)
            if heading_match:
                if buffer:
                    sections[current_heading] = "\n".join(buffer).strip()
                current_heading = heading_match.group(1).strip()
                buffer = []
            elif not line.startswith("# ") and not line.startswith("> "):
                if line.strip() and line.strip() != "---":
                    buffer.append(line)
        if buffer:
            sections[current_heading] = "\n".join(buffer).strip()

        boundaries: list[str] = []
        for heading, content in sections.items():
            if "do not recommend" in heading.lower() or "boundaries" in heading.lower():
                for line in content.splitlines():
                    item = re.sub(r"^\d+\.\s*", "", line).strip()
                    if item and item.startswith("**"):
                        boundaries.append(item)

        return {
            "sections": sections,
            "hard_boundaries": boundaries,
            "raw_length": len(profile_text),
        }

    def _read_facts_and_decisions(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        """Load facts and decisions using a single PostgreSQL connection when enabled."""
        if not self.use_postgres:
            facts, w_facts = self.read_facts()
            decisions, w_dec = self.parse_decisions()
            return facts, decisions, w_facts + w_dec

        warnings: list[str] = []
        valid_facts: list[dict[str, Any]] = []
        seen_fact_ids: set[str] = set()
        decisions: list[dict[str, Any]] = []

        self._ensure_db_ready()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "SELECT id, kind, category, content, status, created_at "
                        "FROM {table} WHERE kind IN ('fact', 'decision') ORDER BY id ASC"
                    ).format(table=self._table_ident)
                )
                for row_id, kind, category, content, status, created_at in cur.fetchall():
                    if kind == "fact":
                        normalized, err = self._decode_fact_row(row_id, category, content, status, created_at)
                        if err:
                            warnings.append(err)
                        if normalized is not None:
                            if normalized["id"] in seen_fact_ids:
                                warnings.append(
                                    f"Duplicate fact id '{normalized['id']}' at {self.table_name}[id={row_id}]; skipped."
                                )
                                continue
                            seen_fact_ids.add(normalized["id"])
                            valid_facts.append(normalized)
                    elif kind == "decision":
                        entry, err = self._decode_decision_row(row_id, category, content, status, created_at)
                        if err:
                            warnings.append(err)
                        if entry is not None:
                            decisions.append(entry)
        return valid_facts, decisions, warnings

    def retrieve_relevant_context(
        self,
        query: str,
        max_facts: int = 10,
        max_decisions: int = 5,
        include_full_profile: bool = True,
    ) -> dict[str, Any]:
        """Select only relevant active facts, recent decisions, profile, and rules.

        Uses deterministic token/category overlap scoring + recency tie-breaking
        instead of a heavy vector database. Always includes core rules and
        high-priority governance/preference facts.
        """
        warnings: list[str] = []
        profile_text, w_prof = self.read_profile()
        rules_text, w_rules = self.read_rules()
        warnings.extend(w_prof + w_rules)
        try:
            all_facts, decisions, w_mem = self._read_facts_and_decisions()
            warnings.extend(w_mem)
        except psycopg.Error as exc:
            err_msg = _safe_db_error(exc)
            logger.error("Failed reading context from PostgreSQL '%s': %s", self.table_name, err_msg)
            all_facts, decisions = [], []
            warnings.append(f"PostgreSQL read failed for memory ({err_msg}).")

        language_mode = detect_language_mode(query)
        query_tokens = _tokenize(query)
        query_lower = query.lower()

        active_facts = [f for f in all_facts if f.get("status") == "active"]
        always_include_categories = {"preferences", "workflow", "governance"}

        scored_facts: list[tuple[float, str, dict[str, Any]]] = []
        for fact in active_facts:
            score = 0.0
            cat = fact.get("category", "")
            fact_tokens = _tokenize(f"{cat} {fact.get('fact', '')} {fact.get('dedupe_key', '')}")
            overlap = query_tokens & fact_tokens
            if overlap:
                score += 2.0 * len(overlap)
            if cat and cat in query_lower:
                score += 2.5
            # Slight baseline priority for core behavioral invariants
            if cat in always_include_categories:
                score += 0.6
            if cat in {"career", "security"}:
                score += 0.25
            scored_facts.append((score, fact.get("date", ""), fact))

        scored_facts.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected_facts = [item[2] for item in scored_facts[: max(1, max_facts)]]

        scored_decisions: list[tuple[float, str, dict[str, Any]]] = []
        for dec in decisions:
            score = 0.0
            blob = f"{dec.get('title', '')} {dec.get('domain', '')} {dec.get('decision', '')} {dec.get('rationale', '')}"
            overlap = query_tokens & _tokenize(blob)
            if overlap:
                score += 2.0 * len(overlap)
            if dec.get("status", "").lower().startswith("active"):
                score += 0.5
            scored_decisions.append((score, dec.get("date", ""), dec))

        scored_decisions.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected_decisions = [item[2] for item in scored_decisions[: max(1, max_decisions)]]

        if include_full_profile:
            profile_context = profile_text
        else:
            summary = self._extract_profile_summary(profile_text)
            profile_context = "\n\n".join(
                f"## {k}\n{v}" for k, v in summary["sections"].items()
            )

        return {
            "language_mode": language_mode,
            "rules": rules_text,
            "profile": profile_context,
            "relevant_facts": selected_facts,
            "total_active_facts": len(active_facts),
            "recent_decisions": selected_decisions,
            "total_decisions": len(decisions),
            "warnings": warnings,
        }

    def get_memory_snapshot(self, category: str | None = None, decision_limit: int = 10) -> dict[str, Any]:
        """Return structured memory summary for GET /memory."""
        warnings: list[str] = []
        profile_text, w_prof = self.read_profile()
        warnings.extend(w_prof)
        try:
            facts, decisions, w_mem = self._read_facts_and_decisions()
            warnings.extend(w_mem)
        except psycopg.Error as exc:
            err_msg = _safe_db_error(exc)
            logger.error("Failed reading snapshot from PostgreSQL '%s': %s", self.table_name, err_msg)
            facts, decisions = [], []
            warnings.append(f"PostgreSQL read failed for memory ({err_msg}).")

        active_facts = [f for f in facts if f.get("status") == "active"]
        if category:
            cat_norm = category.strip().lower()
            filtered_active = [f for f in active_facts if f.get("category") == cat_norm]
        else:
            filtered_active = active_facts

        recent_decisions = sorted(
            decisions,
            key=lambda d: (d.get("date", ""), d.get("id", "")),
            reverse=True,
        )[: max(1, decision_limit)]

        return {
            "profile_summary": self._extract_profile_summary(profile_text),
            "active_facts": filtered_active,
            "stats": {
                "total_facts": len(facts),
                "active_facts": len(active_facts),
                "superseded_facts": sum(1 for f in facts if f.get("status") == "superseded"),
                "total_decisions": len(decisions),
            },
            "recent_decisions": recent_decisions,
            "warnings": warnings,
        }

    def get_storage_health(self) -> dict[str, Any]:
        """Return storage readiness (PostgreSQL jarvis_memory + profile/rules files) for GET /health."""
        warnings: list[str] = []

        if self.use_postgres:
            db_connected = False
            try:
                _, _, w_mem = self._read_facts_and_decisions()
                warnings.extend(w_mem)
                db_connected = True
            except psycopg.Error as exc:
                warnings.append(f"PostgreSQL unavailable for table '{self.table_name}' ({_safe_db_error(exc)}).")

            files = {
                "profile_md": {"path": str(self.profile_path), "exists": self.profile_path.exists()},
                "facts_json": {"path": f"postgresql:{self.table_name}?kind=fact", "exists": db_connected},
                "decisions_md": {"path": f"postgresql:{self.table_name}?kind=decision", "exists": db_connected},
                "rules_md": {"path": str(self.rules_path), "exists": self.rules_path.exists()},
            }
            all_present = all(item["exists"] for item in files.values())
            healthy = (
                db_connected
                and all_present
                and not any(
                    "Malformed" in w or "read failed" in w or "unavailable" in w for w in warnings
                )
            )
            return {
                "status": "ok" if healthy else "degraded",
                "backend": "postgresql",
                "table": self.table_name,
                "database": {"configured": True, "connected": db_connected},
                "files": files,
                "warnings": warnings,
            }

        _, w_facts = self.read_facts()
        warnings.extend(w_facts)
        _, w_dec = self.parse_decisions()
        warnings.extend(w_dec)

        files = {
            "profile_md": {"path": str(self.profile_path), "exists": self.profile_path.exists()},
            "facts_json": {"path": str(self.facts_path), "exists": self.facts_path.exists()},
            "decisions_md": {"path": str(self.decisions_path), "exists": self.decisions_path.exists()},
            "rules_md": {"path": str(self.rules_path), "exists": self.rules_path.exists()},
        }
        all_present = all(item["exists"] for item in files.values())
        healthy = all_present and not any("Malformed" in w for w in warnings)
        return {
            "status": "ok" if healthy else "degraded",
            "backend": "file",
            "database": {"configured": False, "connected": False},
            "files": files,
            "warnings": warnings,
        }
