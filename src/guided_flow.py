from __future__ import annotations

import base64
from html import escape
import json
import os
import re
from difflib import get_close_matches
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from telegram import KeyboardButton, ReplyKeyboardMarkup, Update, WebAppInfo
from telegram.ext import ContextTypes

MAIN = "Главное меню"
CALCULATE = "Рассчитать доставку"
MAKE_REQUEST = "Оформить заявку"
ASK_QUESTION = "Задать вопрос"
MANAGER = "Вызвать менеджера"
ASK_MANAGER = "Задать вопрос менеджеру"
SEND = "Отправить заявку"
OPEN_FORM = "Открыть форму заявки"
CHANGE_CARGO = "Изменить данные груза"
CHANGE_CONTACT = "Изменить способ связи"

def _keyboard(context: ContextTypes.DEFAULT_TYPE,
              rows: list[list[str | KeyboardButton]] | None = None,
              *, contact: bool = False) -> ReplyKeyboardMarkup:
    stage = context.user_data.get("guided", {}).get("stage")
    controls = [] if stage == "main" else [[MANAGER, MAIN]]
    keyboard_rows = list(rows or []) + controls
    if contact:
        keyboard_rows.insert(0, [KeyboardButton(
            "Поделиться своим номером", request_contact=True
        )])
    return ReplyKeyboardMarkup(keyboard_rows, resize_keyboard=True, one_time_keyboard=False)


def _mini_app_button(label: str, draft: dict[str, Any] | None = None) -> str | KeyboardButton:
    url = os.getenv("MINI_APP_URL", "").strip()
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc:
        if draft:
            fields = ("route", "cargo", "weight", "volume", "places", "dimensions", "details")
            payload = {field: draft.get(field, "") for field in fields}
            encoded = base64.urlsafe_b64encode(
                json.dumps(payload, ensure_ascii=False).encode("utf-8")
            ).decode("ascii").rstrip("=")
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            query["prefill"] = encoded
            query["edit"] = "1"
            url = urlunsplit((parts.scheme, parts.netloc, parts.path,
                              urlencode(query), parts.fragment))
        return KeyboardButton(label, web_app=WebAppInfo(url=url))
    return label


def _main_keyboard(context: ContextTypes.DEFAULT_TYPE) -> list[list[str | KeyboardButton]]:
    return [[_mini_app_button(CALCULATE)], [ASK_QUESTION]]


def _question_keyboard(context: ContextTypes.DEFAULT_TYPE) -> list[list[str | KeyboardButton]]:
    return [[_mini_app_button(MAKE_REQUEST)]]


def _support_keyboard(context: ContextTypes.DEFAULT_TYPE) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[_mini_app_button(CALCULATE)], [MAIN]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def _order_sent_keyboard(context: ContextTypes.DEFAULT_TYPE) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[MAIN], [ASK_MANAGER]], resize_keyboard=True, one_time_keyboard=False
    )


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


def _user(update: Update) -> Any:
    return update.effective_user


def _message(update: Update) -> Any:
    return update.effective_message


def _new_order() -> dict[str, Any]:
    return {
        "mode": "order", "route": "", "cargo": "", "weight": "",
        "volume": "", "places": "", "dimensions": "", "details": "",
        "contact_method": "", "phone": "", "stage": "mini_app",
    }


def _format_summary(user: Any, draft: dict[str, Any], *, html_markup: bool = False) -> str:
    def label(value: str) -> str:
        return f"<b>{value}</b>" if html_markup else value

    def value(text: Any) -> str:
        result = str(text or "")
        return escape(result) if html_markup else result

    lines: list[str] = []
    if draft.get("mode") == "manager":
        lines.extend([label("Ваш запрос:"), value(draft.get("request", "Связаться с клиентом"))])
    else:
        lines.extend([label("Проверьте заявку"), ""])
        lines.extend([
            f"{label('1) Маршрут:')} {value(draft.get('route') or 'не указан')}",
            f"{label('2) Товар и количество:')} {value(draft.get('cargo') or 'не указаны')}",
            f"{label('3) Вес груза с упаковкой, кг:')} {value(draft.get('weight') or 'не указан')}",
            f"{label('4) Объём груза, м³:')} {value(draft.get('volume') or 'не указан')}",
            f"{label('5) Вид упаковки и количество:')} {value(draft.get('places') or 'не указаны')}",
            f"{label('6) Размеры упаковки:')} {value(draft.get('dimensions') or 'не указаны')}",
            f"{label('7) Комментарий к поставке:')} {value(draft.get('details') or 'не указан')}",
        ])
    attachments = draft.get("attachments", [])
    if attachments:
        lines.append(f"{label('Вложения:')} {len(attachments)}")
    if draft.get("contact_method") or draft.get("phone") or user.username:
        lines.append("")
    if draft.get("contact_method"):
        lines.append(f"{label('Связаться:')} {value(draft['contact_method'])}")
    if draft.get("phone"):
        lines.append(f"{label('Телефон:')} {value(draft['phone'])}")
    lines.append(f"{label('Telegram:')} {value('@' + user.username)}"
                 if user.username else f"{label('Telegram:')} {user.id}")
    return "\n".join(lines)


async def start_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    if not user or not message:
        return
    context.user_data.pop("guided", None)
    context.user_data["guided"] = {"stage": "main"}
    await message.reply_text(
        context.application.bot_data["dialog"]["start_message"],
        reply_markup=_keyboard(context, _main_keyboard(context)),
        parse_mode="HTML",
    )


async def _begin_order(message: Any, context: ContextTypes.DEFAULT_TYPE) -> None:
    mini_app_url = os.getenv("MINI_APP_URL", "").strip()
    if not mini_app_url.startswith("https://"):
        await message.reply_text(
            "Форма заявки пока не настроена. Пожалуйста, обратитесь к менеджеру.",
            reply_markup=_keyboard(context),
        )
        context.application.bot_data["logger"].error(
            "Cannot open shipment Mini App: MINI_APP_URL is missing or not HTTPS"
        )
        return
    draft = _new_order()
    context.user_data["guided"] = draft
    await message.reply_text(
        "Заполните данные о поставке в форме. После её отправки заявка появится здесь, "
        "в чате — вы выберете способ связи и отправите её менеджеру.",
        reply_markup=ReplyKeyboardMarkup(
            [[KeyboardButton(OPEN_FORM, web_app=WebAppInfo(url=mini_app_url))],
             [KeyboardButton(MANAGER)], [KeyboardButton(MAIN)]],
            resize_keyboard=True,
            one_time_keyboard=False,
        ),
    )


async def _show_manager_contact_step(message: Any, context: ContextTypes.DEFAULT_TYPE,
                                     user: Any, draft: dict[str, Any]) -> None:
    draft["stage"] = "contact_method"
    prompt = ("Как вам удобнее получить расчёт доставки?"
              if draft.get("mode") == "order" else
              "Как вам удобнее получить ответ?")
    await message.reply_text(
        prompt,
        reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]),
        parse_mode="HTML" if draft.get("mode") == "manager" else None,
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
    is_manager_request = draft.get("mode") == "manager"
    review_rows = ([[CHANGE_CONTACT], [SEND]] if is_manager_request else [
        [_mini_app_button(CHANGE_CARGO, draft)],
        [CHANGE_CONTACT],
        [SEND],
    ])
    submission_note = ("После отправки обращение поступит менеджеру."
                       if is_manager_request else
                       "После отправки заявка поступит менеджеру.")
    await message.reply_text(
        _format_summary(user, draft, html_markup=True) +
        "\n\n" + submission_note,
        reply_markup=_keyboard(context, review_rows),
        parse_mode="HTML",
    )


async def handle_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    web_app_data = message.web_app_data if message else None
    if not user or not message or not web_app_data:
        if message:
            await message.reply_text("Не удалось получить данные формы. Откройте её ещё раз.")
        return
    if await context.application.bot_data["store"].has_accepted_case(user.id):
        await message.reply_text(
            context.application.bot_data["dialog"]["active_request_message"],
            reply_markup=_keyboard(context, _main_keyboard(context)),
        )
        return
    try:
        payload = json.loads(web_app_data.data)
    except (TypeError, json.JSONDecodeError):
        await message.reply_text("Не удалось прочитать форму. Откройте её и отправьте ещё раз.")
        return
    fields = ("route", "cargo", "weight", "volume", "places", "dimensions", "details")
    if not isinstance(payload, dict) or set(payload) != set(fields):
        await message.reply_text("Форма прислала неполные данные. Откройте её и отправьте ещё раз.")
        return
    if any(not isinstance(payload[field], str) or len(payload[field]) > limit
           for field, limit in (("route", 500), ("cargo", 1000), ("weight", 200),
                                ("volume", 200), ("places", 500),
                                ("dimensions", 1000), ("details", 2000))):
        await message.reply_text("Проверьте заполненные данные и отправьте форму ещё раз.")
        return
    previous = context.user_data.get("guided", {})
    editing_existing_order = (previous.get("mode") == "order" and
                              previous.get("stage") == "final_review")
    draft = dict(previous) if editing_existing_order else _new_order()
    draft.update(payload)
    context.user_data["guided"] = draft
    if editing_existing_order:
        await _final_review(message, context, user, draft)
        return
    draft["stage"] = "contact_method"
    await message.reply_text(
        "Как вам удобнее получить расчёт доставки?",
        reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]),
    )


async def _send_lead(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     draft: dict[str, Any]) -> None:
    user, message = _user(update), _message(update)
    if not user or not message:
        return
    card = _format_summary(user, draft)
    store = context.application.bot_data["store"]
    request_id = await store.create_lead(
        user, draft["phone"], card, draft.get("attachments", [])
    )
    logger = context.application.bot_data["logger"]
    bitrix_client = context.application.bot_data.get("bitrix_client")
    if bitrix_client and draft.get("mode") != "manager":
        try:
            bitrix_lead_id = await store.bitrix_lead_id(request_id)
            if bitrix_lead_id is None:
                source = await store.user_source(user.id)
                bitrix_lead_id = await bitrix_client.create_lead(
                    request_id, user, draft["phone"],
                    draft.get("contact_method", ""), draft, source,
                )
                await store.save_bitrix_lead_id(request_id, bitrix_lead_id)
            logger.info("Bitrix lead sync completed local_request_id=%s bitrix_lead_id=%s",
                        request_id, bitrix_lead_id)
        except Exception as exc:
            error_code = getattr(exc, "code", type(exc).__name__)
            logger.warning("Bitrix lead sync failed local_request_id=%s error=%s",
                           request_id, error_code)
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
            continue
    source_was_asked = await store.user_source_was_asked(user.id)
    is_manager_request = draft.get("mode") == "manager"
    success_text = (
        context.application.bot_data["dialog"]["manager_request_sent"]
        if is_manager_request else context.application.bot_data["dialog"]["order_sent"]
    )
    failure_text = (
        "Обращение сохранено, но уведомить менеджера пока не удалось."
        if is_manager_request else
        "Заявка сохранена, но уведомить менеджера пока не удалось."
    )
    confirmation = success_text if delivered else failure_text
    confirmation_keyboard = (_support_keyboard(context) if is_manager_request else
                             _order_sent_keyboard(context))
    if source_was_asked:
        context.user_data["guided"] = (
            {"stage": "manager_followup", "manager_request_id": request_id,
             "mode": "manager"}
            if is_manager_request else {"stage": "main"}
        )
        await message.reply_text(
            confirmation, reply_markup=confirmation_keyboard,
            parse_mode="HTML" if not is_manager_request else None,
        )
        return

    context.user_data["guided"] = {"stage": "source", "lead_id": request_id}
    if is_manager_request:
        context.user_data["guided"].update(
            mode="manager", manager_request_id=request_id, request_submitted=True
        )
    await message.reply_text(
        confirmation, reply_markup=confirmation_keyboard,
        parse_mode="HTML" if not is_manager_request else None,
    )
    await message.reply_text(
        "Необязательный вопрос: откуда вы узнали о нашей компании?",
        reply_markup=_keyboard(context, [["По рекомендации", "Поиск в интернете"],
                                       ["Социальные сети", "Чат или канал"],
                                       ["Другое", "Пропустить"]]),
    )


async def handle_manager_attachment(update: Update,
                                    context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = _user(update), _message(update)
    draft = context.user_data.get("guided")
    if not user or not message or not draft or draft.get("mode") != "manager":
        return
    if message.photo:
        kind = "photo"
        file_id = message.photo[-1].file_id
        file_name = None
    elif message.document:
        kind = "document"
        file_id = message.document.file_id
        file_name = message.document.file_name
    else:
        return
    if draft.get("stage") == "manager_followup" or draft.get("request_submitted"):
        sent = await _forward_manager_attachment(update, context, draft)
        key = "attachment_forwarded" if sent else "manager_followup_failed"
        await message.reply_text(context.application.bot_data["dialog"][key],
                                 reply_markup=_support_keyboard(context))
        return
    if draft.get("stage") not in {"manager_request", "contact_method", "phone", "final_review"}:
        return
    draft.setdefault("attachments", []).append({
        "file_id": file_id, "kind": kind, "file_name": file_name,
        "caption": message.caption or "",
    })
    caption = (message.caption or "").strip()
    if caption:
        if draft.get("request"):
            draft["request"] += f"\nКомментарий к вложению: {caption}"
        else:
            draft["request"] = caption
        if draft["stage"] == "manager_request":
            await _show_manager_contact_step(message, context, user, draft)
            return
    if draft["stage"] == "manager_request":
        markup = _support_keyboard(context)
    elif draft["stage"] == "contact_method":
        markup = _keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]])
    elif draft["stage"] == "phone":
        markup = _keyboard(context, contact=True)
    else:
        markup = _keyboard(context, [[SEND]])
    await message.reply_text(
        context.application.bot_data["dialog"]["attachment_added"],
        reply_markup=markup,
    )


async def _forward_manager_attachment(update: Update,
                                      context: ContextTypes.DEFAULT_TYPE,
                                      draft: dict[str, Any]) -> bool:
    user, message = _user(update), _message(update)
    if not user or not message:
        return False
    request_id = draft.get("manager_request_id")
    delivered = False
    for manager_id, manager_username in context.application.bot_data["manager_map"].items():
        try:
            await context.bot.send_message(
                chat_id=manager_id,
                text=f"Дополнение к обращению №{request_id} от пользователя "
                     f"{user.full_name} (Telegram ID: {user.id})",
            )
            await context.bot.copy_message(
                chat_id=manager_id, from_chat_id=user.id, message_id=message.message_id,
            )
            delivered = True
        except Exception:
            context.application.bot_data["logger"].exception(
                "Could not forward manager request follow-up request_id=%s manager=%s",
                request_id, manager_username,
            )
    return delivered


async def _forward_manager_text(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                draft: dict[str, Any], text: str) -> bool:
    user, message = _user(update), _message(update)
    if not user or not message:
        return False
    request_id = draft.get("manager_request_id")
    delivered = False
    for manager_id, manager_username in context.application.bot_data["manager_map"].items():
        try:
            await context.bot.send_message(
                chat_id=manager_id,
                text=f"Дополнение к обращению №{request_id} от пользователя "
                     f"{user.full_name} (Telegram ID: {user.id}):\n\n{text}",
            )
            delivered = True
        except Exception:
            context.application.bot_data["logger"].exception(
                "Could not forward manager request follow-up request_id=%s manager=%s",
                request_id, manager_username,
            )
    return delivered


async def _sync_bitrix_source(context: ContextTypes.DEFAULT_TYPE,
                              draft: dict[str, Any], source: str) -> None:
    client = context.application.bot_data.get("bitrix_client")
    request_id = draft.get("lead_id") or draft.get("manager_request_id")
    if not client or not request_id or draft.get("mode") == "manager":
        return
    store = context.application.bot_data["store"]
    bitrix_lead_id = await store.bitrix_lead_id(int(request_id))
    if not bitrix_lead_id:
        return
    try:
        await client.update_lead_source(bitrix_lead_id, source)
    except Exception as exc:
        error_code = getattr(exc, "code", type(exc).__name__)
        context.application.bot_data["logger"].warning(
            "Bitrix source update failed local_request_id=%s error=%s",
            request_id, error_code,
        )


def _after_source(draft: dict[str, Any]) -> dict[str, Any]:
    if draft.get("mode") == "manager" and draft.get("manager_request_id"):
        return {"stage": "manager_followup",
                "manager_request_id": draft["manager_request_id"], "mode": "manager"}
    return {"stage": "main"}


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
                reply_markup=_keyboard(context, _main_keyboard(context)),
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
                                     reply_markup=_keyboard(context, _main_keyboard(context)))
            return
        else:
            await message.reply_text("Подтвердите предложенный вариант кнопкой.",
                                     reply_markup=_keyboard(context, [["Да, верно"], ["Нет, выбрать кнопкой"]]))
            return

    if text in {MANAGER, ASK_MANAGER}:
        if draft.get("mode") == "order":
            draft["details"] = (draft.get("details", "") + "\nКлиент попросил связаться с менеджером.").strip()
            await _show_manager_contact_step(message, context, user, draft)
        else:
            context.user_data["guided"] = {
                "mode": "manager", "request": "", "attachments": [], "contact_method": "",
                "phone": "", "stage": "manager_request",
            }
            await message.reply_text(
                context.application.bot_data["dialog"]["manager_request_prompt"],
                reply_markup=_support_keyboard(context),
                parse_mode="HTML",
            )
        return
    if text == MAIN:
        context.user_data["guided"] = {"stage": "main"}
        await message.reply_text(context.application.bot_data["dialog"]["start_message"],
                                 reply_markup=_keyboard(context, _main_keyboard(context)),
                                 parse_mode="HTML")
        return
    if text == ASK_QUESTION:
        context.user_data["guided"] = {"stage": "faq"}
        await message.reply_text(
            context.application.bot_data["dialog"]["faq_text_hint"],
            reply_markup=_keyboard(context, _question_keyboard(context)),
        )
        return
    if text in {CALCULATE, MAKE_REQUEST}:
        if has_active_request:
            await message.reply_text(
                context.application.bot_data["dialog"]["active_request_message"],
                reply_markup=_keyboard(context, _main_keyboard(context)),
            )
        else:
            await _begin_order(message, context)
        return
    if stage == "manager_request":
        if not text:
            await message.reply_text(
                context.application.bot_data["dialog"]["manager_request_prompt"],
                reply_markup=_support_keyboard(context),
                parse_mode="HTML",
            )
            return
        if len(text) > 1000:
            await message.reply_text("Сократите сообщение до 1000 символов, пожалуйста.",
                                     reply_markup=_support_keyboard(context))
            return
        draft["request"] = text
        await _show_manager_contact_step(message, context, user, draft)
        return
    if stage == "manager_followup":
        sent = await _forward_manager_text(update, context, draft, text)
        key = "manager_followup_sent" if sent else "manager_followup_failed"
        await message.reply_text(context.application.bot_data["dialog"][key],
                                 reply_markup=_support_keyboard(context))
        return
    if stage == "source" and draft.get("request_submitted"):
        source_choices = {"По рекомендации", "Поиск в интернете", "Социальные сети",
                          "Чат или канал", "Другое", "Пропустить"}
        if text not in source_choices:
            sent = await _forward_manager_text(update, context, draft, text)
            key = "manager_followup_sent" if sent else "manager_followup_failed"
            await message.reply_text(context.application.bot_data["dialog"][key],
                                     reply_markup=_support_keyboard(context))
            return
    if (has_active_request and stage not in {
            "source", "source_other", "contact_method", "phone", "final_review"
    }) or stage == "faq":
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
                                     reply_markup=_keyboard(context, _question_keyboard(context)))
            return

    candidates: list[str] = []
    if stage == "main":
        candidates = [CALCULATE, ASK_QUESTION]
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

    if stage == "source":
        source_values = {
            "По рекомендации": "Рекомендация",
            "Поиск в интернете": "Поиск в интернете",
            "Социальные сети": "Социальные сети",
            "Чат или канал": "Чат или канал",
        }
        if text == "Пропустить":
            await context.application.bot_data["store"].mark_user_source_asked(user.id)
            context.user_data["guided"] = _after_source(draft)
            await message.reply_text("Хорошо. Если понадобится помощь, выберите пункт меню.",
                                     reply_markup=_keyboard(context, _main_keyboard(context)))
            return
        if text == "Другое":
            draft["stage"] = "source_other"
            await message.reply_text("Напишите, пожалуйста, откуда узнали о компании. Это необязательно.",
                                     reply_markup=_keyboard(context, [["Пропустить"]]))
            return
        source = source_values.get(text)
        if source:
            await context.application.bot_data["store"].set_user_source(user.id, source)
            await _sync_bitrix_source(context, draft, source)
            context.user_data["guided"] = _after_source(draft)
            await message.reply_text("Спасибо, учёл ваш ответ.",
                                     reply_markup=_keyboard(context, _main_keyboard(context)))
            return
        await message.reply_text("Выберите вариант кнопкой или нажмите «Пропустить».",
                                 reply_markup=_keyboard(context, [["По рекомендации", "Поиск в интернете"],
                                                                ["Социальные сети", "Чат или канал"],
                                                                ["Другое", "Пропустить"]]))
        return

    if stage == "source_other":
        if text == "Пропустить":
            await context.application.bot_data["store"].mark_user_source_asked(user.id)
            context.user_data["guided"] = _after_source(draft)
            await message.reply_text("Хорошо. Если понадобится помощь, выберите пункт меню.",
                                     reply_markup=_keyboard(context, _main_keyboard(context)))
            return
        if len(text) > 200:
            await message.reply_text("Сократите ответ до 200 символов или нажмите «Пропустить».",
                                     reply_markup=_keyboard(context, [["Пропустить"]]))
            return
        await context.application.bot_data["store"].set_user_source(user.id, text)
        await _sync_bitrix_source(context, draft, text)
        context.user_data["guided"] = _after_source(draft)
        await message.reply_text("Спасибо, учёл ваш ответ.",
                                 reply_markup=_keyboard(context, _main_keyboard(context)))
        return

    if stage == "contact_method":
        if text not in {"Telegram", "Звонок", "WhatsApp"}:
            await message.reply_text("Выберите способ связи кнопкой.",
                                     reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]))
            return
        draft["contact_method"] = text
        saved_phone = await context.application.bot_data["store"].user_phone(user.id)
        if saved_phone:
            draft["phone"] = saved_phone
            await _final_review(message, context, user, draft)
            return
        await _ask_phone(message, context, draft)
        return

    if stage == "final_review":
        if text == CHANGE_CONTACT:
            draft["stage"] = "contact_method"
            prompt = ("Как вам удобнее получить расчёт доставки?"
                      if draft.get("mode") == "order" else
                      "Как вам удобнее получить ответ?")
            await message.reply_text(
                prompt,
                reply_markup=_keyboard(context, [["Telegram", "Звонок"], ["WhatsApp"]]),
            )
        elif text == SEND:
            await _send_lead(update, context, draft)
        else:
            await _final_review(message, context, user, draft)
        return

    await message.reply_text(
        context.application.bot_data["dialog"]["question_mode_required"],
        reply_markup=_keyboard(context, _main_keyboard(context)),
    )
