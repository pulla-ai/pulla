"""Injectable chat models. No Agent SDK import.

The live client talks to an Anthropic-compatible HTTP endpoint. API keys are
read from already-set process environment variables and are never logged or
returned. This module does not open or source a .env file.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from uuid import uuid4

from pulla.harness.session import ModelTurn, ToolCall


BASELINE_MODEL = "deepseek-v4.1-flash"
BASELINE_URL = "https://api.deepseek.com/anthropic"


def default_model_for(base_url):
    if urlsplit(base_url).hostname == "api.deepseek.com":
        return BASELINE_MODEL
    return "claude-sonnet-4-20250514"


def model_from_environ(environ=None):
    """Return a live model if a key is present, otherwise None.

    Recognised variables (already set in the process, never loaded from a file):
    ANTHROPIC_API_KEY or PULLA_API_KEY, ANTHROPIC_BASE_URL, ANTHROPIC_MODEL or PULLA_MODEL.
    """
    env = environ if environ is not None else os.environ
    key = (
        env.get("PULLA_API_KEY")
        or env.get("ANTHROPIC_API_KEY")
        or env.get("PULLA_AUTH_TOKEN")
        or env.get("ANTHROPIC_AUTH_TOKEN")
        or ""
    )
    if not key:
        return None
    base = env.get("ANTHROPIC_BASE_URL") or env.get("PULLA_BASE_URL") or "https://api.anthropic.com"
    model = env.get("PULLA_MODEL") or env.get("ANTHROPIC_MODEL") or default_model_for(base)
    return AnthropicCompatibleModel(api_key=key, base_url=base, model=model)


class AnthropicCompatibleModel:
    def __init__(self, *, api_key: str, base_url: str, model: str, timeout: int = 60):
        if not api_key:
            raise ValueError("缺少 API Key")
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def complete(self, messages, *, system: str, tools: list[dict]) -> ModelTurn:
        payload = {
            "model": self.model,
            "max_tokens": 4096,
            "system": system,
            "messages": _to_anthropic_messages(messages),
        }
        if tools:
            payload["tools"] = [
                {
                    "name": item["name"],
                    "description": item.get("description") or item["name"],
                    "input_schema": item.get("input_schema")
                    or {"type": "object", "additionalProperties": True},
                }
                for item in tools
            ]
        url = self.base_url + "/v1/messages"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=_headers(self.base_url, self._api_key),
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            exc.read()  # drain, but do not surface the body (it may echo request metadata)
            raise RuntimeError(f"模型接口返回 {exc.code}") from None
        return _from_anthropic(body)


def _to_anthropic_messages(messages: list[dict]) -> list[dict]:
    converted = []
    tool_buffers = []
    for item in messages:
        role = item.get("role")
        if role == "user":
            converted.append({"role": "user", "content": item.get("content") or ""})
        elif role == "assistant":
            content = []
            if item.get("content"):
                content.append({"type": "text", "text": item["content"]})
            for call in item.get("tool_calls") or []:
                content.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id") or str(uuid4()),
                        "name": call["name"],
                        "input": call.get("arguments") or {},
                    }
                )
            if content:
                converted.append({"role": "assistant", "content": content})
        elif role == "tool":
            tool_buffers.append(
                {
                    "type": "tool_result",
                    "tool_use_id": item.get("tool_call_id") or "",
                    "content": _tool_content(item.get("content")),
                }
            )
            continue
        if tool_buffers and role != "tool":
            converted.append({"role": "user", "content": tool_buffers})
            tool_buffers = []
    if tool_buffers:
        converted.append({"role": "user", "content": tool_buffers})
    return converted


def _tool_content(content) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


def _from_anthropic(body: dict) -> ModelTurn:
    text_parts = []
    calls = []
    for block in body.get("content") or []:
        if block.get("type") == "text":
            text_parts.append(block.get("text") or "")
        elif block.get("type") == "tool_use":
            calls.append(
                ToolCall(
                    name=block.get("name") or "",
                    arguments=block.get("input") or {},
                    id=block.get("id") or "",
                )
            )
    return ModelTurn(text="".join(text_parts), tool_calls=calls)


def _headers(base_url: str, api_key: str) -> dict[str, str]:
    headers = {
        "content-type": "application/json",
        "anthropic-version": "2023-06-01",
    }
    lowered = (base_url or "").lower()
    # Volcengine Ark Agent/Coding Plan authenticate Claude-compatible
    # clients with a bearer token. Official Anthropic still uses x-api-key.
    if "volces.com" in lowered or "/api/plan" in lowered or "/api/coding" in lowered:
        headers["authorization"] = "Bearer " + api_key
    else:
        headers["x-api-key"] = api_key
    return headers
