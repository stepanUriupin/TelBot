import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
import bot
from manager_hud import ACCEPT_REQUEST, manager_command, manager_text
from guided_flow import handle_text, start_flow


class ManagerHudTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        temp_path = Path(self.temp_dir.name)
        self.original_paths = bot.DATA, bot.DB_FILE, bot.JSON_FILE
        bot.DATA = temp_path
        bot.DB_FILE = temp_path / "test.sqlite3"
        bot.JSON_FILE = temp_path / "export.json"
        self.store = bot.Store()
        self.manager_id = 1990706617
        self.messages = bot.read_messages()
        self.context = SimpleNamespace(
            application=SimpleNamespace(bot_data={
                "store": self.store,
                "messages": self.messages,
                "dialog": bot.read_dialog(),
                "faq": bot.read_faq(),
                "manager_map": {self.manager_id: "@manager"},
            }),
            user_data={},
            bot=SimpleNamespace(send_message=AsyncMock()),
        )

    def tearDown(self):
        bot.DATA, bot.DB_FILE, bot.JSON_FILE = self.original_paths
        self.temp_dir.cleanup()

    def update(self, user_id, text):
        message = SimpleNamespace(text=text, reply_text=AsyncMock())
        user = SimpleNamespace(id=user_id)
        return SimpleNamespace(effective_user=user, effective_message=message), message

    async def test_manager_can_use_client_start_menu_buttons(self):
        await self.store.initialize()
        self.context.user_data["guided"] = {"stage": "main"}
        update, message = self.update(self.manager_id, "Рассчитать доставку")

        await bot.dispatch_text(update, self.context)

        self.assertEqual(self.context.user_data["guided"]["stage"], "shipment_response")
        self.assertIn("откуда и куда", message.reply_text.await_args.args[0])

    async def test_exact_tz_phrase_starts_calculation(self):
        await self.store.initialize()
        update, message = self.update(12, "Добрый день! Хочу получить бесплатный расчёт доставки")
        await handle_text(update, self.context)
        self.assertEqual(self.context.user_data["guided"]["stage"], "shipment_response")
        self.assertIn("вес и объём", message.reply_text.await_args.args[0])

    async def test_start_keyboard_has_no_faq_navigation_button(self):
        update, message = self.update(12, "/start")
        await start_flow(update, self.context)
        keyboard = message.reply_text.await_args.kwargs["reply_markup"].keyboard
        labels = [button.text for row in keyboard for button in row]
        self.assertIn("Рассчитать доставку", labels)
        self.assertNotIn("Ответы на вопросы", labels)

    async def test_old_faq_menu_button_only_explains_free_text(self):
        await self.store.initialize()
        update, message = self.update(12, "Ответы на вопросы")
        await handle_text(update, self.context)
        self.assertIn("Задайте вопрос сообщением", message.reply_text.await_args.args[0])
        keyboard = message.reply_text.await_args.kwargs["reply_markup"].keyboard
        labels = [button.text for row in keyboard for button in row]
        self.assertNotIn("Ответы на вопросы", labels)

    async def test_accepted_request_keeps_faq_and_blocks_new_lead_until_closed(self):
        await self.store.initialize()
        request_id = await self.store.add_pending_question(
            12, "customer", "Customer Name", "Заявка на расчёт"
        )
        state, _ = await self.store.claim_question(request_id, self.manager_id)
        self.assertEqual(state, "claimed")

        update, faq_message = self.update(12, "Из каких стран доставляете?")
        await handle_text(update, self.context)
        self.assertIn("Наши основные направления", faq_message.reply_text.await_args.args[0])

        update, blocked_message = self.update(12, "Рассчитать доставку")
        await handle_text(update, self.context)
        self.assertIn("уже принята менеджером", blocked_message.reply_text.await_args.args[0])

        update, _ = self.update(self.manager_id, "Мои заявки")
        await manager_text(update, self.context)
        self.assertEqual(self.context.user_data["manager_selecting_accepted"]["1"], request_id)
        update, _ = self.update(self.manager_id, "1")
        await manager_text(update, self.context)
        update, close_message = self.update(
            self.manager_id, self.messages["manager_hud"]["close_request_button"]
        )
        await manager_text(update, self.context)
        self.assertIn("закрыта", close_message.reply_text.await_args.args[0])
        self.assertFalse(await self.store.has_accepted_case(12))

        update, reopened_message = self.update(12, "Рассчитать доставку")
        await handle_text(update, self.context)
        self.assertEqual(self.context.user_data["guided"]["stage"], "shipment_response")
        self.assertIn("откуда и куда", reopened_message.reply_text.await_args.args[0])

    async def test_faq_answers_known_fragment_and_logs_unknown_fragment(self):
        await self.store.initialize()
        text = "Из каких стран доставляете? Что случится с Луной?"
        update, message = self.update(12, text)
        await handle_text(update, self.context)
        response = message.reply_text.await_args.args[0]
        self.assertIn("Наши основные направления", response)
        self.assertIn(self.context.application.bot_data["dialog"]["unknown_fallback"], response)
        with closing(self.store.connect()) as db:
            rows = db.execute("SELECT original_text FROM unmatched_questions").fetchall()
        self.assertEqual([row["original_text"] for row in rows],
                         ["Что случится с Луной?"])

    async def test_non_manager_gets_configured_denial(self):
        update, message = self.update(12, "/manager")
        await manager_command(update, self.context)
        message.reply_text.assert_awaited_once_with(
            self.messages["manager_hud"]["unauthorized"]
        )

    async def test_manager_cannot_send_free_form_client_messages(self):
        await self.store.initialize()
        request_id = await self.store.add_pending_question(
            42, "customer", "Customer Name", "Где мой заказ?"
        )

        update, welcome_message = self.update(self.manager_id, "/manager")
        await manager_command(update, self.context)
        welcome_message.reply_text.assert_awaited_once()

        update, list_message = self.update(self.manager_id, "Проверить запросы")
        await manager_text(update, self.context)
        list_message.reply_text.assert_awaited_once()
        self.assertEqual(self.context.user_data["manager_selecting_request"]["1"], request_id)

        update, selection_message = self.update(self.manager_id, "1")
        await manager_text(update, self.context)
        self.assertIn("Карточка заявки", selection_message.reply_text.await_args.args[0])
        keyboard = selection_message.reply_text.await_args.kwargs["reply_markup"].keyboard
        labels = [button.text for row in keyboard for button in row]
        self.assertIn(ACCEPT_REQUEST, labels)
        self.assertNotIn("Ответить клиенту", labels)

        update, reply_message = self.update(self.manager_id, "Ваш заказ уже отправлен.")
        await manager_text(update, self.context)
        self.context.bot.send_message.assert_not_awaited()
        self.assertEqual(len(await self.store.pending_questions()), 1)
        reply_message.reply_text.assert_awaited_once()

    async def test_manager_acceptance_notifies_client_and_claims_request(self):
        await self.store.initialize()
        request_id = await self.store.add_pending_question(
            42, "customer", "Customer Name", "Заявка на расчёт"
        )
        update, _ = self.update(self.manager_id, "/manager")
        await manager_command(update, self.context)
        update, _ = self.update(self.manager_id, "Проверить запросы")
        await manager_text(update, self.context)
        update, _ = self.update(self.manager_id, "1")
        await manager_text(update, self.context)

        update, accepted_message = self.update(self.manager_id, ACCEPT_REQUEST)
        await manager_text(update, self.context)

        self.context.bot.send_message.assert_awaited_once_with(
            chat_id=42,
            text=("Вашу заявку принял в работу менеджер @manager. "
                  "Он изучит предоставленные данные и свяжется с вами с ответом в ближайшее время."),
        )
        self.assertEqual((await self.store.get_pending_question(request_id))["accepted_by"], self.manager_id)
        self.assertIn("Клиент получил уведомление", accepted_message.reply_text.await_args.args[0])

if __name__ == "__main__":
    unittest.main()
