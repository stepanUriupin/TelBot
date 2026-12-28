import json
from typing import Any
from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telegram.error import TelegramError

SELECTING_REQUEST = "manager_selecting_request"
SELECTING_ACCEPTED = "manager_selecting_accepted"
CURRENT_REQUEST = "manager_current_request"
ACCEPT_REQUEST = "Принять заявку"


def _messages(context: ContextTypes.DEFAULT_TYPE) -> dict[str, str]:
    return context.application.bot_data["messages"]["manager_hud"]


def _request_actions(messages: dict[str, str], *, accepted: bool = False) -> ReplyKeyboardMarkup:
    rows = ([[messages["close_request_button"]]] if accepted
            else [[ACCEPT_REQUEST]])
    rows.extend([[messages["requests_button"]], [messages["my_requests_button"]]])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def _request_attachments(request: dict[str, Any]) -> list[dict[str, Any]]:
    raw = request.get("attachments_json", "[]")
    try:
        attachments = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return []
    return ([item for item in attachments if isinstance(item, dict)]
            if isinstance(attachments, list) else [])


async def _send_request_attachments(context: ContextTypes.DEFAULT_TYPE, manager_id: int,
                                    request: dict[str, Any]) -> None:
    attachments = _request_attachments(request)
    total = len(attachments)
    for index, attachment in enumerate(attachments, 1):
        file_id = attachment.get("file_id")
        kind = attachment.get("kind")
        if not isinstance(file_id, str) or not file_id:
            continue
        caption = attachment.get("caption") or f"Вложение {index} из {total} к заявке №{request['id']}"
        try:
            if kind == "photo":
                await context.bot.send_photo(chat_id=manager_id, photo=file_id, caption=caption)
            elif kind == "document":
                await context.bot.send_document(
                    chat_id=manager_id, document=file_id, caption=caption,
                    filename=attachment.get("file_name"),
                )
        except TelegramError:
            context.application.bot_data["logger"].exception(
                "Could not display attachment for request_id=%s manager_id=%s",
                request["id"], manager_id,
            )
            await context.bot.send_message(
                chat_id=manager_id,
                text=f"Не удалось загрузить вложение к заявке №{request['id']}.",
            )


def _request_card_text(messages: dict[str, str], request: dict[str, Any]) -> str:
    text = messages["request_card"].format(
        display_name=request["display_name"],
        username=request["username"] or "—",
        telegram_id=request["telegram_id"],
        question=request["question"][:1500],
    )
    count = len(_request_attachments(request))
    if count:
        text += f"\n\nВложений: {count}. Они будут отправлены следом."
    return text


async def manager_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if not user or not message:
        return
    messages = _messages(context)
    if user.id not in context.application.bot_data["manager_map"]:
        await message.reply_text(messages["unauthorized"])
        return

    context.user_data.pop(SELECTING_REQUEST, None)
    context.user_data.pop(SELECTING_ACCEPTED, None)
    context.user_data.pop(CURRENT_REQUEST, None)
    keyboard = ReplyKeyboardMarkup(
        [[messages["requests_button"]], [messages["my_requests_button"]]], resize_keyboard=True
    )
    await message.reply_text(
        f"{messages['welcome']}\n\n{messages['requests_description']}",
        reply_markup=keyboard,
    )


async def manager_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if not user or not message or not message.text:
        return
    manager_map = context.application.bot_data["manager_map"]
    if user.id not in manager_map:
        return

    messages = _messages(context)
    text = message.text.strip()
    store = context.application.bot_data["store"]
    if text == messages["requests_button"]:
        requests = await store.pending_questions()
        context.user_data.pop(CURRENT_REQUEST, None)
        context.user_data.pop(SELECTING_ACCEPTED, None)
        if not requests:
            context.user_data.pop(SELECTING_REQUEST, None)
            await message.reply_text(messages["requests_empty"])
            return
        selection = {str(index): request["id"]
                     for index, request in enumerate(requests, start=1)}
        context.user_data[SELECTING_REQUEST] = selection
        parts = []
        current_part = messages["requests_header"]
        for number, request in enumerate(requests, start=1):
            question = request["question"][:1300]
            accepted_by = request.get("accepted_by")
            if accepted_by is not None:
                accepted_name = manager_map.get(accepted_by, "другим менеджером")
                question += f"\n\nПринята в работу: {accepted_name}"
            item = messages["request_item"].format(
                number=number,
                display_name=request["display_name"],
                username=request["username"] or "не указан",
                telegram_id=request["telegram_id"],
                question=question,
            )
            attachment_count = len(_request_attachments(request))
            if attachment_count:
                item += f"\nВложений: {attachment_count}"
            if len(current_part) + len(item) + 2 > 3500:
                parts.append(current_part)
                current_part = item
            else:
                current_part += f"\n\n{item}"
        prompt = messages["select_prompt"]
        if len(current_part) + len(prompt) + 2 > 3500:
            parts.append(current_part)
            current_part = prompt
        else:
            current_part += f"\n\n{prompt}"
        parts.append(current_part)
        for part in parts:
            await message.reply_text(part)
        return

    if text == messages["my_requests_button"]:
        requests = await store.accepted_questions(user.id)
        context.user_data.pop(CURRENT_REQUEST, None)
        context.user_data.pop(SELECTING_REQUEST, None)
        if not requests:
            context.user_data.pop(SELECTING_ACCEPTED, None)
            await message.reply_text(messages["my_requests_empty"])
            return
        context.user_data[SELECTING_ACCEPTED] = {
            str(index): request["id"] for index, request in enumerate(requests, 1)
        }
        items = [messages["my_requests_header"]]
        for index, request in enumerate(requests, 1):
            item = messages["request_item"].format(
                number=index,
                display_name=request["display_name"],
                username=request["username"] or "не указан",
                telegram_id=request["telegram_id"],
                question=request["question"][:1300],
            )
            attachment_count = len(_request_attachments(request))
            if attachment_count:
                item += f"\nВложений: {attachment_count}"
            items.append(item)
        items.append(messages["select_prompt"])
        await message.reply_text("\n\n".join(items))
        return

    if SELECTING_ACCEPTED in context.user_data:
        selection = context.user_data[SELECTING_ACCEPTED]
        question_id = selection.get(text)
        if question_id is None:
            await message.reply_text(messages["invalid_selection"])
            return
        request = await store.get_pending_question(question_id)
        context.user_data.pop(SELECTING_ACCEPTED, None)
        if request is None or request.get("accepted_by") != user.id:
            await message.reply_text(messages["request_unavailable"])
            return
        context.user_data[CURRENT_REQUEST] = question_id
        await message.reply_text(
            _request_card_text(messages, request),
            reply_markup=_request_actions(messages, accepted=True),
        )
        await _send_request_attachments(context, user.id, request)
        return

    if SELECTING_REQUEST in context.user_data:
        selection = context.user_data[SELECTING_REQUEST]
        question_id = selection.get(text)
        if question_id is None:
            await message.reply_text(messages["invalid_selection"])
            return
        request = await store.get_pending_question(question_id)
        context.user_data.pop(SELECTING_REQUEST, None)
        if request is None:
            await message.reply_text(messages["request_unavailable"])
            return
        context.user_data[CURRENT_REQUEST] = question_id
        await message.reply_text(
            _request_card_text(messages, request),
            reply_markup=_request_actions(
                messages, accepted=request.get("accepted_by") == user.id
            ),
        )
        await _send_request_attachments(context, user.id, request)
        return

    question_id = context.user_data.get(CURRENT_REQUEST)
    if question_id is not None:
        if text == messages["close_request_button"]:
            request = await store.get_pending_question(question_id)
            if request is None or request.get("accepted_by") != user.id:
                context.user_data.pop(CURRENT_REQUEST, None)
                await message.reply_text(messages["request_close_failed"])
                return
            closed = await store.close_accepted_question(question_id, user.id)
            context.user_data.pop(CURRENT_REQUEST, None)
            if not closed:
                await message.reply_text(messages["request_close_failed"])
                return
            from guided_flow import CALCULATE, MANAGER
            client_keyboard = ReplyKeyboardMarkup(
                [[CALCULATE], [MANAGER]], resize_keyboard=True
            )
            try:
                await context.bot.send_message(
                    chat_id=request["telegram_id"],
                    text=messages["client_request_closed"],
                    reply_markup=client_keyboard,
                )
            except TelegramError:
                pass
            await message.reply_text(
                messages["request_closed"].format(request_id=question_id),
                reply_markup=_request_actions(messages),
            )
            return

        if text == ACCEPT_REQUEST:
            result, request = await store.claim_question(question_id, user.id)
            if result == "claimed" and request:
                manager_name = manager_map[user.id].strip()
                if not manager_name.startswith("@"):
                    manager_name = f"@{manager_name}"
                notification = (
                    f"Вашу заявку принял в работу менеджер {manager_name}. "
                    "Он изучит предоставленные данные и свяжется с вами с ответом в ближайшее время."
                )
                try:
                    await context.bot.send_message(
                        chat_id=request["telegram_id"], text=notification
                    )
                except TelegramError:
                    await store.release_question(question_id, user.id)
                    await message.reply_text(
                        "Не удалось уведомить клиента. Заявка осталась в очереди; попробуйте принять её позже."
                    )
                    return
                await message.reply_text(
                    "Заявка принята. Клиент получил уведомление.",
                    reply_markup=_request_actions(messages, accepted=True),
                )
            elif result == "already_mine":
                await message.reply_text("Вы уже приняли эту заявку.",
                                         reply_markup=_request_actions(messages, accepted=True))
            elif result == "already_claimed" and request:
                accepted_name = manager_map.get(request["accepted_by"], "другой менеджер")
                await message.reply_text(
                    f"Заявку уже принял {accepted_name}.",
                    reply_markup=ReplyKeyboardMarkup(
                        [[messages["requests_button"]]], resize_keyboard=True
                    ),
                )
                context.user_data.pop(CURRENT_REQUEST, None)
            else:
                context.user_data.pop(CURRENT_REQUEST, None)
                await message.reply_text(messages["request_unavailable"])
            return

        request = await store.get_pending_question(question_id)
        if request is None:
            context.user_data.pop(CURRENT_REQUEST, None)
            await message.reply_text(messages["request_unavailable"])
            return
        accepted = request.get("accepted_by") == user.id
        await message.reply_text(
            "Выберите действие на клавиатуре.",
            reply_markup=_request_actions(messages, accepted=accepted),
        )
        return
