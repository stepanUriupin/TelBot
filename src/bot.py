from __future__ import annotations

import asyncio
from contextlib import closing
from difflib import SequenceMatcher
import json
import logging
import os
import re
import time
import sqlite3
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.error import InvalidToken

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
LOGS = ROOT / "logs"
ENV_FILE = ROOT / ".env"
DB_FILE = DATA / "bot.sqlite3"
JSON_FILE = DATA / "data_export.json"
UNMATCHED_LOG_FILE = LOGS / "unmatched_questions.jsonl"
EXPORT_INTERVAL_SECONDS = 60 * 60
FAQ_FILE = ROOT / "config" / "faq.json"
MESSAGES_FILE = ROOT / "config" / "messages.json"
DIALOG_FILE = ROOT / "config" / "dialog.json"


def load_env() -> None:
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def parse_manager_map(raw: str) -> dict[int, str]:
    raw = raw.strip() or "{}"
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError('MANAGER_CHAT_IDS must be a JSON object mapping IDs to usernames') from exc
    if not isinstance(entries, dict):
        raise ValueError('MANAGER_CHAT_IDS must be a JSON object mapping IDs to usernames')

    managers: dict[int, str] = {}
    for raw_id, raw_username in entries.items():
        try:
            manager_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid manager Telegram ID: {raw_id!r}") from exc
        if not isinstance(raw_username, str) or not raw_username.strip():
            raise ValueError(f"Manager {manager_id} needs a non-empty username label")
        if manager_id in managers:
            raise ValueError(f"Duplicate manager Telegram ID: {manager_id}")
        managers[manager_id] = raw_username.strip()
    return managers

def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize(value: str) -> str:
    return " ".join(re.findall(r"[a-zа-я0-9]+", value.casefold().replace("ё", "е")))


def make_logger() -> logging.Logger:
    LOGS.mkdir(exist_ok=True)
    logger = logging.getLogger("stepan_bot")
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = RotatingFileHandler(
        LOGS / "bot.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


class Store:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self._last_export = 0.0

    def export_if_due(self, db: sqlite3.Connection, *, force: bool = False) -> None:
        """Refresh the human-readable snapshot at most once per hour."""
        now = time.monotonic()
        if force or now - self._last_export >= EXPORT_INTERVAL_SECONDS:
            self.export(db)
            self._last_export = now

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(DB_FILE, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def export(self, db: sqlite3.Connection) -> None:
        users = [dict(row) for row in db.execute(
            "SELECT telegram_id, phone, username, source FROM users ORDER BY telegram_id"
        )]
        messages = [dict(row) for row in db.execute("SELECT * FROM messages ORDER BY id")]
        activity = [dict(row) for row in db.execute("""
            SELECT telegram_id, username, last_activity_at, last_message
            FROM user_activity AS a
            ORDER BY telegram_id
        """)]
        payload = {"exported_at": stamp(), "users": users, "messages": messages,
                   "activity": activity}
        temp = JSON_FILE.with_suffix(".json.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(JSON_FILE)

    def initialize_sync(self) -> None:
        DATA.mkdir(exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY, phone TEXT NOT NULL, username TEXT,
                source TEXT, source_asked INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_id INTEGER NOT NULL,
                direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
                text TEXT NOT NULL, created_at TEXT NOT NULL,
                FOREIGN KEY(telegram_id) REFERENCES users(telegram_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS user_activity (
                telegram_id INTEGER PRIMARY KEY, username TEXT,
                last_activity_at TEXT NOT NULL, last_message TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pending_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                username TEXT,
                display_name TEXT NOT NULL,
                question TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'resolved')),
                accepted_by INTEGER,
                accepted_at TEXT,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                bitrix_lead_id INTEGER,
                FOREIGN KEY(telegram_id) REFERENCES users(telegram_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS unmatched_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                case_id INTEGER,
                original_text TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                created_at TEXT NOT NULL,
                llm_status TEXT NOT NULL DEFAULT 'disabled',
                llm_answer TEXT,
                review_status TEXT NOT NULL DEFAULT 'new')""")
            db.execute("""CREATE TABLE IF NOT EXISTS app_migrations (
                migration_key TEXT PRIMARY KEY, completed_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS llm_user_limits (
                telegram_id INTEGER PRIMARY KEY,
                minute_bucket INTEGER NOT NULL,
                minute_count INTEGER NOT NULL,
                day_key TEXT NOT NULL,
                day_count INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS llm_answer_cache (
                cache_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                answer TEXT,
                diagnostics_json TEXT NOT NULL,
                expires_at REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS llm_guard_log_windows (
                telegram_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                minute_bucket INTEGER NOT NULL,
                PRIMARY KEY (telegram_id, event_type, minute_bucket))""")
            pending_columns = {row["name"] for row in db.execute("PRAGMA table_info(pending_questions)")}
            if "accepted_by" not in pending_columns:
                db.execute("ALTER TABLE pending_questions ADD COLUMN accepted_by INTEGER")
            if "accepted_at" not in pending_columns:
                db.execute("ALTER TABLE pending_questions ADD COLUMN accepted_at TEXT")
            if "attachments_json" not in pending_columns:
                db.execute("""ALTER TABLE pending_questions ADD COLUMN attachments_json
                    TEXT NOT NULL DEFAULT '[]'""")
            if "bitrix_lead_id" not in pending_columns:
                db.execute("ALTER TABLE pending_questions ADD COLUMN bitrix_lead_id INTEGER")

            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            if "source" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN source TEXT")
                columns.add("source")
            if "source_asked" not in columns:
                db.execute("""ALTER TABLE users ADD COLUMN source_asked
                    INTEGER NOT NULL DEFAULT 0""")
                columns.add("source_asked")
            if "registered_at" in columns:
                last_seen = "last_seen" if "last_seen" in columns else "registered_at"
                db.execute(f"""INSERT OR IGNORE INTO user_activity
                    (telegram_id, username, last_activity_at, last_message)
                    SELECT telegram_id, username, {last_seen}, NULL FROM users""")
            else:
                db.execute("""INSERT OR IGNORE INTO user_activity
                    (telegram_id, username, last_activity_at, last_message)
                    SELECT telegram_id, username, ?, NULL FROM users""", (stamp(),))

            if "registered_at" in columns or "first_name" in columns or "last_seen" in columns:
                db.execute("""CREATE TABLE users_new (
                    telegram_id INTEGER PRIMARY KEY, phone TEXT NOT NULL,
                    username TEXT, source TEXT,
                    source_asked INTEGER NOT NULL DEFAULT 0)""")
                db.execute("""INSERT INTO users_new
                    (telegram_id, phone, username, source, source_asked)
                    SELECT telegram_id, phone, username, source, source_asked FROM users""")
                db.execute("DROP TABLE users")
                db.execute("ALTER TABLE users_new RENAME TO users")
            db.commit()
            self.migrate_unmatched_log_sync(db)
            self.export_if_due(db, force=True)

    def append_unmatched_log_sync(self, event: dict[str, Any]) -> None:
        LOGS.mkdir(exist_ok=True)
        log = logging.getLogger("stepan_bot.unmatched")
        if not log.handlers:
            handler = RotatingFileHandler(
                UNMATCHED_LOG_FILE, maxBytes=5_000_000, backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            log.addHandler(handler)
            log.setLevel(logging.INFO)
            log.propagate = False
        log.info(json.dumps(event, ensure_ascii=False, separators=(",", ":")))

    def migrate_unmatched_log_sync(self, db: sqlite3.Connection) -> None:
        migration_key = "unmatched_questions_jsonl_v1"
        if db.execute(
            "SELECT 1 FROM app_migrations WHERE migration_key=?", (migration_key,)
        ).fetchone():
            return

        rows = [dict(row) for row in db.execute(
            "SELECT * FROM unmatched_questions ORDER BY id"
        )]
        LOGS.mkdir(exist_ok=True)
        temp = UNMATCHED_LOG_FILE.with_suffix(".jsonl.tmp")
        lines = [json.dumps(
            {"event": "historical_import", **row},
            ensure_ascii=False, separators=(",", ":"),
        ) for row in rows]
        temp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        temp.replace(UNMATCHED_LOG_FILE)
        db.execute("INSERT INTO app_migrations (migration_key, completed_at) VALUES (?, ?)",
                   (migration_key, stamp()))
        db.commit()

    async def initialize(self) -> None:
        async with self.lock:
            await asyncio.to_thread(self.initialize_sync)

    def upsert_activity(self, db: sqlite3.Connection, user_id: int,
                        username: str | None, last_message: str) -> None:
        now = stamp()
        db.execute("""INSERT INTO user_activity
            (telegram_id, username, last_activity_at, last_message)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                username=excluded.username,
                last_activity_at=excluded.last_activity_at,
                last_message=excluded.last_message""",
            (user_id, username, now, last_message))
        db.execute("UPDATE users SET username=? WHERE telegram_id=?", (username, user_id))

    def touch_activity_sync(self, user_id: int, username: str | None,
                            last_message: str) -> None:
        with closing(self.connect()) as db:
            self.upsert_activity(db, user_id, username, last_message)
            db.commit()
            self.export_if_due(db)

    async def touch_activity(self, user_id: int, username: str | None,
                             last_message: str) -> None:
        async with self.lock:
            await asyncio.to_thread(self.touch_activity_sync, user_id, username, last_message)

    def register_sync(self, user: Any, phone: str) -> None:
        with closing(self.connect()) as db:
            db.execute("""INSERT INTO users (telegram_id, phone, username) VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                phone=excluded.phone, username=excluded.username""",
                (user.id, phone, user.username))
            db.commit()
            self.export_if_due(db)

    async def register(self, user: Any, phone: str) -> None:
        async with self.lock:
            await asyncio.to_thread(self.register_sync, user, phone)

    def user_phone_sync(self, user_id: int) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT phone FROM users WHERE telegram_id=?", (user_id,)
            ).fetchone()
            phone = row["phone"].strip() if row and row["phone"] else ""
            return phone or None

    async def user_phone(self, user_id: int) -> str | None:
        async with self.lock:
            return await asyncio.to_thread(self.user_phone_sync, user_id)

    def add_pending_question_sync(self, user_id: int, username: str | None,
                                  display_name: str, question: str) -> int:
        with closing(self.connect()) as db:
            cursor = db.execute("""INSERT INTO pending_questions
                (telegram_id, username, display_name, question, created_at)
                VALUES (?, ?, ?, ?, ?)""",
                (user_id, username, display_name, question, stamp()))
            db.commit()
            return int(cursor.lastrowid)

    async def add_pending_question(self, user_id: int, username: str | None,
                                   display_name: str, question: str) -> int:
        async with self.lock:
            return await asyncio.to_thread(
                self.add_pending_question_sync, user_id, username, display_name, question
            )

    def log_unmatched_sync(self, user_id: int, case_id: int | None,
                           original_text: str, normalized_text: str) -> int:
        with closing(self.connect()) as db:
            cursor = db.execute("""INSERT INTO unmatched_questions
                (telegram_id, case_id, original_text, normalized_text, created_at, llm_status)
                VALUES (?, ?, ?, ?, ?, 'pending')""",
                (user_id, case_id, original_text, normalized_text, stamp()))
            question_id = int(cursor.lastrowid)
            row = db.execute("SELECT * FROM unmatched_questions WHERE id=?",
                             (question_id,)).fetchone()
            db.commit()
            self.append_unmatched_log_sync({"event": "question_received", **dict(row)})
            return question_id

    async def log_unmatched(self, user_id: int, case_id: int | None,
                            original_text: str, normalized_text: str) -> int:
        async with self.lock:
            return await asyncio.to_thread(
                self.log_unmatched_sync, user_id, case_id, original_text, normalized_text
            )

    def update_unmatched_result_sync(self, question_id: int, status: str,
                                     answer: str | None,
                                     diagnostics: dict[str, Any] | None = None) -> None:
        with closing(self.connect()) as db:
            db.execute("""UPDATE unmatched_questions
                SET llm_status=?, llm_answer=? WHERE id=?""",
                (status, answer, question_id))
            row = db.execute("SELECT * FROM unmatched_questions WHERE id=?",
                             (question_id,)).fetchone()
            db.commit()
            if row:
                if status == "answered":
                    self.append_unmatched_log_sync({"llm_answer": answer})
                else:
                    self.append_unmatched_log_sync({
                        "event": "llm_result", **dict(row),
                        "llm_diagnostics": diagnostics or {},
                    })

    async def update_unmatched_result(self, question_id: int, status: str,
                                      answer: str | None,
                                      diagnostics: dict[str, Any] | None = None) -> None:
        async with self.lock:
            await asyncio.to_thread(
                self.update_unmatched_result_sync, question_id, status, answer,
                diagnostics,
            )

    def claim_llm_slot_sync(self, user_id: int, per_minute: int,
                            per_day: int) -> tuple[bool, str | None, int]:
        now = datetime.now(timezone.utc)
        now_epoch = now.timestamp()
        minute_bucket = int(now_epoch // 60)
        day_key = now.date().isoformat()
        minute_wait = max(1, 60 - int(now_epoch % 60))
        next_day = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        day_wait = max(1, int(next_day.timestamp() - now_epoch))

        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM llm_user_limits WHERE day_key < ?", (day_key,))
            row = db.execute("""SELECT minute_bucket, minute_count, day_key, day_count
                FROM llm_user_limits WHERE telegram_id=?""", (user_id,)).fetchone()
            minute_count = (row["minute_count"] if row and
                            row["minute_bucket"] == minute_bucket else 0)
            day_count = row["day_count"] if row and row["day_key"] == day_key else 0
            if day_count >= per_day:
                db.rollback()
                return False, "daily", day_wait
            if minute_count >= per_minute:
                db.rollback()
                return False, "minute", minute_wait

            db.execute("""INSERT INTO llm_user_limits
                (telegram_id, minute_bucket, minute_count, day_key, day_count)
                VALUES (?, ?, 1, ?, 1)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    minute_bucket=excluded.minute_bucket,
                    minute_count=CASE
                        WHEN llm_user_limits.minute_bucket=excluded.minute_bucket
                        THEN llm_user_limits.minute_count+1 ELSE 1 END,
                    day_key=excluded.day_key,
                    day_count=CASE
                        WHEN llm_user_limits.day_key=excluded.day_key
                        THEN llm_user_limits.day_count+1 ELSE 1 END""",
                (user_id, minute_bucket, day_key))
            db.commit()
            return True, None, 0

    async def claim_llm_slot(self, user_id: int, per_minute: int,
                             per_day: int) -> tuple[bool, str | None, int]:
        async with self.lock:
            return await asyncio.to_thread(
                self.claim_llm_slot_sync, user_id, per_minute, per_day
            )

    def get_llm_cache_sync(self, cache_key: str) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute("""SELECT status, answer, diagnostics_json, expires_at
                FROM llm_answer_cache WHERE cache_key=?""", (cache_key,)).fetchone()
            if not row:
                return None
            if row["expires_at"] <= time.time():
                db.execute("DELETE FROM llm_answer_cache WHERE cache_key=?", (cache_key,))
                db.commit()
                return None
            return {"status": row["status"], "answer": row["answer"],
                    "diagnostics": json.loads(row["diagnostics_json"])}

    async def get_llm_cache(self, cache_key: str) -> dict[str, Any] | None:
        async with self.lock:
            return await asyncio.to_thread(self.get_llm_cache_sync, cache_key)

    def set_llm_cache_sync(self, cache_key: str, status: str, answer: str | None,
                           diagnostics: dict[str, Any], ttl_seconds: int) -> None:
        with closing(self.connect()) as db:
            now = time.time()
            db.execute("DELETE FROM llm_answer_cache WHERE expires_at <= ?", (now,))
            db.execute("""INSERT INTO llm_answer_cache
                (cache_key, status, answer, diagnostics_json, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET status=excluded.status,
                    answer=excluded.answer, diagnostics_json=excluded.diagnostics_json,
                    expires_at=excluded.expires_at""",
                (cache_key, status, answer,
                 json.dumps(diagnostics, ensure_ascii=False), now + ttl_seconds))
            db.commit()

    async def set_llm_cache(self, cache_key: str, status: str, answer: str | None,
                            diagnostics: dict[str, Any], ttl_seconds: int) -> None:
        async with self.lock:
            await asyncio.to_thread(
                self.set_llm_cache_sync, cache_key, status, answer,
                diagnostics, ttl_seconds,
            )

    def log_guard_event_once_sync(self, user_id: int, event_type: str,
                                  reason: str, question: str) -> None:
        minute_bucket = int(time.time() // 60)
        with closing(self.connect()) as db:
            cursor = db.execute("""INSERT OR IGNORE INTO llm_guard_log_windows
                (telegram_id, event_type, minute_bucket) VALUES (?, ?, ?)""",
                (user_id, event_type, minute_bucket))
            db.execute("DELETE FROM llm_guard_log_windows WHERE minute_bucket < ?",
                       (minute_bucket - 1440,))
            db.commit()
            if cursor.rowcount == 1:
                self.append_unmatched_log_sync({
                    "event": event_type, "telegram_id": user_id,
                    "reason": reason, "minute_bucket": minute_bucket,
                    "question_sample": question[:300],
                })

    async def log_guard_event_once(self, user_id: int, event_type: str,
                                   reason: str, question: str) -> None:
        async with self.lock:
            await asyncio.to_thread(
                self.log_guard_event_once_sync, user_id, event_type, reason, question
            )

    def log_cached_llm_result_once_sync(self, user_id: int, status: str,
                                        answer: str | None,
                                        diagnostics: dict[str, Any],
                                        question: str) -> None:
        minute_bucket = int(time.time() // 60)
        with closing(self.connect()) as db:
            cursor = db.execute("""INSERT OR IGNORE INTO llm_guard_log_windows
                (telegram_id, event_type, minute_bucket)
                VALUES (?, 'llm_cache_hit', ?)""", (user_id, minute_bucket))
            db.execute("DELETE FROM llm_guard_log_windows WHERE minute_bucket < ?",
                       (minute_bucket - 1440,))
            db.commit()
            if cursor.rowcount != 1:
                return
            if status == "answered":
                self.append_unmatched_log_sync({"llm_answer": answer})
            else:
                self.append_unmatched_log_sync({
                    "event": "llm_cache_hit", "telegram_id": user_id,
                    "question_sample": question[:300], "status": status,
                    "llm_diagnostics": diagnostics,
                })

    async def log_cached_llm_result_once(self, user_id: int, status: str,
                                         answer: str | None,
                                         diagnostics: dict[str, Any],
                                         question: str) -> None:
        async with self.lock:
            await asyncio.to_thread(
                self.log_cached_llm_result_once_sync, user_id, status,
                answer, diagnostics, question,
            )

    def open_case_id_sync(self, user_id: int) -> int | None:
        with closing(self.connect()) as db:
            row = db.execute("""SELECT id FROM pending_questions
                WHERE telegram_id=? AND status='pending' AND accepted_by IS NULL
                ORDER BY id DESC LIMIT 1""", (user_id,)).fetchone()
            return int(row["id"]) if row else None

    async def open_case_id(self, user_id: int) -> int | None:
        async with self.lock:
            return await asyncio.to_thread(self.open_case_id_sync, user_id)

    def has_accepted_case_sync(self, user_id: int) -> bool:
        with closing(self.connect()) as db:
            return db.execute("""SELECT 1 FROM pending_questions
                WHERE telegram_id=? AND status='pending' AND accepted_by IS NOT NULL
                LIMIT 1""", (user_id,)).fetchone() is not None

    async def has_accepted_case(self, user_id: int) -> bool:
        async with self.lock:
            return await asyncio.to_thread(self.has_accepted_case_sync, user_id)

    def create_lead_sync(self, user: Any, phone: str, card: str,
                         attachments: list[dict[str, Any]] | None = None) -> int:
        with closing(self.connect()) as db:
            db.execute("""INSERT INTO users (telegram_id, phone, username) VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                phone=excluded.phone, username=excluded.username""",
                (user.id, phone, user.username))
            cursor = db.execute("""INSERT INTO pending_questions
                (telegram_id, username, display_name, question, created_at, attachments_json)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (user.id, user.username, user.full_name, card, stamp(),
                 json.dumps(attachments or [], ensure_ascii=False)))
            db.commit()
            self.export_if_due(db)
            return int(cursor.lastrowid)

    async def create_lead(self, user: Any, phone: str, card: str,
                          attachments: list[dict[str, Any]] | None = None) -> int:
        async with self.lock:
            return await asyncio.to_thread(
                self.create_lead_sync, user, phone, card, attachments
            )

    def bitrix_lead_id_sync(self, request_id: int) -> int | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT bitrix_lead_id FROM pending_questions WHERE id=?", (request_id,)
            ).fetchone()
            return int(row["bitrix_lead_id"]) if row and row["bitrix_lead_id"] else None

    async def bitrix_lead_id(self, request_id: int) -> int | None:
        async with self.lock:
            return await asyncio.to_thread(self.bitrix_lead_id_sync, request_id)

    def save_bitrix_lead_id_sync(self, request_id: int, bitrix_lead_id: int) -> None:
        with closing(self.connect()) as db:
            db.execute("UPDATE pending_questions SET bitrix_lead_id=? WHERE id=?",
                       (bitrix_lead_id, request_id))
            db.commit()

    async def save_bitrix_lead_id(self, request_id: int, bitrix_lead_id: int) -> None:
        async with self.lock:
            await asyncio.to_thread(
                self.save_bitrix_lead_id_sync, request_id, bitrix_lead_id
            )

    def pending_questions_sync(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("""SELECT id, telegram_id,
                username, display_name, question, created_at, accepted_by, accepted_at,
                attachments_json
                FROM pending_questions WHERE status='pending' ORDER BY id""")]

    async def pending_questions(self) -> list[dict[str, Any]]:
        async with self.lock:
            return await asyncio.to_thread(self.pending_questions_sync)

    def accepted_questions_sync(self, manager_id: int) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("""SELECT id, telegram_id,
                username, display_name, question, created_at, accepted_by, accepted_at,
                attachments_json
                FROM pending_questions WHERE status='pending' AND accepted_by=?
                ORDER BY accepted_at, id""", (manager_id,))]

    async def accepted_questions(self, manager_id: int) -> list[dict[str, Any]]:
        async with self.lock:
            return await asyncio.to_thread(self.accepted_questions_sync, manager_id)

    def get_pending_question_sync(self, question_id: int) -> dict[str, Any] | None:
        with closing(self.connect()) as db:
            row = db.execute("""SELECT id, telegram_id, username, display_name,
                question, accepted_by, accepted_at, attachments_json
                FROM pending_questions WHERE id=? AND status='pending'""",
                (question_id,)).fetchone()
            return dict(row) if row else None

    async def get_pending_question(self, question_id: int) -> dict[str, Any] | None:
        async with self.lock:
            return await asyncio.to_thread(self.get_pending_question_sync, question_id)

    def claim_question_sync(self, question_id: int, manager_id: int) -> tuple[str, dict[str, Any] | None]:
        with closing(self.connect()) as db:
            row = db.execute("""SELECT id, telegram_id, username, display_name,
                question, accepted_by, attachments_json FROM pending_questions
                WHERE id=? AND status='pending'""", (question_id,)).fetchone()
            if row is None:
                return "unavailable", None
            request = dict(row)
            if request["accepted_by"] is not None:
                return ("already_mine" if request["accepted_by"] == manager_id
                        else "already_claimed"), request
            cursor = db.execute("""UPDATE pending_questions
                SET accepted_by=?, accepted_at=?
                WHERE id=? AND status='pending' AND accepted_by IS NULL""",
                (manager_id, stamp(), question_id))
            db.commit()
            if cursor.rowcount == 1:
                request["accepted_by"] = manager_id
                return "claimed", request
            latest = db.execute("""SELECT id, telegram_id, username, display_name,
                question, accepted_by, attachments_json FROM pending_questions
                WHERE id=? AND status='pending'""", (question_id,)).fetchone()
            if latest is not None and latest["accepted_by"] is not None:
                latest = dict(latest)
                return ("already_mine" if latest["accepted_by"] == manager_id
                        else "already_claimed"), latest
            return "unavailable", None

    async def claim_question(self, question_id: int, manager_id: int) -> tuple[str, dict[str, Any] | None]:
        async with self.lock:
            return await asyncio.to_thread(self.claim_question_sync, question_id, manager_id)

    def release_question_sync(self, question_id: int, manager_id: int) -> None:
        with closing(self.connect()) as db:
            db.execute("""UPDATE pending_questions
                SET accepted_by=NULL, accepted_at=NULL
                WHERE id=? AND status='pending' AND accepted_by=?""",
                (question_id, manager_id))
            db.commit()

    async def release_question(self, question_id: int, manager_id: int) -> None:
        async with self.lock:
            await asyncio.to_thread(self.release_question_sync, question_id, manager_id)

    def set_user_source_sync(self, user_id: int, source: str) -> None:
        with closing(self.connect()) as db:
            db.execute("""UPDATE users SET source=?, source_asked=1
                WHERE telegram_id=?""", (source, user_id))
            db.commit()
            self.export_if_due(db)

    async def set_user_source(self, user_id: int, source: str) -> None:
        async with self.lock:
            await asyncio.to_thread(self.set_user_source_sync, user_id, source)

    def mark_user_source_asked_sync(self, user_id: int) -> None:
        with closing(self.connect()) as db:
            db.execute("UPDATE users SET source_asked=1 WHERE telegram_id=?", (user_id,))
            db.commit()

    async def mark_user_source_asked(self, user_id: int) -> None:
        async with self.lock:
            await asyncio.to_thread(self.mark_user_source_asked_sync, user_id)

    def user_source_was_asked_sync(self, user_id: int) -> bool:
        with closing(self.connect()) as db:
            row = db.execute("""SELECT source, source_asked FROM users
                WHERE telegram_id=?""", (user_id,)).fetchone()
            return bool(row and (row["source"] or row["source_asked"]))

    async def user_source_was_asked(self, user_id: int) -> bool:
        async with self.lock:
            return await asyncio.to_thread(self.user_source_was_asked_sync, user_id)

    def user_source_sync(self, user_id: int) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT source FROM users WHERE telegram_id=?", (user_id,)
            ).fetchone()
            return str(row["source"]) if row and row["source"] else None

    async def user_source(self, user_id: int) -> str | None:
        async with self.lock:
            return await asyncio.to_thread(self.user_source_sync, user_id)

    def close_accepted_question_sync(self, question_id: int, manager_id: int) -> bool:
        with closing(self.connect()) as db:
            cursor = db.execute("""UPDATE pending_questions SET status='resolved'
                WHERE id=? AND status='pending' AND accepted_by=?""",
                (question_id, manager_id))
            db.commit()
            return cursor.rowcount == 1

    async def close_accepted_question(self, question_id: int, manager_id: int) -> bool:
        async with self.lock:
            return await asyncio.to_thread(
                self.close_accepted_question_sync, question_id, manager_id
            )

def read_faq() -> list[dict[str, Any]]:
    entries = json.loads(FAQ_FILE.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("config/faq.json must contain a JSON array")
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not entry.get("question") or not entry.get("answer"):
            raise ValueError(f"FAQ entry {number} needs question and answer")
        if entry.get("category") not in {
            "delivery", "customs", "services", "company"
        }:
            raise ValueError(
                f"FAQ entry {number}: category must be delivery, customs, services, or company"
            )
        if not isinstance(entry.get("synonyms", []), list):
            raise ValueError(f"FAQ entry {number}: synonyms must be an array")
        for alias in entry.get("synonyms", []):
            if not isinstance(alias, str) or not 1 <= len(normalize(alias).split()) <= 2:
                raise ValueError(
                    f"FAQ entry {number}: each synonym must contain one or two keywords"
                )
    return entries


def read_dialog() -> dict[str, Any]:
    data = json.loads(DIALOG_FILE.read_text(encoding="utf-8"))
    required = {"calculate_trigger", "unknown_fallback",
                "active_request_message", "start_message", "faq_text_hint",
                "question_mode_required",
                "manager_request_prompt", "manager_request_sent", "manager_followup_sent",
                "manager_followup_failed", "attachment_forwarded", "order_sent",
                "attachment_added", "low_signal_message", "question_too_long_message",
                "llm_rate_limit_minute", "llm_rate_limit_daily"}
    if not isinstance(data, dict) or any(
        not isinstance(data.get(key), str) or not data[key].strip() for key in required
    ):
        raise ValueError("config/dialog.json must define calculate_trigger and the dialog messages")
    return data


def read_company() -> dict[str, str]:
    path = ROOT / "config" / "company.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    message = data.get("about_message") if isinstance(data, dict) else None
    if not isinstance(message, str) or not message.strip():
        raise ValueError("config/company.json must define a non-empty about_message")
    return {"about_message": message.strip()}


def faq_matches(text: str, faq: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = normalize(text)
    normalized = re.sub(r"\bсколько будет стоить\b|\bсколько стоит\b", "стоимость", normalized)
    text_tokens = normalized.split()

    def token_matches(query_token: str, keyword: str) -> bool:
        if query_token == keyword:
            return True
        return (len(query_token) >= 4 and len(keyword) >= 4
                and query_token[0] == keyword[0]
                and SequenceMatcher(None, query_token, keyword).ratio() >= 0.8)

    stopwords = {
        "а", "без", "бы", "вам", "вас", "в", "во", "вы", "где", "для",
        "до", "его", "ее", "если", "есть", "же", "за", "и", "из", "или",
        "им", "как", "какая", "какие", "какой", "когда", "ли", "мне", "мы",
        "на", "над", "нам", "наш", "наша", "не", "но", "о", "об", "от",
        "по", "под", "при", "про", "с", "со", "так", "то", "у", "что",
        "чем", "эта", "это", "этот", "я", "мой", "моя", "можно", "нужны",
        "нужен", "нужна", "работаете", "работает", "возите", "делаете",
        "сколько", "стоит", "быстрее", "только", "сможете", "ваш", "ваша",
    }

    question_words_by_entry = []
    for entry in faq:
        words = set()
        for clause in re.split(r"[?!.;]+", str(entry.get("question", ""))):
            words.update(word for word in normalize(clause).split()
                         if word not in stopwords)
        words.update(word for alias in entry.get("synonyms", [])
                     for word in normalize(str(alias)).split())
        question_words_by_entry.append(words)
    owners: dict[str, int] = {}
    all_keywords = set().union(*question_words_by_entry) if question_words_by_entry else set()
    for word in all_keywords:
        owners[word] = sum(
            any(token_matches(word, other) for other in entry_words)
            for entry_words in question_words_by_entry
        )

    def keyword_groups(entry: dict[str, Any]) -> list[list[str]]:
        groups = [normalize(str(alias)).split()
                  for alias in entry.get("synonyms", [])]
        for clause in re.split(r"[?!.;]+", str(entry.get("question", ""))):
            words = [word for word in normalize(clause).split() if word not in stopwords]
            if len(words) == 2 or (len(words) == 1 and owners.get(words[0]) == 1):
                groups.append(words)
        return groups

    scored_matches: list[tuple[int, dict[str, Any]]] = []
    for index, entry in enumerate(faq):
        matched_scores = [len(group) for group in keyword_groups(entry)
                          if len(group) in (1, 2) and all(
            any(token_matches(token, keyword) for token in text_tokens)
            for keyword in group
        )]
        if matched_scores:
            scored_matches.append((max(matched_scores), entry))
    if not scored_matches:
        return []
    best_score = max(score for score, _ in scored_matches)
    return [entry for score, entry in scored_matches if score == best_score]


def read_messages() -> dict[str, Any]:
    data = json.loads(MESSAGES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("config/messages.json must contain a JSON object")
    faq_followup = data.get("faq_followup")
    if not isinstance(faq_followup, str) or not faq_followup.strip():
        raise ValueError("config/messages.json needs a non-empty faq_followup message")
    manager_hud = data.get("manager_hud")
    if not isinstance(manager_hud, dict):
        raise ValueError("config/messages.json needs a manager_hud object")
    required_hud_messages = {
        "unauthorized", "welcome", "requests_button", "requests_description",
        "requests_empty", "requests_header", "request_item", "select_prompt",
        "invalid_selection", "request_card", "request_unavailable",
        "my_requests_button", "my_requests_empty", "my_requests_header",
        "close_request_button", "request_closed", "request_close_failed",
        "client_request_closed",
    }
    for key in required_hud_messages:
        if not isinstance(manager_hud.get(key), str) or not manager_hud[key].strip():
            raise ValueError(f"config/messages.json manager_hud.{key} must be a non-empty string")
    return {"manager_hud": manager_hud, "faq_followup": faq_followup.strip()}


def answer_for(text: str, faq: list[dict[str, Any]]) -> str | None:
    matches = faq_matches(text, faq)
    return str(matches[0]["answer"]) if matches else None


def deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[Store, logging.Logger]:
    return context.application.bot_data["store"], context.application.bot_data["logger"]


async def show_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.effective_message
    if user and message:
        await message.reply_text(f"Ваш Telegram ID: {user.id}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in ("manager_selecting_request", "manager_selecting_accepted",
                "manager_current_request"):
        context.user_data.pop(key, None)
    from guided_flow import start_flow
    await start_flow(update, context)


async def dispatch_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if not user or not message or not message.text:
        return
    manager_states = (
        "manager_selecting_request", "manager_selecting_accepted",
        "manager_current_request",
    )
    is_manager = user.id in context.application.bot_data["manager_map"]
    is_in_manager_hud = any(key in context.user_data for key in manager_states)
    manager_messages = context.application.bot_data["messages"]["manager_hud"]
    manager_buttons = {manager_messages["requests_button"],
                       manager_messages["my_requests_button"]}
    if is_manager and (is_in_manager_hud or message.text.strip() in manager_buttons):
        from manager_hud import manager_text
        await manager_text(update, context)
        return
    from guided_flow import handle_text
    await handle_text(update, context)


async def dispatch_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from guided_flow import handle_web_app_data
    await handle_web_app_data(update, context)


async def track_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    if message.text:
        summary = message.text
    elif message.contact:
        summary = "[shared Telegram contact]"
    elif message.caption:
        summary = message.caption
    else:
        summary = "[non-text message]"
    store, logger = deps(context)
    await store.touch_activity(user.id, user.username, summary)
    logger.debug("User activity telegram_id=%s username=%s", user.id, user.username)


async def post_init(application: Application) -> None:
    await application.bot_data["store"].initialize()


def main() -> None:
    load_env()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set BOT_TOKEN in .env (see .env.example).")
    manager_map = parse_manager_map(os.getenv("MANAGER_CHAT_IDS", "{}"))
    logger = make_logger()
    from bitrix_client import BitrixClient
    from llm_fallback import load_llm_config, load_knowledge
    try:
        bitrix_client = BitrixClient.from_env()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    llm_config = load_llm_config()
    knowledge = load_knowledge()
    if not manager_map:
        logger.warning("No manager chat IDs configured; submitted requests will be saved but cannot be sent directly.")
    app = (Application.builder().token(token).concurrent_updates(16)
           .post_init(post_init).build())
    app.bot_data.update(store=Store(), logger=logger, faq=read_faq(), dialog=read_dialog(),
                        manager_map=manager_map, messages=read_messages(),
                        company=read_company(),
                        bitrix_client=bitrix_client,
                        llm_config=llm_config, knowledge=knowledge,
                        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip())
    if bitrix_client:
        logger.info("Bitrix24 lead sync enabled")
    else:
        logger.info("Bitrix24 lead sync disabled; BITRIX_WEBHOOK_URL is not configured")
    if llm_config["enabled"] and not app.bot_data["openai_api_key"]:
        logger.warning("LLM fallback enabled but OPENAI_API_KEY is not configured")
    elif llm_config["enabled"]:
        logger.info("LLM fallback enabled; model=%s", llm_config["model"])
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", show_id))
    from manager_hud import manager_command
    app.add_handler(CommandHandler("manager", manager_command))
    from guided_flow import handle_contact, handle_manager_attachment
    app.add_handler(MessageHandler(filters.CONTACT, handle_contact))
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.Document.ALL, handle_manager_attachment
    ))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, dispatch_web_app_data))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, dispatch_text))
    app.add_handler(MessageHandler(filters.ALL, track_activity), group=1)
    logger.info("Starting bot; FAQ entries=%d manager chats=%d",
                len(app.bot_data["faq"]), len(manager_map))
    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except InvalidToken:
        logger.error("Telegram rejected BOT_TOKEN; secret omitted from this log.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
