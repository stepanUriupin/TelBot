from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telegram.error import TelegramError

SELECTING_REQUEST = "manager_selecting_request"
CURRENT_REQUEST = "manager_current_request"
REPLYING_TO_USER = "manager_replying_to_user"
ACCEPT_REQUEST = "Принять заявку"
REPLY_TO_USER = "Ответить клиенту"


def _messages(context: ContextTypes.DEFAULT_TYPE) -> dict[str, str]:
    return context.application.bot_data["messages"]["manager_hud"]


def _request_actions(messages: dict[str, str]) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[ACCEPT_REQUEST], [REPLY_TO_USER], [messages["requests_button"]]],
        resize_keyboard=True,
    )


async def manager_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user, message = update.effective_user, update.effective_message
    if not user or not message:
        return
    messages = _messages(context)
    if user.id not in context.application.bot_data["manager_map"]:
        await message.reply_text(messages["unauthorized"])
        return

    context.user_data.pop(SELECTING_REQUEST, None)
    context.user_data.pop(CURRENT_REQUEST, None)
    context.user_data.pop(REPLYING_TO_USER, None)
    keyboard = ReplyKeyboardMarkup(
        [[messages["requests_button"]]], resize_keyboard=True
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
        context.user_data.pop(REPLYING_TO_USER, None)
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
        await message.reply_text(messages["reply_mode"].format(
            display_name=request["display_name"],
            username=request["username"] or "—",
            telegram_id=request["telegram_id"],
            question=request["question"][:1500],
        ), reply_markup=_request_actions(messages))
        return

    question_id = context.user_data.get(CURRENT_REQUEST)
    if question_id is not None:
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
                    reply_markup=_request_actions(messages),
                )
            elif result == "already_mine":
                await message.reply_text("Вы уже приняли эту заявку.",
                                         reply_markup=_request_actions(messages))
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

        if text == REPLY_TO_USER:
            request = await store.get_pending_question(question_id)
            if request is None:
                context.user_data.pop(CURRENT_REQUEST, None)
                await message.reply_text(messages["request_unavailable"])
                return
            if request.get("accepted_by") not in (None, user.id):
                accepted_name = manager_map.get(request["accepted_by"], "другой менеджер")
                await message.reply_text(f"Заявку уже принял {accepted_name}.")
                return
            context.user_data.pop(CURRENT_REQUEST, None)
            context.user_data[REPLYING_TO_USER] = question_id
            await message.reply_text(
                f"Напишите ответ для {request['display_name']} одним сообщением."
            )
            return

        await message.reply_text(
            "Выберите «Принять заявку» или «Ответить клиенту».",
            reply_markup=_request_actions(messages),
        )
        return

    question_id = context.user_data.get(REPLYING_TO_USER)
    if question_id is None:
        return
    request = await store.get_pending_question(question_id)
    if request is None:
        context.user_data.pop(REPLYING_TO_USER, None)
        await message.reply_text(messages["request_unavailable"])
        return
    if request.get("accepted_by") not in (None, user.id):
        accepted_name = manager_map.get(request["accepted_by"], "другой менеджер")
        context.user_data.pop(REPLYING_TO_USER, None)
        await message.reply_text(f"Заявку уже принял {accepted_name}.")
        return

    try:
        await context.bot.send_message(chat_id=request["telegram_id"], text=message.text)
    except TelegramError:
        await message.reply_text(messages["delivery_failed"])
        return

    await store.record(request["telegram_id"], "out", message.text)
    await store.resolve_question(question_id)
    context.user_data.pop(REPLYING_TO_USER, None)
    await message.reply_text(messages["answer_sent"])
