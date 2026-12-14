from __future__ import annotations

from difflib import get_close_matches
import re
from typing import Any

from telegram import KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.ext import ContextTypes
from order_parser import (
    FIELDS as ORDER_FIELDS,
    parse_order_message,
    validate_order_correction,
)

MAIN = "Главное меню"
CALCULATE = "Рассчитать доставку"
ABOUT = "О компании"
MAKE_REQUEST = "Оформить заявку"
ASK_QUESTION = "Задать вопрос"
MANAGER = "Вызвать менеджера"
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


def _low_signal_reason(text: str) -> str | None:
    words = re.findall(r"[a-zа-я]+", text.casefold().replace("ё", "е"))
    if not words:
        return "no_letters"
    if len(words) == 1 and len(words[0]) < 3:
        return "too_short"
    if len(words) >= 3 and len(set(words)) == 1:
        return "repeated_word"
    if len(words) == 1 and len(set(words[0])) == 1 and len(words[0]) >= 4:
        return "repeated_character"
    return None


def _order_keyboard(stage: str) -> list[list[str]]:
    if stage == "order_review":
        return [
            ["Подтвердить заявку"],
            ["Изменить маршрут", "Изменить груз"],
            ["Изменить вес", "Изменить объём"],
            ["Изменить количество мест", "Изменить размеры"],
            ["Изменить дополнительные сведения"],
        ]
    if stage == "final_review":
        return [[SEND], [EDIT]]
    return [[SKIP]]


def _user(update: Update) -> Any:
    return update.effective_user


def _message(update: Update) -> Any:
    return update.effective_message


def _new_order() -> dict[str, Any]:
    return {
        "mode": "order", "route": "", "cargo": "", "weight": "",
        "volume": "", "places": "", "dimensions": "", "details": "",
        "contact_method": "", "phone": "", "stage": "route",
    }


def _format_summary(user: Any, draft: dict[str, Any]) -> str:
    lines = ["Проверьте заявку:"]
    if draft.get("mode") == "manager":
        lines.append(f"Запрос менеджеру: {draft.get('request', 'Связаться с клиентом')}")
    else:
        lines.extend([
            f"Маршрут: {draft.get('route') or 'не указан'}",
            f"Груз: {draft.get('cargo') or 'не указан'}",
            f"Вес: {draft.get('weight') or 'не указан'}",
            f"Объём: {draft.get('volume') or 'не указан'}",
            f"Количество мест: {draft.get('places') or 'не указано'}",
            f"Размеры: {draft.get('dimensions') or 'не указаны'}",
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
    draft = _new_order()
    draft["stage"] = "shipment_response"
    context.user_data["guided"] = draft
    await message.reply_text(
        context.application.bot_data["dialog"]["shipment_prompt"],
        reply_markup=_keyboard(context, [[SKIP]]),
    )


async def _ask_next(message: Any, context: ContextTypes.DEFAULT_TYPE,
                    draft: dict[str, Any]) -> None:
    stage = draft["stage"]
    prompt = context.application.bot_data["dialog"]["order_prompts"][stage]
    if draft.get("editing_field") == stage:
        labels = {
            "route": "маршрут", "cargo": "груз", "weight": "вес",
            "volume": "объём", "places": "количество мест",
            "dimensions": "размеры", "details": "дополнительные сведения",
        }
        prompt = f"Изменяем {labels[stage]}.\n{prompt}"
    await message.reply_text(prompt, reply_markup=_keyboard(context, [[SKIP]]))


async def _show_order_review(message: Any, context: ContextTypes.DEFAULT_TYPE,
                             user: Any, draft: dict[str, Any]) -> None:
    draft.pop("editing_field", None)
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
            valid_unknown: list[str] = []
            response_parts = answers[:]
            has_answer = bool(answers)
            for question in unmatched:
                reason = _low_signal_reason(question)
                if reason:
                    await store.log_guard_event_once(
                        user.id, "filtered_low_signal", reason, question
                    )
                else:
                    valid_unknown.append(question)

            if unmatched and len(valid_unknown) < len(unmatched):
                response_parts.append(
                    context.application.bot_data["dialog"]["low_signal_message"]
                )

            if valid_unknown:
                llm_config = context.application.bot_data["llm_config"]
                llm_question = "\n".join(valid_unknown)
                if len(llm_question) > llm_config["max_question_chars"]:
                    await store.log_guard_event_once(
                        user.id, "filtered_low_signal", "question_too_long", llm_question
                    )
                    response_parts.append(
                        context.application.bot_data["dialog"]["question_too_long_message"]
                    )
                else:
                    faq = context.application.bot_data.get("faq", [])
                    knowledge = context.application.bot_data["knowledge"]
                    api_key = context.application.bot_data["openai_api_key"]
                    llm_answer = None
                    status = "disabled"
                    diagnostics: dict[str, Any] = {}
                    should_store_questions = True

                    if llm_config["enabled"] and api_key:
                        from llm_fallback import LLMAPIError, answer_question, make_cache_key
                        cache_key = make_cache_key(
                            question=normalize(llm_question), config=llm_config,
                            knowledge=knowledge, faq=faq,
                        )
                        cached = await store.get_llm_cache(cache_key)
                        if cached:
                            llm_answer = cached["answer"]
                            status = cached["status"]
                            diagnostics = {**cached["diagnostics"], "cache_hit": True}
                            should_store_questions = False
                            await store.log_cached_llm_result_once(
                                user.id, status, llm_answer, diagnostics, llm_question
                            )
                        else:
                            allowed, limit_type, retry_after = await store.claim_llm_slot(
                                user.id,
                                llm_config["per_user_requests_per_minute"],
                                llm_config["per_user_requests_per_day"],
                            )
                            if not allowed:
                                status = "rate_limited"
                                diagnostics = {
                                    "limit_type": limit_type,
                                    "retry_after_seconds": retry_after,
                                }
                                should_store_questions = False
                                await store.log_guard_event_once(
                                    user.id, "llm_rate_limited", limit_type or "unknown",
                                    llm_question,
                                )
                                message_key = ("llm_rate_limit_daily" if limit_type == "daily"
                                               else "llm_rate_limit_minute")
                                response_parts.append(
                                    context.application.bot_data["dialog"][message_key]
                                )
                            else:
                                try:
                                    llm_result = await answer_question(
                                        api_key=api_key,
                                        config=llm_config,
                                        knowledge=knowledge,
                                        faq=faq,
                                        question=llm_question,
                                    )
                                    llm_answer = llm_result.answer
                                    status = llm_result.status
                                    diagnostics = {**llm_result.diagnostics, "cache_hit": False}
                                    if status in {"answered", "no_answer"}:
                                        ttl = (llm_config["answer_cache_hours"] * 3600
                                               if status == "answered" else
                                               llm_config["no_answer_cache_minutes"] * 60)
                                        await store.set_llm_cache(
                                            cache_key, status, llm_answer, diagnostics, ttl
                                        )
                                except LLMAPIError as exc:
                                    context.application.bot_data["logger"].warning(
                                        "LLM API request failed; status=%s",
                                        exc.diagnostics.get("http_status", "connection_error"),
                                    )
                                    status = "api_error"
                                    diagnostics = exc.diagnostics
                                except Exception as exc:
                                    context.application.bot_data["logger"].warning(
                                        "LLM request failed (%s)", type(exc).__name__
                                    )
                                    status = "internal_error"
                                    diagnostics = {"exception_type": type(exc).__name__}

                    if should_store_questions:
                        case_id = await store.open_case_id(user.id)
                        unmatched_ids = []
                        for question in valid_unknown:
                            question_id = await store.log_unmatched(
                                user.id, case_id, question, normalize(question)
                            )
                            unmatched_ids.append(question_id)
                        for question_id in unmatched_ids:
                            await store.update_unmatched_result(
                                question_id, status, llm_answer, diagnostics
                            )

                    if status == "rate_limited":
                        pass
                    elif llm_answer:
                        response_parts.append(llm_answer)
                        has_answer = True
                    else:
                        response_parts.append(
                            context.application.bot_data["dialog"]["unknown_fallback"]
                        )
            if has_answer:
                response_parts.append(
                    context.application.bot_data["messages"]["faq_followup"]
                )
            await message.reply_text("\n\n".join(response_parts),
                                     reply_markup=_keyboard(context, _question_keyboard()))
            return

    if stage == "about_company":
        await message.reply_text(
            context.application.bot_data["dialog"]["question_mode_required"],
            reply_markup=_keyboard(context, _about_keyboard()),
        )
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
                await message.reply_text("Сократите заявку до 2000 символов, пожалуйста.",
                                         reply_markup=_keyboard(context, [[SKIP]]))
                return
            parsed = parse_order_message(
                text, context.application.bot_data["order_mapping"]
            )
            llm_config = context.application.bot_data["llm_config"]
            api_key = context.application.bot_data["openai_api_key"]
            if parsed["details"].strip() and llm_config["enabled"] and api_key:
                store = context.application.bot_data["store"]
                allowed, _, _ = await store.claim_llm_slot(
                    user.id,
                    llm_config["per_user_requests_per_minute"],
                    llm_config["per_user_requests_per_day"],
                )
                if allowed:
                    try:
                        from llm_fallback import LLMAPIError, correct_order_mapping

                        candidate, status = await correct_order_mapping(
                            api_key=api_key,
                            config=llm_config,
                            original=text,
                            parsed=parsed,
                        )
                        corrected = validate_order_correction(text, parsed, candidate)
                        if status == "completed" and corrected is not None:
                            parsed = corrected
                            context.application.bot_data["logger"].info(
                                "LLM order mapping check completed"
                            )
                        elif status == "completed":
                            context.application.bot_data["logger"].warning(
                                "LLM order mapping result rejected by local validation"
                            )
                    except LLMAPIError as exc:
                        context.application.bot_data["logger"].warning(
                            "LLM order mapping request failed; status=%s",
                            exc.diagnostics.get("http_status", "connection_error"),
                        )
                    except Exception as exc:
                        context.application.bot_data["logger"].warning(
                            "LLM order mapping failed (%s)", type(exc).__name__
                        )
            draft.update(parsed)
        draft["stage"] = "order_review"
        await _show_order_review(message, context, user, draft)
        return

    order_fields = ORDER_FIELDS
    if stage in order_fields:
        field = stage
        if text.casefold() == SKIP.casefold():
            draft[field] = ""
        else:
            if len(text) > 1000:
                await message.reply_text("Сократите ответ до 1000 символов, пожалуйста.",
                                         reply_markup=_keyboard(context, [[SKIP]]))
                return
            draft[field] = text
        if draft.pop("editing_field", None):
            await _show_order_review(message, context, user, draft)
            return
        next_stage = {
            "route": "cargo", "cargo": "weight", "weight": "volume",
            "volume": "places", "places": "dimensions",
            "dimensions": "details", "details": "order_review",
        }[stage]
        draft["stage"] = next_stage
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
            "Изменить маршрут": "route",
            "Изменить груз": "cargo",
            "Изменить вес": "weight",
            "Изменить объём": "volume",
            "Изменить количество мест": "places",
            "Изменить размеры": "dimensions",
            "Изменить дополнительные сведения": "details",
        }
        if text in {"Подтвердить заявку", SEND}:
            await _ask_contact_method(message, context, draft)
        elif text in edit_fields:
            field = edit_fields[text]
            draft["editing_field"] = field
            draft["stage"] = field
            await _ask_next(message, context, draft)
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
