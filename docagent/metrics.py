"""Raport z uruchomienia: koszt, tokeny, czas na etap.

Wymóg niefunkcjonalny "szybkość i utylizacja tokenów" jest bezwartościowy,
jeśli się go nie mierzy. Agent po każdym uruchomieniu wypisuje własne
metryki - to samo trafia do komentarza PR i do artefaktu CI, więc regresję
kosztową widać od razu.
"""
from __future__ import annotations

from .config import PRICES
from .models import RunResult
from .triage import triage_stats


def cost_usd(per_call: list[dict]) -> float:
    total = 0.0
    for call in per_call:
        price_in, price_out = PRICES.get(call.get("model", ""), (0.0, 0.0))
        # Tokeny odczytane z cache'u kosztują ~10% ceny wejścia.
        total += call.get("in", 0) / 1e6 * price_in
        total += call.get("cached_in", 0) / 1e6 * price_in * 0.1
        total += call.get("out", 0) / 1e6 * price_out
    return total


def report(result: RunResult, mode: str) -> str:
    u = result.usage
    stats = triage_stats(result.files) if result.files else {}
    lines = [
        "=" * 64,
        f"docagent  [{mode}]  ->  {'ZMIANA' if result.changed else 'bez zmian'}",
        "=" * 64,
        f"powód: {result.reason}",
    ]

    if stats:
        lines.append(
            f"pliki: {stats['total']} zmienionych | {stats['relevant']} istotnych "
            f"| {stats['ignored']} odrzuconych przez triage | {stats['docs']} docs"
        )
        lines.append(f"diff wysłany do analizy: {stats['diff_chars']} znaków")

    if result.signals:
        lines.append(f"sygnały ({len(result.signals)}):")
        for s in result.signals[:12]:
            lines.append(f"  [w{s.weight}] {s.kind.value:12} {s.action:8} {s.name}")
        if len(result.signals) > 12:
            lines.append(f"  ... i {len(result.signals) - 12} więcej")

    if result.plan:
        lines.append(f"plan: {result.plan.rationale}")
        for p in result.plan.sections:
            target = (f"sekcja #{p.section_index}" if p.action == "update"
                      else f"nowa sekcja '{p.new_title}'")
            lines.append(f"  {p.action:6} {target}: {p.instruction[:90]}")

    if result.verdict and result.verdict.issues:
        lines.append("weryfikator:")
        for issue in result.verdict.issues[:8]:
            tag = "BLOKER" if issue.fatal else "uwaga "
            lines.append(f"  {tag} {issue.code}: {issue.detail}")
    elif result.verdict:
        lines.append("weryfikator: OK (struktura, zakres, grounding)")

    cost = cost_usd(u.per_call)
    lines += [
        "-" * 64,
        f"wywołania LLM: {u.calls}   cache hits: {u.cache_hits}",
        f"tokeny: {u.input_tokens} in / {u.output_tokens} out "
        f"({u.cached_input_tokens} in z cache promptu)",
        f"koszt: ${cost:.4f}",
        f"czas LLM: {u.latency_s:.2f}s | etapy: " +
        ", ".join(f"{k}={v}s" for k, v in result.stage_timings.items()),
    ]
    if u.per_call:
        for call in u.per_call:
            lines.append(
                f"  - {call['task']:6} {call['model']:28} "
                f"{call['in']:>6} in / {call['out']:>5} out  {call['latency_s']}s")
    lines.append("=" * 64)
    return "\n".join(lines)


def pr_comment(result: RunResult, readme: str = "README.md") -> str:
    """Markdown do wklejenia jako komentarz w PR."""
    if not result.changed:
        head = f"### 📗 docagent: `{readme}` nie wymaga zmian\n\n{result.reason}"
        return head
    facts = "\n".join(
        f"- `{s.name}` ({s.kind.value}, {s.action})" for s in result.signals[:10])
    warn = ""
    if result.verdict and result.verdict.issues:
        warn = "\n\n**Uwagi weryfikatora:**\n" + "\n".join(
            f"- {i.code}: {i.detail}" for i in result.verdict.issues[:5])
    cost = cost_usd(result.usage.per_call)
    return (
        f"### 📝 docagent proponuje aktualizację `{readme}`\n\n"
        f"{result.reason}\n\n"
        f"**Wykryte zmiany w kodzie:**\n{facts}\n\n"
        f"<details><summary>Proponowany patch</summary>\n\n"
        f"```diff\n{result.diff}\n```\n\n</details>"
        f"{warn}\n\n"
        f"<sub>{result.usage.calls} wywołań LLM · "
        f"{result.usage.input_tokens}+{result.usage.output_tokens} tokenów · "
        f"${cost:.4f} · {result.usage.latency_s:.1f}s</sub>"
    )
