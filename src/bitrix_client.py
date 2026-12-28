from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


class BitrixError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class BitrixClient:
    """Small Bitrix24 REST 3.0 client using an incoming webhook URL."""

    def __init__(self, webhook_url: str):
        parts = urlsplit(webhook_url.strip())
        if (parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment
                or parts.username or parts.password):
            raise ValueError("BITRIX_WEBHOOK_URL must be an HTTPS webhook base URL")
        path = parts.path.rstrip("/")
        if "/rest/api/" not in f"{path}/":
            path = path.replace("/rest/", "/rest/api/", 1)
        if not path.startswith("/rest/api/"):
            raise ValueError("BITRIX_WEBHOOK_URL must contain a Bitrix REST webhook path")
        self.base_url = urlunsplit((parts.scheme, parts.netloc, path + "/", "", ""))

    @classmethod
    def from_env(cls) -> BitrixClient | None:
        raw_url = os.getenv("BITRIX_WEBHOOK_URL", "").strip()
        return cls(raw_url) if raw_url else None

    def _post_sync(self, method: str, params: dict[str, Any]) -> Any:
        body = json.dumps(params, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.base_url + method,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise BitrixError(f"http_{exc.code}") from None
        except (URLError, TimeoutError, OSError):
            raise BitrixError("connection_error") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BitrixError("invalid_json_response") from None

        if not isinstance(payload, dict):
            raise BitrixError("invalid_response")
        if payload.get("error"):
            code = str(payload["error"])
            raise BitrixError(code[:100])
        if "result" not in payload:
            raise BitrixError("missing_result")
        return payload["result"]

    async def _post(self, method: str, params: dict[str, Any]) -> Any:
        return await asyncio.to_thread(self._post_sync, method, params)

    async def create_lead(self, request_id: int, user: Any, phone: str,
                          contact_method: str, draft: dict[str, Any],
                          source: str | None = None) -> int:
        origin_id = f"telegram-request-{request_id}"
        existing = await self._post("crm.lead.list", {
            "select": ["id"],
            "filter": [
                ["originatorId", "=", "stepan_u_bot"],
                ["originId", "=", origin_id],
            ],
            "pagination": {"limit": 1},
        })
        existing_items = existing.get("items", []) if isinstance(existing, dict) else []
        if existing_items:
            return int(existing_items[0]["id"])

        form_fields = (
            ("Маршрут", "route"),
            ("Товар и количество", "cargo"),
            ("Вес груза с упаковкой, кг", "weight"),
            ("Объём груза, м³", "volume"),
            ("Вид упаковки и количество", "places"),
            ("Размеры упаковки", "dimensions"),
            ("Комментарий к поставке", "details"),
        )
        detail_lines = [
            f"{label}: {draft.get(key) or 'не указано'}" for label, key in form_fields
        ]
        telegram_name = user.full_name or "Не указано"
        telegram_identity = f"@{user.username}" if user.username else "username не задан"
        comments = "\n".join([
            f"Контакт: {contact_method}",
            f"Telegram: {telegram_name}; {telegram_identity}; ID {user.id}",
            *detail_lines,
        ])
        fields: dict[str, Any] = {
            "title": f"Расчёт доставки из Telegram — заявка {request_id}",
            "name": (user.first_name or telegram_name)[:50],
            "comments": comments,
            "originatorId": "stepan_u_bot",
            "originId": origin_id,
        }
        if user.last_name:
            fields["lastName"] = user.last_name[:50]
        if phone:
            fields["phone"] = [{"valueTypeId": "WORK", "value": phone}]
        if source:
            fields["sourceDescription"] = source[:200]
        result = await self._post("crm.lead.add", {"fields": fields})
        try:
            return int(result["id"])
        except (TypeError, KeyError, ValueError):
            raise BitrixError("missing_lead_id") from None

    async def update_lead_source(self, lead_id: int, source: str) -> None:
        await self._post("crm.lead.update", {
            "id": lead_id,
            "fields": {"sourceDescription": source[:200]},
        })
