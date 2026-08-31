"""Kontrakt providera LLM.

Celowo minimalny: jedna metoda `complete`. Dzięki temu da się podstawić
MockProvider (demo bez klucza API, testy deterministyczne) albo dowolnego
innego dostawcę bez zmian w pipeline.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


@dataclass
class LLMResponse:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    latency_s: float = 0.0
    raw: dict = field(default_factory=dict)

    def json(self) -> dict:
        """Parsuje odpowiedź jako JSON, tolerując otoczkę (```json ... ```).

        Otoczkę zdejmujemy TYLKO gdy obejmuje całą odpowiedź. Wcześniejsza
        wersja szukała ``` gdziekolwiek - i przy odpowiedzi zawierającej
        fragment dokumentacji z blokiem ```bash wycinała środek tego bloku
        zamiast JSON-a.
        """
        text = self.text.strip()
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
        if fence:
            text = fence.group(1).strip()
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1:
            raise ValueError(f"brak JSON w odpowiedzi modelu: {text[:200]!r}")
        return json.loads(text[start:end + 1])


class LLMProvider:
    name = "base"

    def complete(self, *, system: str, user: str, model: str,
                 max_tokens: int = 1024, temperature: float = 0.0,
                 prefill: str | None = None, task: str = "generic",
                 cache_system: bool = True) -> LLMResponse:
        raise NotImplementedError


class BudgetExceeded(RuntimeError):
    pass


class MeteredProvider(LLMProvider):
    """Dekorator: liczy wywołania/tokeny i pilnuje twardego budżetu.

    Agent w CI musi mieć sufit kosztowy - bez tego jeden patologiczny PR
    (np. migracja 300 plików) potrafi wygenerować rachunek.
    """

    def __init__(self, inner: LLMProvider, budget) -> None:
        self.inner = inner
        self.budget = budget
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.latency_s = 0.0
        self.log: list[dict] = []

    @property
    def name(self) -> str:  # type: ignore[override]
        return self.inner.name

    def complete(self, **kwargs) -> LLMResponse:
        if self.calls >= self.budget.max_llm_calls:
            raise BudgetExceeded(
                f"limit {self.budget.max_llm_calls} wywołań LLM wyczerpany")
        if self.input_tokens > self.budget.max_input_tokens:
            raise BudgetExceeded("limit tokenów wejściowych wyczerpany")
        resp = self.inner.complete(**kwargs)
        self.calls += 1
        self.input_tokens += resp.input_tokens
        self.output_tokens += resp.output_tokens
        self.cached_input_tokens += resp.cached_input_tokens
        self.latency_s += resp.latency_s
        self.log.append({
            "task": kwargs.get("task", "generic"),
            "model": resp.model,
            "in": resp.input_tokens,
            "out": resp.output_tokens,
            "cached_in": resp.cached_input_tokens,
            "latency_s": round(resp.latency_s, 3),
        })
        return resp
