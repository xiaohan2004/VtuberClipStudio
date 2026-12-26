"""OpenAI-compatible AI API client with robust JSON parsing and retries."""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.services.errors import AIServiceError, TaskCancelledError, ValidationError

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def extract_json_payload(raw_text: str) -> Any:
    """Extract JSON object or array from an LLM response string."""
    text = (raw_text or "").strip()
    if not text:
        raise AIServiceError("AI 返回了空内容")

    # Direct parse first
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Try fenced code blocks
    for match in _CODE_FENCE_RE.finditer(text):
        snippet = match.group(1).strip()
        try:
            return json.loads(snippet)
        except json.JSONDecodeError:
            continue

    # Try locating outermost {...} or [...]
    obj_start = text.find("{")
    obj_end = text.rfind("}")
    arr_start = text.find("[")
    arr_end = text.rfind("]")

    candidates: list[str] = []
    if obj_start != -1 and obj_end > obj_start:
        candidates.append(text[obj_start : obj_end + 1])
    if arr_start != -1 and arr_end > arr_start:
        candidates.append(text[arr_start : arr_end + 1])

    for snippet in candidates:
        try:
            return json.loads(snippet)
        except json.JSONDecodeError:
            continue

    raise AIServiceError(f"无法将 AI 输出解析为 JSON：{text[:240]}")


class AIClient:
    """Wrapper around OpenAI-compatible chat completion endpoints."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self._client = None

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        base_url = (self.settings.api_base_url or "").strip()
        model = (self.settings.api_model or "").strip()
        api_key = (self.settings.api_key or "").strip()

        if not base_url:
            raise ValidationError("请先在「设置」中配置 AI API Base URL")
        if not model:
            raise ValidationError("请先在「设置」中配置 AI 模型名称")
        # Local servers (e.g. Ollama) often ignore the API key; OpenAI SDK requires non-empty string.
        is_local = "localhost" in base_url or "127.0.0.1" in base_url
        if not api_key and not is_local:
            raise ValidationError("请先在「设置」中配置 AI API Key")

        try:
            from openai import OpenAI
        except ImportError as exc:
            raise AIServiceError("未安装 openai SDK，请先安装项目依赖。") from exc

        self._client = OpenAI(
            api_key=api_key or "ollama",
            base_url=base_url,
            timeout=max(10, int(self.settings.api_timeout_seconds)),
        )
        return self._client

    def chat_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("任务已取消")
        client = self._ensure_client()
        temp = self.settings.api_temperature if temperature is None else temperature
        try:
            response = client.chat.completions.create(
                model=self.settings.api_model.strip(),
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temp,
            )
        except Exception as exc:
            raise AIServiceError(f"AI API 请求失败: {exc}") from exc

        if not response.choices:
            raise AIServiceError("AI API 未返回任何选项")
        content = response.choices[0].message.content or ""
        return str(content).strip()

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float | None = None,
        max_retries: int = 2,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        client = self._ensure_client()
        temp = self.settings.api_temperature if temperature is None else temperature
        use_json_format = True
        last_error: Exception | None = None

        for attempt in range(max_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise TaskCancelledError("任务已取消")
            kwargs: dict[str, Any] = {
                "model": self.settings.api_model.strip(),
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": temp,
            }
            if use_json_format:
                kwargs["response_format"] = {"type": "json_object"}

            try:
                response = client.chat.completions.create(**kwargs)
                if not response.choices:
                    raise AIServiceError("AI API 未返回任何内容")
                raw = str(response.choices[0].message.content or "")
                return extract_json_payload(raw)
            except TaskCancelledError:
                raise
            except Exception as exc:
                last_error = exc
                err_text = str(exc).lower()
                # Many OpenAI-compatible providers reject response_format=json_object with 400
                if use_json_format and (
                    "response_format" in err_text
                    or "json_object" in err_text
                    or "400" in err_text
                ):
                    use_json_format = False
                    continue
                if attempt < max_retries:
                    time.sleep(1.5 * (attempt + 1))

        raise AIServiceError(f"AI JSON 请求失败: {last_error}") from last_error


def test_connection(settings: AppSettings) -> str:
    """Send a minimal request to verify API endpoint, model, and key."""
    client = AIClient(settings)
    start = time.monotonic()
    reply = client.chat_text(
        "You are a connectivity check. Reply briefly with OK.",
        "Reply with OK",
        temperature=0.0,
    )
    elapsed = time.monotonic() - start
    return f"连接成功 ({elapsed:.1f}s) — 模型回复: {reply[:80]}"
