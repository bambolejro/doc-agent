"""Warstwa dostępu do modeli + wybór providera."""
from __future__ import annotations

import os

from .base import BudgetExceeded, LLMProvider, LLMResponse, MeteredProvider
from .mock_provider import MockProvider

__all__ = ["LLMProvider", "LLMResponse", "MeteredProvider", "MockProvider",
           "BudgetExceeded", "build_provider"]


def build_provider(kind: str = "auto") -> LLMProvider:
    """`auto` = prawdziwy model, jeśli jest klucz; inaczej atrapa.

    Dzięki temu `docagent run` działa od razu po sklonowaniu repo, a dołożenie
    klucza w env podmienia backend bez żadnej flagi.
    """
    if kind == "mock":
        return MockProvider()
    if kind in ("auto", "anthropic"):
        if os.getenv("ANTHROPIC_API_KEY"):
            from .anthropic_provider import AnthropicProvider

            return AnthropicProvider()
        if kind == "anthropic":
            raise RuntimeError("provider=anthropic, ale brak ANTHROPIC_API_KEY")
        return MockProvider()
    raise ValueError(f"nieznany provider: {kind}")
