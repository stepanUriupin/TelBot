from __future__ import annotations

from difflib import get_close_matches
from typing import Any

from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import ContextTypes

MAIN = "Главное меню"
CALCULATE = "Рассчитать доставку"
ABOUT = "О компании"
MAKE_REQUEST = "Оформить заявку"
ASK_QUESTION = "Задать вопрос"
MANAGER = "Вызвать менеджера"
BACK = "Назад"
SKIP = "Пока не знаю"
SEND = "Отправить менеджеру"
EDIT = "Изменить заявку"

def _keyboard(context: ContextTypes.DEFAULT_TYPE, rows: list[list[str]] | None = None,
              *, contact: bool = False) -> ReplyKeyboardMarkup:
    stage = context.user_data.get("guided", {}).get("stage")
    controls = [[MANAGER]] if stage == "main" else [[MANAGER, MAIN]]
    keyboard_rows = list(rows or []) + controls
    if contact:
        keyboard_rows.insert(0, [KeyboardButton(
            "Поделиться своим номером", request_contact=True
        )])
    return ReplyKeyboardMarkup(keyboard_rows, resize_keyboard=True, one_time_keyboard=False)


def _main_keyboard() -> list[list[str]]:
    return [[CALCULATE], [ABOUT]]


def _about_keyboard() -> list[list[str]]:
    return [[MAKE_REQUEST], [ASK_QUESTION]]


def _question_keyboard() -> list[list[str]]:
    return [[MAKE_REQUEST]]


def _order_keyboard(stage: str) -> list[list[str]]:
    if stage == "order_review":
        return [["Подтвердить заявку"], ["Изменить маршрут", "Изменить груз"],
                ["Изменить дополнительные сведения"]]
    if stage == "final_review":
        return [[SEND], [EDIT]]
    return [[SKIP]]


def _user(update: Update) -> Any:
    return update.effective_user


def _message(update: Update) -> Any:
    return update.effective_message


def _new_order() -> dict[str, Any]:
    return {"mode": "order", "route": "", "cargo": "", "details": "",
            "contact_method": "", "phone": "", "stage": "route"}


def _format_summary(user: Any, draft: dict[str, Any]) -> str:
    lines = ["Проверьте заявку:"]
    if draft.get("mode") == "manager":
        lines.append(f"Запрос менеджеру: {draft.get('request', 'Связаться с клиентом')}")
    else:
        lines.extend([
            f"Маршрут: {draft.get('route') or 'не указан'}",
            f"Груз и параметры: {draft.get('cargo') or 'не указаны'}",
            f"Дополнительные сведения: {draft.get('details') or 'не указаны'}",
        ])
    if draft.get("contact_method"):
        lines.append(f"Связаться: {draft['contact_method']}")
    if draft.get("phone"):
        lines.append(f"Телефон: {draft['phone']}")
    lines.append(f"Telegram: @{user.username}" if user.username else f"Telegram ID: {user.id}")
    return "\n".join(lines)


async def start_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    if not user or not message:
        return
    context.user_data.pop("guided", None)
    context.user_data["guided"] = {"stage": "main"}
    await message.reply_text(
        context.application.bot_data["dialog"]["start_message"],
        reply_markup=_keyboard(context, _main_keyboard()),
    )


async def _begin_order(message: Any, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["guided"] = _new_order()
    context.user_data["guided"]["stage"] = "shipment_response"
    await message.reply_text(
        context.application.bot_data["dialog"]["shipment_prompt"],
        reply_markup=_keyboard(context, [[SKIP]]),
    )


async def _ask_next(message: Any, context: ContextTypes.DEFAULT_TYPE,
                    draft: dict[str, Any]) -> None:
    stage = draft["stage"]
    prompts = {
        "route": "Укажите город отправления и город доставки. Если маршрут пока неизвестен, выберите «Пока не знаю».",
        "cargo": "Укажите описание груза и известные параметры: вес, объём, количество мест и размеры. Можно приблизительно.",
        "details": "Если известно, добавьте дату готовности, вид перевозки, условия забора или нужные услуги. Если пока нечего добавить, выберите «Пока не знаю».",
    }
    await message.reply_text(prompts[stage], reply_markup=_keyboard(context, [[SKIP]]))


async def _show_order_review(message: Any, context: ContextTypes.DEFAULT_TYPE,
                             user: Any, draft: dict[str, Any]) -> None:
    draft["stage"] = "order_review"
    rows = ([["Подтвердить заявку"], ["Изменить запрос"]]
            if draft.get("mode") == "manager" else _order_keyboard("order_review"))
    await message.reply_text(_format_summary(user, draft),
                             reply_markup=_keyboard(context, rows))


async def _ask_contact_method(message: Any, context: ContextTypes.DEFAULT_TYPE,
                              draft: dict[str, Any]) -> None:
    draft["stage"] = "contact_method"
    await message.reply_text(
        "Как менеджеру удобнее с вами связаться?",
        reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]),
    )


async def _ask_phone(message: Any, context: ContextTypes.DEFAULT_TYPE,
                     draft: dict[str, Any]) -> None:
    draft["stage"] = "phone"
    await message.reply_text(
        "Поделитесь своим номером кнопкой ниже. Регистрация произойдёт при отправке заявки менеджеру.",
        reply_markup=_keyboard(context, contact=True),
    )


async def _final_review(message: Any, context: ContextTypes.DEFAULT_TYPE,
                        user: Any, draft: dict[str, Any]) -> None:
    draft["stage"] = "final_review"
    await message.reply_text(
        _format_summary(user, draft) + "\n\nПосле отправки заявка поступит менеджеру.",
        reply_markup=_keyboard(context, _order_keyboard("final_review")),
    )


async def _send_lead(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     draft: dict[str, Any]) -> None:
    user, message = _user(update), _message(update)
    if not user or not message:
        return
    card = _format_summary(user, draft)
    store = context.application.bot_data["store"]
    request_id = await store.create_lead(user, draft["phone"], card)
    logger = context.application.bot_data["logger"]
    delivered = False
    notification = (
        f"Новая заявка №{request_id}\n{card}\n\n"
        "Откройте /manager и нажмите «Проверить запросы»."
    )
    for manager_id, manager_username in context.application.bot_data["manager_map"].items():
        try:
            await context.bot.send_message(chat_id=manager_id, text=notification)
            delivered = True
        except Exception:
            logger.exception("Could not notify manager username=%s chat_id=%s",
                             manager_username, manager_id)
    source_was_asked = await store.user_source_was_asked(user.id)
    if source_was_asked:
        context.user_data["guided"] = {"stage": "main"}
        confirmation = ("Спасибо! Передал заявку менеджеру. Регистрация завершена."
                        if delivered else
                        "Заявка сохранена в очереди, но уведомить менеджера пока не удалось.")
        await message.reply_text(
            confirmation, reply_markup=_keyboard(context, _main_keyboard())
        )
        return

    context.user_data["guided"] = {"stage": "source", "lead_id": request_id}
    if delivered:
        confirmation = "Спасибо! Передал заявку менеджеру. Регистрация завершена."
    else:
        confirmation = "Заявка сохранена в очереди, но уведомить менеджера пока не удалось."
    await message.reply_text(
        confirmation + "\n\nНеобязательный вопрос: откуда вы узнали о нашей компании?",
        reply_markup=_keyboard(context, [["По рекомендации", "Поиск в интернете"],
                                       ["Социальные сети", "Чат или канал"],
                                       ["Другое", "Пропустить"]]),
    )


async def handle_contact(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    draft = context.user_data.get("guided")
    contact = message.contact if message else None
    if not user or not message or not draft or draft.get("stage") != "phone":
        if message:
            await message.reply_text("Нажмите /start, чтобы открыть меню.")
        return
    if not contact or contact.user_id != user.id:
        await message.reply_text(
            "Нужен ваш собственный номер. Используйте кнопку «Поделиться своим номером».",
            reply_markup=_keyboard(context, contact=True),
        )
        return
    draft["phone"] = contact.phone_number
    await _final_review(message, context, user, draft)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    if not user or not message or not message.text:
        return
    text = message.text.strip()
    draft = context.user_data.get("guided", {})
    stage = draft.get("stage", "main")

    from bot import faq_matches, normalize
    trigger = context.application.bot_data["dialog"]["calculate_trigger"]
    has_active_request = await context.application.bot_data["store"].has_accepted_case(user.id)
    if normalize(text) == normalize(trigger):
        if has_active_request:
            await message.reply_text(
                context.application.bot_data["dialog"]["active_request_message"],
                reply_markup=_keyboard(context, _main_keyboard()),
            )
        else:
            await _begin_order(message, context)
        return

    if stage == "fuzzy_confirm" and text in {MANAGER, MAIN}:
        draft["stage"] = draft.pop("return_stage", "main")
        stage = draft["stage"]
    elif stage == "fuzzy_confirm":
        previous_stage = draft.pop("return_stage", "main")
        suggested = draft.pop("pending_action", "")
        if text in {"Да, верно", "Да"}:
            draft["stage"] = previous_stage
            text = suggested
            stage = previous_stage
        elif text in {"Нет, выбрать кнопкой", "Нет"}:
            draft["stage"] = previous_stage
            await message.reply_text("Выберите действие кнопкой:",
                                     reply_markup=_keyboard(context, _main_keyboard()))
            return
        else:
            await message.reply_text("Подтвердите предложенный вариант кнопкой.",
                                     reply_markup=_keyboard(context, [["Да, верно"], ["Нет, выбрать кнопкой"]]))
            return

    if text == MANAGER:
        if draft.get("mode") == "order":
            draft["details"] = (draft.get("details", "") + "\nКлиент попросил связаться с менеджером.").strip()
            await _show_order_review(message, context, user, draft)
        else:
            context.user_data["guided"] = {
                "mode": "manager", "request": "", "contact_method": "",
                "phone": "", "stage": "manager_request",
            }
            await message.reply_text(
                "Коротко напишите, что нужно передать менеджеру.",
                reply_markup=_keyboard(context),
            )
        return
    if text == MAIN:
        context.user_data["guided"] = {"stage": "main"}
        await message.reply_text(context.application.bot_data["dialog"]["start_message"],
                                 reply_markup=_keyboard(context, _main_keyboard()))
        return
    if text == BACK:
        context.user_data["guided"] = {"stage": "main"}
        await message.reply_text(context.application.bot_data["dialog"]["start_message"],
                                 reply_markup=_keyboard(context, _main_keyboard()))
        return
    if text == ABOUT:
        context.user_data["guided"] = {"stage": "about_company"}
        about_message = context.application.bot_data["company"]["about_message"]
        await message.reply_text(
            about_message,
            reply_markup=_keyboard(context, _about_keyboard()),
        )
        return
    if text == ASK_QUESTION:
        context.user_data["guided"] = {"stage": "faq"}
        await message.reply_text(
            context.application.bot_data["dialog"]["faq_text_hint"],
            reply_markup=_keyboard(context, _question_keyboard()),
        )
        return
    if text in {CALCULATE, MAKE_REQUEST}:
        if has_active_request:
            await message.reply_text(
                context.application.bot_data["dialog"]["active_request_message"],
                reply_markup=_keyboard(context, _main_keyboard()),
            )
        else:
            await _begin_order(message, context)
        return
    if has_active_request or stage == "faq":
        import re
        parts = [part.strip() for part in re.split(r"[,;\n]+|(?<=[.!?])\s+", text)
                 if part.strip()]
        answers: list[str] = []
        unmatched: list[str] = []
        for part in parts:
            matches = faq_matches(part, context.application.bot_data.get("faq", []))
            if matches:
                for entry in matches:
                    answer = str(entry["answer"])
                    if answer not in answers:
                        answers.append(answer)
            else:
                unmatched.append(part)
        if answers or unmatched:
            store = context.application.bot_data["store"]
            case_id = await store.open_case_id(user.id)
            unmatched_ids = []
            for question in unmatched:
                question_id = await store.log_unmatched(
                    user.id, case_id, question, normalize(question)
                )
                unmatched_ids.append(question_id)
            response_parts = answers[:]
            if unmatched:
                llm_config = context.application.bot_data["llm_config"]
                api_key = context.application.bot_data["openai_api_key"]
                if llm_config["enabled"] and api_key:
                    from llm_fallback import LLMAPIError, answer_question
                    try:
                        llm_result = await answer_question(
                            api_key=api_key,
                            config=llm_config,
                            knowledge=context.application.bot_data["knowledge"],
                            faq=context.application.bot_data.get("faq", []),
                            question="\n".join(unmatched),
                        )
                        llm_answer = llm_result.answer
                        status = llm_result.status
                        diagnostics = llm_result.diagnostics
                    except LLMAPIError as exc:
                        context.application.bot_data["logger"].warning(
                            "LLM API request failed; status=%s",
                            exc.diagnostics.get("http_status", "connection_error"),
                        )
                        llm_answer, status = None, "api_error"
                        diagnostics = exc.diagnostics
                    except Exception as exc:
                        context.application.bot_data["logger"].warning(
                            "LLM request failed (%s)", type(exc).__name__
                        )
                        llm_answer, status = None, "internal_error"
                        diagnostics = {"exception_type": type(exc).__name__}
                    for question_id in unmatched_ids:
                        await store.update_unmatched_result(
                            question_id, status, llm_answer, diagnostics
                        )
                    if llm_answer:
                        response_parts.append(llm_answer)
                    else:
                        response_parts.append(
                            context.application.bot_data["dialog"]["unknown_fallback"]
                        )
                else:
                    for question_id in unmatched_ids:
                        await store.update_unmatched_result(question_id, "disabled", None)
                    response_parts.append(
                        context.application.bot_data["dialog"]["unknown_fallback"]
                    )
            await message.reply_text("\n\n".join(response_parts),
                                     reply_markup=_keyboard(context, _question_keyboard()))
            return

    candidates: list[str] = []
    if stage == "main":
        candidates = [CALCULATE, ABOUT]
    suggestion = get_close_matches(text, candidates, n=1, cutoff=0.78)
    if suggestion and suggestion[0].casefold() != text.casefold():
        draft["return_stage"] = stage
        draft["pending_action"] = suggestion[0]
        draft["stage"] = "fuzzy_confirm"
        await message.reply_text(
            f"Похоже, вы выбрали «{suggestion[0]}». Верно?",
            reply_markup=_keyboard(context, [["Да, верно"], ["Нет, выбрать кнопкой"]]),
        )
        return

    if stage == "shipment_response":
        if text.casefold() != SKIP.casefold():
            if len(text) > 2000:
                await message.reply_text("Сократите ответ до 2000 символов, пожалуйста.",
                                         reply_markup=_keyboard(context, [[SKIP]]))
                return
            draft["details"] = "Данные для расчёта: " + text
        draft["stage"] = "order_review"
        await _show_order_review(message, context, user, draft)
        return

    if stage in {"route", "cargo", "details"}:
        field = stage
        if text.casefold() != SKIP.casefold():
            if len(text) > 1000:
                await message.reply_text("Сократите ответ до 1000 символов, пожалуйста.",
                                         reply_markup=_keyboard(context, [[SKIP]]))
                return
            # Preserve the client's wording and confirm it on the review screen.
            draft[field] = text
        draft["stage"] = {"route": "cargo", "cargo": "details", "details": "order_review"}[stage]
        if draft["stage"] == "order_review":
            await _show_order_review(message, context, user, draft)
        else:
            await _ask_next(message, context, draft)
        return

    if stage == "source":
        source_values = {
            "По рекомендации": "Рекомендация",
            "Поиск в интернете": "Поиск в интернете",
            "Социальные сети": "Социальные сети",
            "Чат или канал": "Чат или канал",
        }
        if text == "Пропустить":
            await context.application.bot_data["store"].mark_user_source_asked(user.id)
            context.user_data["guided"] = {"stage": "main"}
            await message.reply_text("Хорошо. Если понадобится помощь, выберите пункт меню.",
                                     reply_markup=_keyboard(context, _main_keyboard()))
            return
        if text == "Другое":
            draft["stage"] = "source_other"
            await message.reply_text("Напишите, пожалуйста, откуда узнали о компании. Это необязательно.",
                                     reply_markup=_keyboard(context, [["Пропустить"]]))
            return
        source = source_values.get(text)
        if source:
            await context.application.bot_data["store"].set_user_source(user.id, source)
            context.user_data["guided"] = {"stage": "main"}
            await message.reply_text("Спасибо, учёл ваш ответ.",
                                     reply_markup=_keyboard(context, _main_keyboard()))
            return
        await message.reply_text("Выберите вариант кнопкой или нажмите «Пропустить».",
                                 reply_markup=_keyboard(context, [["По рекомендации", "Поиск в интернете"],
                                                                ["Социальные сети", "Чат или канал"],
                                                                ["Другое", "Пропустить"]]))
        return

    if stage == "source_other":
        if text == "Пропустить":
            await context.application.bot_data["store"].mark_user_source_asked(user.id)
            context.user_data["guided"] = {"stage": "main"}
            await message.reply_text("Хорошо. Если понадобится помощь, выберите пункт меню.",
                                     reply_markup=_keyboard(context, _main_keyboard()))
            return
        if len(text) > 200:
            await message.reply_text("Сократите ответ до 200 символов или нажмите «Пропустить».",
                                     reply_markup=_keyboard(context, [["Пропустить"]]))
            return
        await context.application.bot_data["store"].set_user_source(user.id, text)
        context.user_data["guided"] = {"stage": "main"}
        await message.reply_text("Спасибо, учёл ваш ответ.",
                                 reply_markup=_keyboard(context, _main_keyboard()))
        return

    if stage == "manager_request":
        if not text:
            await message.reply_text("Напишите коротко, что передать менеджеру.",
                                     reply_markup=_keyboard(context))
            return
        if len(text) > 1000:
            await message.reply_text("Сократите сообщение до 1000 символов, пожалуйста.",
                                     reply_markup=_keyboard(context))
            return
        draft["request"] = text
        await _show_order_review(message, context, user, draft)
        return

    if stage == "order_review":
        if draft.get("mode") == "manager" and text == "Изменить запрос":
            draft["stage"] = "manager_request"
            await message.reply_text("Напишите запрос менеджеру заново.",
                                     reply_markup=_keyboard(context))
            return
        edit_fields = {
            "Изменить маршрут": ("route", "Укажите маршрут заново."),
            "Изменить груз": ("cargo", "Укажите груз и параметры заново."),
            "Изменить дополнительные сведения": ("details", "Укажите дополнительные сведения заново."),
        }
        if text in {"Подтвердить заявку", SEND}:
            await _ask_contact_method(message, context, draft)
        elif text in edit_fields:
            field, prompt = edit_fields[text]
            draft["stage"] = field
            await message.reply_text(prompt, reply_markup=_keyboard(context, [[SKIP]]))
        else:
            await _show_order_review(message, context, user, draft)
        return

    if stage == "contact_method":
        if text not in {"Telegram", "Звонок", "WhatsApp"}:
            await message.reply_text("Выберите способ связи кнопкой.",
                                     reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]))
            return
        draft["contact_method"] = text
        await _ask_phone(message, context, draft)
        return

    if stage == "final_review":
        if text == SEND:
            await _send_lead(update, context, draft)
        elif text == EDIT:
            await _show_order_review(message, context, user, draft)
        else:
            await _final_review(message, context, user, draft)
        return

    if not stage or stage == "main":
        await message.reply_text(
            context.application.bot_data["dialog"]["start_message"],
            reply_markup=_keyboard(context, _main_keyboard()),
        )
        return
    await message.reply_text(
        "Используйте кнопки на клавиатуре, чтобы продолжить, или вызовите менеджера.",
        reply_markup=_keyboard(context),
    )
