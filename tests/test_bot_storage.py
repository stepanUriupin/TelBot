import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
import bot


class FakeUser:
    id = 74001234
    username = "test_user"
    first_name = "Test"


class BotStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.temp_path = Path(self.temp_dir.name)
        self.original_paths = bot.DATA, bot.DB_FILE, bot.JSON_FILE
        bot.DATA = self.temp_path
        bot.DB_FILE = self.temp_path / "test.sqlite3"
        bot.JSON_FILE = self.temp_path / "export.json"
        self.store = bot.Store()

    def tearDown(self):
        bot.DATA, bot.DB_FILE, bot.JSON_FILE = self.original_paths
        self.temp_dir.cleanup()


    async def test_start_activity_registration_and_json_export(self):
        await self.store.initialize()
        first, first_time = await self.store.claim_first_start(FakeUser.id, FakeUser.username)
        second, second_time = await self.store.claim_first_start(FakeUser.id, FakeUser.username)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(first_time, second_time)

        await self.store.touch_activity(
            FakeUser.id, FakeUser.username, "последнее тестовое сообщение"
        )
        await self.store.register(FakeUser(), "+79990000000")
        await self.store.record(FakeUser.id, "in", "последнее тестовое сообщение")
        await self.store.initialize()  # Startup performs the documented forced export.

        with closing(sqlite3.connect(bot.DB_FILE)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(users)")]
            user = db.execute(
                "SELECT telegram_id, phone, username, source, source_asked FROM users"
            ).fetchone()
        self.assertEqual(columns, ["telegram_id", "phone", "username", "source", "source_asked"])
        self.assertEqual(user, (FakeUser.id, "+79990000000", FakeUser.username, None, 0))

        export = json.loads(bot.JSON_FILE.read_text(encoding="utf-8"))
        activity = export["activity"][0]
        self.assertEqual(activity["first_started_at"], first_time)
        self.assertEqual(activity["last_message"], "последнее тестовое сообщение")
        self.assertEqual(activity["username"], FakeUser.username)
        self.assertEqual(export["users"][0]["telegram_id"], FakeUser.id)

    async def test_migrates_previous_users_table(self):
        legacy_db = self.temp_path / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_db)) as db:
            db.execute("""CREATE TABLE users (
                telegram_id INTEGER PRIMARY KEY, phone TEXT NOT NULL, username TEXT,
                first_name TEXT, registered_at TEXT NOT NULL, last_seen TEXT NOT NULL)""")
            db.execute("""CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, telegram_id INTEGER NOT NULL,
                direction TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
                FOREIGN KEY(telegram_id) REFERENCES users(telegram_id))""")
            db.execute("""CREATE TABLE start_visitors (
                telegram_id INTEGER PRIMARY KEY, first_started_at TEXT NOT NULL)""")
            db.execute(
                "INSERT INTO users VALUES (?, ?, ?, ?, ?, ?)",
                (9, "+70000000000", "legacy", "Legacy",
                 "2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00"),
            )
            db.execute(
                "INSERT INTO start_visitors VALUES (?, ?)",
                (9, "2026-01-01T00:00:00+00:00"),
            )
            db.commit()

        bot.DB_FILE = legacy_db
        bot.JSON_FILE = self.temp_path / "legacy.json"
        await bot.Store().initialize()

        with closing(sqlite3.connect(legacy_db)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(users)")]
            user = db.execute(
                "SELECT telegram_id, phone, username, source, source_asked FROM users"
            ).fetchone()
        self.assertEqual(columns, ["telegram_id", "phone", "username", "source", "source_asked"])
        self.assertEqual(user, (9, "+70000000000", "legacy", None, 0))

    async def test_optional_source_is_saved_on_user_record(self):
        await self.store.initialize()
        await self.store.register(FakeUser(), "+79990000000")
        self.assertFalse(await self.store.user_source_was_asked(FakeUser.id))

        await self.store.set_user_source(FakeUser.id, "Рекомендация")

        self.assertTrue(await self.store.user_source_was_asked(FakeUser.id))
        with closing(self.store.connect()) as db:
            source = db.execute(
                "SELECT source FROM users WHERE telegram_id=?", (FakeUser.id,)
            ).fetchone()[0]
        self.assertEqual(source, "Рекомендация")

        await self.store.mark_user_source_asked(FakeUser.id)
        self.assertTrue(await self.store.user_source_was_asked(FakeUser.id))

    def test_manager_map_keeps_usernames_attached_to_ids(self):
        managers = bot.parse_manager_map('{"1990706617":"@fevyral"}')
        self.assertEqual(managers, {1990706617: "@fevyral"})

    async def test_pending_questions_can_be_listed_and_resolved(self):
        await self.store.initialize()
        request_id = await self.store.add_pending_question(
            42, "customer", "Customer Name", "Где мой заказ?"
        )

        requests = await self.store.pending_questions()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["id"], request_id)
        self.assertEqual(requests[0]["question"], "Где мой заказ?")
        self.assertEqual(
            await self.store.get_pending_question(request_id),
            {"id": request_id, "telegram_id": 42, "username": "customer",
             "display_name": "Customer Name", "question": "Где мой заказ?",
             "accepted_by": None, "accepted_at": None},
        )

        self.assertTrue(await self.store.resolve_question(request_id))
        self.assertFalse(await self.store.resolve_question(request_id))
        self.assertEqual(await self.store.pending_questions(), [])

    async def test_unmatched_questions_are_saved_separately(self):
        await self.store.initialize()
        await self.store.log_unmatched(FakeUser.id, 17, "Редкий вопрос?", "редкий вопрос")
        with closing(self.store.connect()) as db:
            row = db.execute("SELECT * FROM unmatched_questions").fetchone()
        self.assertEqual(row["telegram_id"], FakeUser.id)
        self.assertEqual(row["case_id"], 17)
        self.assertEqual(row["normalized_text"], "редкий вопрос")

    async def test_manager_accepted_case_is_detected(self):
        await self.store.initialize()
        request_id = await self.store.add_pending_question(
            FakeUser.id, FakeUser.username, "Test", "Тестовая заявка"
        )
        state, _ = await self.store.claim_question(request_id, 9001)
        self.assertEqual(state, "claimed")
        self.assertTrue(await self.store.has_accepted_case(FakeUser.id))

    def test_faq_router_returns_multiple_intents(self):
        entries = [
            {"question": "Есть доставка?", "answer": "Доставка", "synonyms": []},
            {"question": "Есть страховка?", "answer": "Страховка", "synonyms": []},
        ]
        self.assertEqual(len(bot.faq_matches("Есть доставка и есть страховка?", entries)), 2)

    def test_faq_router_matches_short_keywords_and_handles_typos(self):
        faq = bot.read_faq()
        delivery = bot.faq_matches("Сколько стоит доставка?", faq)
        insurance = bot.faq_matches("Сколько стоит страховак груза?", faq)
        self.assertEqual(len(delivery), 1)
        self.assertIn("минимум по весу", delivery[0]["question"])
        self.assertEqual(len(insurance), 1)
        self.assertIn("застраховать груз", insurance[0]["synonyms"])
        self.assertEqual(bot.faq_matches("Сколько стоит?", faq), [])

    def test_two_keyword_alias_beats_overlapping_single_keyword(self):
        faq = bot.read_faq()
        matches = bot.faq_matches("Агенты Китай", faq)
        self.assertEqual(len(matches), 1)
        self.assertIn("агенты китай", matches[0]["synonyms"])

    def test_faq_synonyms_are_one_or_two_keywords(self):
        faq = bot.read_faq()
        for entry in faq:
            for alias in entry["synonyms"]:
                self.assertIn(len(bot.normalize(alias).split()), (1, 2))
                self.assertEqual(bot.faq_matches(alias, faq), [entry])

    def test_messages_config_has_manager_hud_copy(self):
        messages = bot.read_messages()
        self.assertIn("requests_button", messages["manager_hud"])

    def test_faq_matches_case_and_punctuation_variants(self):
        faq = [{
            "question": "где мой заказ",
            "answer": "Нашли",
            "synonyms": ["статус заказа"],
        }]
        self.assertEqual(bot.answer_for("ГДЕ мой заказ?!", faq), "Нашли")
        self.assertEqual(bot.answer_for("какой статус заказа", faq), "Нашли")
        self.assertIsNone(bot.answer_for("другой вопрос", faq))

    def test_faq_config_has_no_button_labels_or_section_prompts(self):
        faq = bot.read_faq()
        self.assertTrue(all("button" not in entry for entry in faq))
        self.assertTrue(all("выберите нужный раздел меню" not in entry["answer"].casefold()
                            for entry in faq))


if __name__ == "__main__":
    unittest.main()
