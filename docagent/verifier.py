"""Weryfikator - deterministyczna bramka jakości. Zero tokenów.

Najtrudniejsza część problemu "agent pisze dokumentację" nie brzmi "jak
wygenerować tekst", a "jak nie wpuścić do repo tekstu, który kłamie".
Zamiast prosić drugi model o ocenę (drogo, niepewnie), sprawdzamy to, co da
się sprawdzić maszynowo:

1. STRUKTURA - żaden istniejący nagłówek nie zniknął.
2. ZAKRES - zmieniły się wyłącznie sekcje z planu.
3. GROUNDING - każda flaga/zmienna/endpoint/URL, który POJAWIŁ SIĘ w README,
   musi istnieć w kodzie. To wyłapuje halucynacje typu `--verbose`, którego
   nikt nie zaimplementował.
4. USUNIĘCIA - to, co zniknęło z kodu, nie może zostać w README.
5. ROZDĘCIE - sekcja nie może spuchnąć kilkukrotnie (model lubi "pomagać").

Błędy `fatal` blokują patch (albo wywołują jedną próbę naprawy). Pozostałe
lądują w raporcie dla człowieka - agent nie udaje, że wszystko jest pewne.
"""
from __future__ import annotations

import re
from typing import Callable

from .models import Section, SectionEdit, Signal, Verdict, VerdictIssue
from .readme_index import parse_sections

RE_FLAG = re.compile(r"(?<![\w-])(--[a-zA-Z][\w-]{1,40})")
RE_ENVVAR = re.compile(r"\b([A-Z][A-Z0-9_]{3,40})\b")
RE_URL = re.compile(r"https?://[^\s\)\]\>\"']+")
RE_ROUTE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[\w/{}:\-.]*)")
RE_CODE_FENCE = re.compile(r"```")

# Słowa pisane wielkimi literami, które nie są zmiennymi środowiskowymi.
ENV_STOPWORDS = {
    "README", "TODO", "NOTE", "WARNING", "JSON", "YAML", "HTTP", "HTTPS",
    "API", "CLI", "SQL", "CSV", "HTML", "URL", "UUID", "MIT", "LICENSE",
    "GET", "POST", "PUT", "PATCH", "DELETE", "PYTHON", "DOCKER", "MAKE",
    "LLM", "RAM", "CPU", "IMPORTANT", "BASH", "SHELL", "GITHUB",
}


def _new_tokens(old: str, new: str, rx: re.Pattern, group: int = 1) -> set[str]:
    """Tokeny obecne w nowym tekście, a nieobecne w starym."""
    before = {m.group(group) for m in rx.finditer(old)}
    after = {m.group(group) for m in rx.finditer(new)}
    return after - before


def verify(old_readme: str, new_readme: str, edits: list[SectionEdit],
           old_sections: list[Section], signals: list[Signal],
           exists_in_code: Callable[[str], bool]) -> Verdict:
    issues: list[VerdictIssue] = []

    # 1. STRUKTURA -------------------------------------------------------
    new_sections = parse_sections(new_readme)
    old_titles = [s.title for s in old_sections if s.level]
    new_titles = [s.title for s in new_sections if s.level]
    lost = [t for t in old_titles if t not in new_titles]
    if lost:
        issues.append(VerdictIssue(
            "structure", f"zniknęły nagłówki: {', '.join(lost[:5])}", fatal=True))

    # 2. ZAKRES ----------------------------------------------------------
    allowed = {e.section_index for e in edits if e.action == "update"}
    created = {e.title for e in edits if e.action == "create"}
    by_title_new = {s.title: s.body for s in new_sections}
    for s in old_sections:
        if s.index in allowed or not s.level:
            continue
        if s.title in by_title_new and by_title_new[s.title].strip() != s.body.strip():
            issues.append(VerdictIssue(
                "scope", f"sekcja '{s.title}' zmieniona poza planem", fatal=True))
    unexpected = [t for t in new_titles if t not in old_titles and t not in created]
    if unexpected:
        issues.append(VerdictIssue(
            "scope", f"nieoczekiwane nowe sekcje: {', '.join(unexpected[:3])}",
            fatal=True))

    # 3. GROUNDING -------------------------------------------------------
    known = {s.name for s in signals} | {s.name.split(" ", 1)[-1] for s in signals}

    for flag in _new_tokens(old_readme, new_readme, RE_FLAG):
        if flag in known or exists_in_code(flag):
            continue
        issues.append(VerdictIssue(
            "grounding", f"flaga {flag} nie istnieje w kodzie", fatal=True))

    for env in _new_tokens(old_readme, new_readme, RE_ENVVAR):
        if env in ENV_STOPWORDS or env in known:
            continue
        if exists_in_code(env):
            continue
        issues.append(VerdictIssue(
            "grounding", f"zmienna {env} nie istnieje w kodzie", fatal=True))

    for m_url in _new_tokens(old_readme, new_readme, RE_URL, group=0):
        if not exists_in_code(m_url):
            issues.append(VerdictIssue(
                "grounding", f"nowy URL {m_url} nie występuje w repo", fatal=True))

    for verb, path in {(m.group(1), m.group(2)) for m in RE_ROUTE.finditer(new_readme)} - \
                      {(m.group(1), m.group(2)) for m in RE_ROUTE.finditer(old_readme)}:
        if f"{verb} {path}" in known or exists_in_code(path):
            continue
        issues.append(VerdictIssue(
            "grounding", f"endpoint {verb} {path} nie istnieje w kodzie", fatal=True))

    # 4. USUNIĘCIA -------------------------------------------------------
    for sig in signals:
        if sig.action != "removed":
            continue
        if sig.name in new_readme and sig.name not in ("", None):
            issues.append(VerdictIssue(
                "stale", f"'{sig.name}' usunięto z kodu, ale zostało w README"))

    # 5. ROZDĘCIE / SANITY ----------------------------------------------
    for e in edits:
        if e.action != "update":
            continue
        old_len = len(old_sections[e.section_index].body.strip())
        new_len = len(e.new_body.strip())
        if old_len > 200 and new_len > old_len * 3:
            issues.append(VerdictIssue(
                "bloat", f"sekcja '{e.title}' spuchła {old_len}->{new_len} znaków"))
        if old_len > 200 and new_len < old_len * 0.4:
            issues.append(VerdictIssue(
                "truncation",
                f"sekcja '{e.title}' skróciła się {old_len}->{new_len} znaków",
                fatal=True))

    if len(RE_CODE_FENCE.findall(new_readme)) % 2:
        issues.append(VerdictIssue("markdown", "niezamknięty blok ```", fatal=True))

    if _has_empty_code_block(new_readme) and not _has_empty_code_block(old_readme):
        issues.append(VerdictIssue(
            "markdown", "pusty blok kodu - przykład użycia został wypatroszony",
            fatal=True))

    return Verdict(ok=not any(i.fatal for i in issues), issues=issues)


def _has_empty_code_block(text: str) -> bool:
    """Blok ``` bez ani jednej niepustej linii w środku.

    Typowa awaria przy usuwaniu: model wywala całą linię z komendą, zamiast
    usunąć z niej jedną flagę - i README zostaje z pustym przykładem użycia.
    """
    lines = text.splitlines()
    fences = [i for i, ln in enumerate(lines) if ln.lstrip().startswith("```")]
    for open_i, close_i in zip(fences[::2], fences[1::2]):
        if not any(lines[j].strip() for j in range(open_i + 1, close_i)):
            return True
    return False


def issues_text(verdict: Verdict) -> str:
    return "\n".join(
        f"- [{'BLOKER' if i.fatal else 'uwaga'}] {i.code}: {i.detail}"
        for i in verdict.issues
    )
