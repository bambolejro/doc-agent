"""Krok 1: mapowanie zmian na sekcje README (LLM #1, tani model).

Wejście do modelu to ~300-800 tokenów (lista faktów + spis sekcji), wyjście
~150 tokenów JSON-a. To jedyne wywołanie, które "widzi" całe README - i widzi
je w formie streszczonego spisu, nie pełnej treści.

Przed wywołaniem modelu działa jeszcze tańsza bramka: jeśli ekstraktor nie
znalazł ani jednego sygnału i diff jest mały, kończymy z decyzją "bez zmian"
bez żadnego wywołania LLM. Na typowym repo to większość commitów.
"""
from __future__ import annotations

from . import prompts
from .config import MODEL_PLANNER, Config
from .llm.base import LLMProvider
from .models import Plan, Section, SectionPlan, Signal
from .readme_index import outline

# Poniżej tego progu diff bez sygnałów uznajemy za nieistotny dla dokumentacji.
NO_SIGNAL_DIFF_THRESHOLD = 1_200


def should_call_llm(signals: list[Signal], diff_chars: int) -> tuple[bool, str]:
    if signals:
        return True, ""
    if diff_chars < NO_SIGNAL_DIFF_THRESHOLD:
        return False, ("brak sygnałów dokumentacyjnych w diffie "
                       f"({diff_chars} znaków) - pominięto wywołanie modelu")
    # Duża zmiana bez rozpoznanych sygnałów: wolimy zapytać model niż przegapić.
    return True, ""


def build_plan(provider: LLMProvider, signals: list[Signal],
               sections: list[Section], commit_messages: list[str],
               cfg: Config, fallback_diff: str = "",
               repo_name: str = "") -> tuple[Plan, str]:
    """Zwraca (plan, model_użyty). Model 'none' oznacza decyzję bez LLM."""
    user = prompts.planner_user(
        signals=signals,
        sections_outline=outline(sections),
        commit_messages=commit_messages,
        fallback_diff=fallback_diff,
        repo_name=repo_name,
    )
    resp = provider.complete(
        system=prompts.PLANNER_SYSTEM,
        user=user,
        model=MODEL_PLANNER,
        max_tokens=1024,
        prefill="{",
        task="plan",
    )
    data = resp.json()
    plans: list[SectionPlan] = []
    for raw in data.get("sections", [])[: cfg.budget.max_sections_per_run]:
        action = raw.get("action", "update")
        if action == "skip":
            continue
        idx = int(raw.get("section_index", -1))
        if action == "update" and not (0 <= idx < len(sections)):
            # Model wskazał nieistniejącą sekcję - traktujemy jako "utwórz".
            action = "create"
        plans.append(SectionPlan(
            section_index=idx,
            action=action,
            instruction=raw.get("instruction", "").strip(),
            signal_keys=list(raw.get("signal_keys", [])),
            new_title=(raw.get("new_title") or None),
        ))
    plan = Plan(
        needs_update=bool(data.get("needs_update")) and bool(plans),
        rationale=str(data.get("rationale", ""))[:300],
        sections=plans,
    )
    return plan, resp.model


def signals_for(plan_item: SectionPlan, signals: list[Signal]) -> list[Signal]:
    """Do writera trafiają tylko fakty przypisane do danej sekcji.

    Jeśli planner nie podał kluczy (albo podał śmieci), spadamy na wszystkie
    sygnały - lepiej dać writerowi za dużo kontekstu niż za mało.
    """
    if not plan_item.signal_keys:
        return signals
    wanted = set(plan_item.signal_keys)
    picked = [s for s in signals if s.key() in wanted]
    return picked or signals
