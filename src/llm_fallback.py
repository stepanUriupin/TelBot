from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
LLM_CONFIG_FILE = ROOT / "config" / "llm.json"
KNOWLEDGE_FILE = ROOT / "config" / "knowledge_base.md"
NO_ANSWER = "__NO_ANSWER__"


@dataclass
class LLMResult:
    answer: str | None
    status: str
    diagnostics: dict[str, Any]


class LLMAPIError(RuntimeError):
    def __init__(self, diagnostics: dict[str, Any]) -> None:
        super().__init__("OpenAI API request failed")
        self.diagnostics = diagnostics


def load_llm_config() -> dict[str, Any]:
    config = json.loads(LLM_CONFIG_FILE.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("config/llm.json must contain a JSON object")
    if not isinstance(config.get("enabled"), bool):
        raise ValueError("config/llm.json needs a boolean enabled field")
    if not isinstance(config.get("model"), str) or not config["model"].strip():
        raise ValueError("config/llm.json needs a non-empty model field")
    for key in ("instructions", "order_mapping_instructions"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"config/llm.json needs non-empty {key}")
    if not isinstance(config.get("max_output_tokens"), int):
        raise ValueError("config/llm.json needs an integer max_output_tokens")
    for key in ("max_question_chars", "per_user_requests_per_minute",
                "per_user_requests_per_day", "answer_cache_hours",
                "no_answer_cache_minutes"):
        if not isinstance(config.get(key), int) or config[key] < 1:
            raise ValueError(f"config/llm.json needs a positive integer {key}")
    return config


def load_knowledge() -> str:
    return KNOWLEDGE_FILE.read_text(encoding="utf-8").strip()


def make_cache_key(*, question: str, config: dict[str, Any],
                   knowledge: str, faq: list[dict[str, Any]]) -> str:
    cache_material = json.dumps({
        "question": question,
        "model": config["model"],
        "reasoning_effort": config.get("reasoning_effort", "none"),
        "instructions": config["instructions"],
        "faq": faq,
        "knowledge": knowledge,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(cache_material.encode("utf-8")).hexdigest()


def _extract_text(response: dict[str, Any]) -> str:
    chunks: list[str] = []
    for item in response.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                chunks.append(content["text"])
    return "\n".join(chunks).strip()


def _request_answer(api_key: str, config: dict[str, Any], knowledge: str,
                    faq: list[dict[str, Any]], question: str) -> LLMResult:
    faq_context = "\n\n".join(
        f"Вопрос: {entry.get('question', '')}\nОтвет: {entry.get('answer', '')}"
        for entry in faq
    )
    references = "\n\n".join(
        part for part in (
            "Ответы FAQ:\n" + faq_context if faq_context else "",
            "База знаний:\n" + knowledge if knowledge else "",
        ) if part
    )
    instructions = config["instructions"] + "\n\nМатериалы для ответа:\n" + (
        references or "Дополнительные материалы не предоставлены."
    )
    payload = {
        "model": config["model"],
        "instructions": instructions,
        "input": question,
        "max_output_tokens": config["max_output_tokens"],
        "reasoning": {"effort": config.get("reasoning_effort", "none")},
    }
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=int(config.get("timeout_seconds", 30))) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        error_type = error_code = None
        try:
            error = json.loads(exc.read().decode("utf-8")).get("error", {})
            if isinstance(error, dict):
                error_type = error.get("type")
                error_code = error.get("code")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
        raise LLMAPIError({"http_status": exc.code, "api_error_type": error_type,
                           "api_error_code": error_code}) from None
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        raise LLMAPIError({"connection_error_type": type(reason).__name__}) from None

    text = _extract_text(result)
    output_items = result.get("output", [])
    output_types = []
    refusals = []
    for item in output_items:
        content = item.get("content", []) if isinstance(item, dict) else []
        output_types.append({
            "item_type": item.get("type"),
            "content_types": [part.get("type") for part in content
                              if isinstance(part, dict)],
        })
        for part in content:
            if isinstance(part, dict) and part.get("type") == "refusal":
                refusals.append(part.get("refusal", ""))

    usage = result.get("usage", {})
    response_error = result.get("error")
    if isinstance(response_error, dict):
        response_error = {
            key: response_error.get(key) for key in ("type", "code", "param")
            if response_error.get(key) is not None
        }
    diagnostics: dict[str, Any] = {
        "response_id": result.get("id"),
        "response_status": result.get("status"),
        "incomplete_details": result.get("incomplete_details"),
        "response_error": response_error,
        "output_structure": output_types,
        "refusal_text": refusals or None,
        "token_usage": {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "total_tokens": usage.get("total_tokens"),
        } if isinstance(usage, dict) else None,
        "request_context": {
            "model": config["model"],
            "reasoning_effort": config.get("reasoning_effort", "none"),
            "max_output_tokens": config["max_output_tokens"],
            "faq_entries_count": len(faq),
            "knowledge_chars": len(knowledge),
            "knowledge_sha256": hashlib.sha256(knowledge.encode("utf-8")).hexdigest(),
            "instructions_sha256": hashlib.sha256(
                config["instructions"].encode("utf-8")
            ).hexdigest(),
        },
    }

    if refusals:
        diagnostics["model_output"] = text or None
        diagnostics["outcome_reason"] = "model_returned_refusal"
        return LLMResult(None, "refusal", diagnostics)
    if result.get("status") == "incomplete":
        diagnostics["model_output"] = text or None
        diagnostics["outcome_reason"] = "response_incomplete"
        return LLMResult(None, "incomplete", diagnostics)
    if result.get("status") == "failed":
        diagnostics["outcome_reason"] = "response_failed"
        return LLMResult(None, "failed", diagnostics)
    if not text:
        diagnostics["outcome_reason"] = "no_output_text"
        return LLMResult(None, "empty_output", diagnostics)
    if text.startswith(NO_ANSWER):
        diagnostics["model_output"] = text
        diagnostics["outcome_reason"] = "model_returned_no_answer_marker"
        diagnostics["model_explanation"] = text[len(NO_ANSWER):].lstrip(" :—-\n") or None
        return LLMResult(None, "no_answer", diagnostics)
    diagnostics["outcome_reason"] = "model_returned_answer"
    return LLMResult(text, "answered", diagnostics)


async def answer_question(*, api_key: str, config: dict[str, Any], knowledge: str,
                          faq: list[dict[str, Any]], question: str) -> LLMResult:
    return await asyncio.to_thread(
        _request_answer, api_key, config, knowledge, faq, question
    )


def _request_order_correction(api_key: str, config: dict[str, Any], original: str,
                              parsed: dict[str, str]) -> tuple[dict[str, Any] | None, str]:
    from order_parser import FIELDS

    schema = {
        "type": "object",
        "properties": {field: {"type": "string"} for field in FIELDS},
        "required": list(FIELDS),
        "additionalProperties": False,
    }
    payload = {
        "model": config["model"],
        "instructions": config["order_mapping_instructions"],
        "input": json.dumps({"original_message": original, "parsed_fields": parsed},
                            ensure_ascii=False),
        "max_output_tokens": min(int(config["max_output_tokens"]), 300),
        "reasoning": {"effort": config.get("reasoning_effort", "none")},
        "text": {
            "format": {
                "type": "json_schema",
                "name": "shipment_request_fields",
                "strict": True,
                "schema": schema,
            }
        },
    }
    request = Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=int(config.get("timeout_seconds", 30))) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        error_type = error_code = None
        try:
            error = json.loads(exc.read().decode("utf-8")).get("error", {})
            if isinstance(error, dict):
                error_type = error.get("type")
                error_code = error.get("code")
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
        raise LLMAPIError({"http_status": exc.code, "api_error_type": error_type,
                           "api_error_code": error_code}) from None
    except URLError as exc:
        reason = getattr(exc, "reason", None)
        raise LLMAPIError({"connection_error_type": type(reason).__name__}) from None

    for item in result.get("output", []):
        for content in item.get("content", []) if isinstance(item, dict) else []:
            if isinstance(content, dict) and content.get("type") == "refusal":
                return None, "refusal"
    if result.get("status") == "incomplete":
        return None, "incomplete"
    if result.get("status") != "completed":
        return None, "failed"
    output = _extract_text(result)
    if not output:
        return None, "empty_output"
    try:
        fields = json.loads(output)
    except json.JSONDecodeError:
        return None, "invalid_json"
    if not isinstance(fields, dict):
        return None, "invalid_shape"
    return fields, "completed"


async def correct_order_mapping(*, api_key: str, config: dict[str, Any],
                                original: str, parsed: dict[str, str]
                                ) -> tuple[dict[str, Any] | None, str]:
    return await asyncio.to_thread(
        _request_order_correction, api_key, config, original, parsed
    )
