"""Orkiestracja agenta - tu widać cały przepływ w jednym miejscu.

    git --name-status        (I/O, ~10 ms)
        v
    Gate 0: triage          (regex, 0 tokenów)   <- odrzuca 60-90% diffu
        v
    git diff (tylko istotne pliki)
        v
    Gate 1: ekstrakcja faktów (regex/AST, 0 tokenów)
        v
    Gate 2: brak faktów + mały diff -> KONIEC bez LLM
        v
    LLM #1 planner  (Haiku, fakty + spis sekcji)   ~600 tok in / 150 out
        v
    LLM #2 writer   (Sonnet, 1 wywołanie na sekcję, równolegle)
        v
    Weryfikator     (0 tokenów) -> ewentualnie 1 próba naprawy
        v
    patch README + raport (propose | apply)

Świadoma decyzja: to jest pipeline z dwoma wywołaniami modelu, a nie pętla
ReAct z narzędziami. Zadanie jest wąskie i dobrze zdefiniowane, więc pętla
"model decyduje, co zrobić" kupiłaby nam tylko nieprzewidywalny koszt
i latencję. Agentowość jest tu w miejscach, gdzie ma wartość: decyzja
CZY dokumentacja wymaga zmiany, decyzja GDZIE, oraz samokrytyka
(weryfikator -> naprawa).
"""
from __future__ import annotations

import os
import time

from . import __version__, planner, writer
from .cache import Cache
from .config import Config
from .git_source import (ChangeSet, collect_changeset, file_content, load_diffs,
                         tracked_files)
from .llm import build_provider
from .llm.base import BudgetExceeded, MeteredProvider
from .models import Relevance, RunResult, Signal, Usage
from .readme_index import parse_sections, readme_hash, render, unified_diff
from .signals import extract
from .triage import classify, drop_cosmetic, relevant_paths, triage_stats
from .verifier import issues_text, verify


class Stopwatch:
    def __init__(self) -> None:
        self.marks: dict[str, float] = {}
        self._t = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.marks[name] = round(now - self._t, 4)
        self._t = now


def _grounding_checker(cfg: Config, cs: ChangeSet):
    """Buduje funkcję 'czy ten token istnieje w kodzie?' - dla weryfikatora.

    Najpierw szukamy w treści zmienionych plików (mamy je pod ręką), a dopiero
    potem, leniwie, w całym repo. Cały korpus repo wczytujemy raz i tylko gdy
    naprawdę trzeba - żeby nie płacić I/O za każde uruchomienie.
    """
    hot = []
    for f in cs.files:
        if f.relevance is Relevance.DOC_RELEVANT:
            hot.append(file_content(cfg.repo, cs.head, f.path))
    hot_text = "\n".join(hot)
    state: dict[str, str | None] = {"all": None}

    def exists(token: str) -> bool:
        if token in hot_text:
            return True
        if state["all"] is None:
            chunks = []
            for path in tracked_files(cfg.repo, cs.head)[:400]:
                if path.endswith((".png", ".jpg", ".pdf", ".lock", ".parquet")):
                    continue
                chunks.append(file_content(cfg.repo, cs.head, path))
            state["all"] = "\n".join(chunks)
        return token in (state["all"] or "")

    return exists


def _fallback_diff(cs: ChangeSet, limit: int = 2_500) -> str:
    """Skrócony diff dla plannera, gdy ekstraktor nic nie znalazł."""
    parts = []
    used = 0
    for f in cs.files:
        if f.relevance is not Relevance.DOC_RELEVANT or not f.diff:
            continue
        head = f.diff[: max(0, limit - used)]
        if not head:
            break
        parts.append(f"--- {f.path}\n{head}")
        used += len(head)
    return "\n".join(parts)


def run(cfg: Config) -> RunResult:
    sw = Stopwatch()
    provider = MeteredProvider(build_provider(cfg.provider), cfg.budget)
    cache = Cache(os.path.join(cfg.repo, cfg.cache_dir), enabled=cfg.use_cache)

    # --- 1. zmiany w repo ----------------------------------------------
    cs = collect_changeset(cfg.repo, cfg.base, cfg.head)
    sw.lap("git_status")

    # --- 2. Gate 0: triage ---------------------------------------------
    classify(cs, cfg)
    paths = relevant_paths(cs.files, cfg.budget.max_files)
    load_diffs(cfg.repo, cs, paths, cfg.budget.max_diff_chars_per_file)
    drop_cosmetic(cs.files)
    stats = triage_stats(cs.files)
    sw.lap("triage")

    readme_path = cfg.readme_path
    old_readme = ""
    if os.path.exists(readme_path):
        with open(readme_path, encoding="utf-8") as fh:
            old_readme = fh.read()
    sections = parse_sections(old_readme)

    # --- 3. cache całego uruchomienia ----------------------------------
    # Wersja agenta jest częścią klucza: zmiana promptów albo pipeline'u musi
    # unieważniać stare wyniki, inaczej po deployu czytalibyśmy decyzje
    # podjęte przez poprzednią wersję.
    run_key = Cache.key("run", __version__, cs.fingerprint,
                        readme_hash(old_readme), cfg.mode, provider.name)
    cached = cache.get(run_key)
    if cached is not None:
        result = RunResult(
            changed=cached["changed"], reason=cached["reason"] + " (z cache)",
            old_readme=old_readme, new_readme=cached["new_readme"],
            diff=cached["diff"],
            usage=Usage(cache_hits=1, latency_s=0.0),
            stage_timings=sw.marks,
        )
        if result.changed and cfg.mode == "apply":
            _write_readme(readme_path, result.new_readme)
        return result

    # --- 4. Gate 1: ekstrakcja faktów ----------------------------------
    signals: list[Signal] = extract(cs.files)
    sw.lap("signals")

    # --- 5. Gate 2: decyzja bez LLM ------------------------------------
    call, why = planner.should_call_llm(signals, stats["diff_chars"])
    if not call:
        return RunResult(changed=False, reason=why, old_readme=old_readme,
                         signals=signals, files=cs.files,
                         usage=_usage(provider), stage_timings=sw.marks)

    if not old_readme.strip():
        return RunResult(
            changed=False,
            reason=f"brak pliku {cfg.readme} - agent aktualizuje, nie tworzy od zera",
            old_readme="", signals=signals, files=cs.files,
            usage=_usage(provider), stage_timings=sw.marks)

    # --- 6. LLM #1: plan -----------------------------------------------
    fb = "" if signals else _fallback_diff(cs)
    try:
        plan, _ = planner.build_plan(
            provider, signals, sections, cs.commit_messages, cfg,
            fallback_diff=fb, repo_name=os.path.basename(os.path.abspath(cfg.repo)))
    except BudgetExceeded as exc:
        return RunResult(changed=False, reason=f"budżet: {exc}",
                         old_readme=old_readme, signals=signals, files=cs.files,
                         usage=_usage(provider), stage_timings=sw.marks)
    sw.lap("plan")

    if not plan.needs_update:
        # Najczęstszy wynik w normalnym repo - warto go zapamiętać, żeby rerun
        # CI na tym samym PR nie płacił nawet za plannera.
        reason = plan.rationale or "planner: README jest aktualne"
        cache.put(run_key, {"changed": False, "reason": reason,
                            "new_readme": old_readme, "diff": ""})
        return RunResult(changed=False, reason=reason,
                         old_readme=old_readme, plan=plan, signals=signals,
                         files=cs.files, usage=_usage(provider),
                         stage_timings=sw.marks)

    # --- 7. LLM #2: treść sekcji (równolegle) --------------------------
    try:
        edits, _ = writer.write_sections(provider, plan, sections, signals, cfg)
    except BudgetExceeded as exc:
        return RunResult(changed=False, reason=f"budżet: {exc}",
                         old_readme=old_readme, plan=plan, signals=signals,
                         files=cs.files, usage=_usage(provider),
                         stage_timings=sw.marks)
    sw.lap("write")

    if not edits:
        return RunResult(changed=False, reason="writer nie zwrócił treści",
                         old_readme=old_readme, plan=plan, signals=signals,
                         files=cs.files, usage=_usage(provider),
                         stage_timings=sw.marks)

    # --- 8. patch + weryfikacja (z jedną próbą naprawy) ----------------
    exists_in_code = _grounding_checker(cfg, cs)
    new_readme = render(sections, edits, old_readme)
    verdict = verify(old_readme, new_readme, edits, sections, signals, exists_in_code)

    retries = cfg.verify_retries
    while not verdict.ok and retries > 0:
        problems = issues_text(verdict)
        try:
            edits = [writer.repair(provider, e, problems, cfg) for e in edits]
        except BudgetExceeded:
            break          # brak budżetu na naprawę - zgłaszamy odrzucenie
        new_readme = render(sections, edits, old_readme)
        verdict = verify(old_readme, new_readme, edits, sections, signals,
                         exists_in_code)
        retries -= 1
    sw.lap("verify")

    diff = unified_diff(old_readme, new_readme, cfg.readme)
    changed = bool(diff.strip()) and verdict.ok

    reason = plan.rationale or "zaktualizowano dokumentację"
    if not verdict.ok:
        reason = "patch odrzucony przez weryfikator: " + \
                 "; ".join(i.detail for i in verdict.fatal[:3])

    if changed and cfg.mode == "apply":
        _write_readme(readme_path, new_readme)

    result = RunResult(
        changed=changed, reason=reason, old_readme=old_readme,
        new_readme=new_readme if changed else old_readme,
        diff=diff if changed else "", plan=plan, signals=signals,
        files=cs.files, verdict=verdict, usage=_usage(provider),
        stage_timings=sw.marks,
    )
    cache.put(run_key, {"changed": result.changed, "reason": result.reason,
                        "new_readme": result.new_readme, "diff": result.diff})
    return result


def _write_readme(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _usage(provider: MeteredProvider) -> Usage:
    return Usage(calls=provider.calls, input_tokens=provider.input_tokens,
                 output_tokens=provider.output_tokens,
                 cached_input_tokens=provider.cached_input_tokens,
                 latency_s=round(provider.latency_s, 3),
                 per_call=list(provider.log))


def usage_log(provider: MeteredProvider) -> list[dict]:
    return provider.log
