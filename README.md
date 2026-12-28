# STEPAN_U Telegram bot

## Setup
1. Install dependencies using the project interpreter:
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
2. Copy .env.example to .env and set BOT_TOKEN. Set OPENAI_API_KEY to enable the GPT fallback. Set MINI_APP_URL to the public HTTPS address serving `webapp/index.html`.
3. Start the bot manually:
   .\.venv\Scripts\python.exe src\bot.py
4. The manager opens the bot, sends /start and /id. Add the returned ID and username to the MANAGER_CHAT_IDS JSON object in .env, for example {"1990706617":"@fevyral"}, then restart the project bot.
5. Fill config/faq.json using the structure in config/faq.template.json. Update config/knowledge_base.md with verified company information; model behavior and token limits are in config/llm.json.

MANAGER_CHAT_IDS is a JSON object mapping numeric chat IDs to usernames. Until it contains at least one entry, unknown questions are logged but no manager notification is sent. Each manager must send /start before notifications can be delivered.

The bot uses Telegram polling and opens no local network port. SQLite is stored in data/bot.sqlite3. SQLite is the source of truth. The human-readable JSON snapshot at data/data_export.json is refreshed at startup and at most once per hour while data changes, reducing repeated full-file writes. Operational logs are written to logs/bot.log; message text is kept out of routine logs.

Unmatched FAQ questions are saved in `unmatched_questions`. If `OPENAI_API_KEY` is configured and `config/llm.json` enables the feature, the bot first asks GPT-6 Luna to answer from the FAQ and `config/knowledge_base.md`. The LLM result and status (`answered`, `no_answer`, `error`, or `disabled`) are stored with each unmatched question. If the model cannot answer or the API is unavailable, the configured unknown-answer message is shown.

Unmatched questions are also written as JSON Lines to `logs/unmatched_questions.jsonl`; existing database records are imported there once at startup. Successful LLM replies are logged as only `{"llm_answer":"…"}`. Non-answer/API results include diagnostic details such as response status, incomplete/refusal details, output block types, model explanation, and token usage. The file rotates at 5 MB and retains three backups. These logs are excluded from Git because they can contain user text and Telegram IDs.

LLM abuse controls are configured in `config/llm.json`: obvious low-signal messages and questions over the configured length are not sent; each Telegram user can make at most three uncached LLM calls per minute and twenty per UTC day. Successful answers are cached for 24 hours and no-answer results for one hour. Repeated cache hits and guard events are sampled to at most one log record per user per minute. FAQ dictionary answers do not count toward the LLM limits. No application-wide spending cap is enforced by the bot.

FAQ entries have category, question, answer, and optional synonyms fields. Each synonym is one or two key terms; word order does not matter, and longer terms tolerate small spelling or ending differences. Categories are delivery, customs, services, and company. `/start` offers delivery calculation and company information. The company description is configured in `config/company.json`; after viewing it, the client can start a request or explicitly enter question mode. FAQ lookup and the LLM fallback run in question mode (and remain available to clients with an active accepted request). The client reviews the Mini App data in chat before contact details are collected and the request is sent to managers. Registration is created only on submission.

Shipment data is entered in the Telegram Mini App at `webapp/index.html`. Host that file on a public HTTPS origin and set its URL as `MINI_APP_URL`. The main menu's “Рассчитать доставку” and the existing “Оформить заявку” button open the form directly. The form returns the seven request fields to the bot; the client then selects a contact method, shares a phone number if the database has none, reviews the request, and presses “Отправить заявку” in chat. The form accepts empty fields and includes an optional collapsed shipment comment.

Registration accepts only the user's own Telegram contact. A contact whose Telegram user ID differs from the sender is rejected.

Bitrix24 lead sync is configured with `BITRIX_WEBHOOK_URL` in the local `.env`. Leave it blank to keep CRM sync disabled. On delivery request submission, the bot creates a REST 3.0 lead with the Telegram user's name and phone as CRM fields; Telegram ID and username, preferred contact method, and all seven shipment form fields are stored in the lead comments. The optional “where did you hear about us?” answer updates the lead source description after the user responds. The local request row stores the Bitrix lead ID, and the lead's `originatorId`/`originId` pair prevents a repeated sync from creating another lead. Keep the incoming webhook URL private and out of Git.

The greeting and main-menu prompt are configured in `config/dialog.json` under `start_message`. Manager HUD copy remains in `config/messages.json` under `manager_hud`.

Managers whose Telegram IDs are listed in MANAGER_CHAT_IDS can open the manager menu with /manager. “Проверить запросы” lists new requests. A manager can accept a request, find it under “Мои заявки”, and close it when work is complete. The bot notifies the client automatically when a request is accepted or closed; managers cannot send free-form messages to clients through the bot. Closing restores the client's ability to start another request; FAQ remains available while the request is active. Photos and documents attached before submission are stored with the request and sent to the manager when its HUD card is opened. Manager menu text is configured in config/messages.json under manager_hud.

After submitting an application, a client may optionally tell the bot how they found the company. The answer is stored in the user record and is not included in the manager card. Managers can accept a request in `/manager`; the client is notified with the configured manager username.
