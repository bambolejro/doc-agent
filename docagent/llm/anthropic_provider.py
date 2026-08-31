"""Provider Anthropic - czysty stdlib (urllib), bez zależności zewnętrznych.

Dlaczego bez SDK: agent ma odpalać się w CI, gdzie każde `pip install`
to sekundy startu. Messages API to jedno POST-owe wywołanie, więc urllib
wystarcza. Jeśli w środowisku jest pakiet `anthropic`, użyjemy go
(daje retry/backoff za darmo).

Optymalizacje tokenowe zaszyte tutaj:
* prompt caching (`cache_control: ephemeral`) na system promptcie - system
  jest stały między wywołaniami i między PR-ami, więc po pierwszym trafieniu
  płacimy za niego ~10% ceny;
* `prefill` - wymuszamy start odpowiedzi od `{`, co eliminuje gadanie modelu
  przed JSON-em (mniej tokenów wyjściowych, brak parsowania preambuł).
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from .base import LLMProvider, LLMResponse

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key: str | None = None, timeout: float = 60.0,
                 max_retries: int = 2) -> None:
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("brak ANTHROPIC_API_KEY")
        self.timeout = timeout
        self.max_retries = max_retries

    def complete(self, *, system: str, user: str, model: str,
                 max_tokens: int = 1024, temperature: float = 0.0,
                 prefill: str | None = None, task: str = "generic",
                 cache_system: bool = True) -> LLMResponse:
        system_block = [{"type": "text", "text": system}]
        if cache_system:
            system_block[0]["cache_control"] = {"type": "ephemeral"}

        messages = [{"role": "user", "content": user}]
        if prefill:
            messages.append({"role": "assistant", "content": prefill})

        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_block,
            "messages": messages,
        }
        req = urllib.request.Request(
            API_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "content-type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": API_VERSION,
            },
            method="POST",
        )

        started = time.perf_counter()
        body = self._send_with_retry(req)
        latency = time.perf_counter() - started

        text = "".join(
            block.get("text", "") for block in body.get("content", [])
            if block.get("type") == "text"
        )
        if prefill:
            text = prefill + text
        usage = body.get("usage", {})
        return LLMResponse(
            text=text,
            model=body.get("model", model),
            input_tokens=usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_input_tokens=usage.get("cache_read_input_tokens", 0),
            latency_s=latency,
            raw=body,
        )

    def _send_with_retry(self, req) -> dict:
        delay = 1.0
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300]
                last = RuntimeError(f"HTTP {exc.code}: {detail}")
                if exc.code not in (429, 500, 502, 503, 529):
                    raise last from exc
            except urllib.error.URLError as exc:
                last = RuntimeError(f"sieć: {exc}")
            if attempt < self.max_retries:
                time.sleep(delay)
                delay *= 2
        raise last or RuntimeError("nieznany błąd API")
