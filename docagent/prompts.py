"""Prompty. Trzymane osobno, bo to najczęściej zmieniany element systemu.

Konwencje, które mają znaczenie dla kosztu i jakości:

* System prompt jest STAŁY (żadnych wstawek z konkretnego PR) - dzięki temu
  prompt caching trafia w cache przy każdym uruchomieniu.
* Cała zmienna część jest w wiadomości użytkownika, w sekcjach `## NAZWA`,
  co pozwala też atrapie modelu czytać ten sam format.
* Wymagamy JSON-a i wymuszamy prefill `{` - model nie pisze wstępu.
* Zasada "no invention": model może opisywać wyłącznie fakty z listy FACTS.
  To pierwsza linia obrony przed halucynacją; druga to weryfikator.
"""
from __future__ import annotations

from .models import Section, Signal

PLANNER_SYSTEM = """\
Jesteś modułem planującym w agencie utrzymującym dokumentację repozytorium.

Wejście: lista FAKTÓW wyekstrahowanych ze zmian w kodzie oraz SPIS SEKCJI \
pliku README (numer, poziom nagłówka, tytuł, skrócone streszczenie).

Zadanie: zdecyduj, które sekcje README wymagają zmiany, i sformułuj dla \
każdej krótką instrukcję. NIE piszesz treści dokumentacji.

Zasady:
1. Domyślna odpowiedź to "nie trzeba nic zmieniać". Zmieniaj tylko wtedy, \
gdy fakt sprawia, że README jest NIEPRAWDZIWE albo NIEKOMPLETNE dla \
użytkownika (nowa flaga, nowa zmienna środowiskowa, nowy endpoint, nowa \
zależność, usunięta funkcja, zmieniony sposób uruchomienia).
2. Refaktory, zmiany wewnętrzne, testy, typowanie, przenoszenie kodu \
NIE wymagają zmian w README.
3. Wybieraj najwęższą możliwą sekcję. Maksymalnie 4 sekcje na jedno \
uruchomienie - jeśli kandydatów jest więcej, wybierz najważniejsze.
4. Nową sekcję (action="create") twórz tylko, gdy żadna istniejąca się nie \
nadaje.
5. instruction to 1-2 zdania, konkret: co dopisać, co usunąć, co poprawić.

Odpowiadasz WYŁĄCZNIE obiektem JSON:
{"needs_update": bool, "rationale": "1 zdanie",
 "sections": [{"section_index": int, "action": "update"|"create",
               "new_title": "tylko dla create", "instruction": str,
               "signal_keys": [str]}]}
"""

WRITER_SYSTEM = """\
Jesteś redaktorem dokumentacji technicznej. Przepisujesz JEDNĄ sekcję pliku \
README zgodnie z instrukcją, na podstawie podanych FAKTÓW.

Zasady bezwzględne:
1. Zwracasz wyłącznie treść tej sekcji - BEZ nagłówka sekcji, bez komentarzy \
o tym, co zmieniłeś, bez otoczki markdown wokół całości.
2. Nie wolno Ci wymyślać nazw flag, zmiennych, endpointów, poleceń ani \
wartości domyślnych. Używasz dokładnie tych nazw, które są w FACTS. Jeśli \
nie znasz opisu czegoś, napisz zwięzły, ostrożny opis wynikający z nazwy \
i kontekstu z FACTS.
3. Zachowujesz styl, język (polski/angielski) i konwencje formatowania \
istniejącej sekcji: ten sam typ listy, ta sama forma bloków kodu, ta sama \
osoba gramatyczna.
4. Zmieniasz minimum: nie przepisujesz akapitów, których instrukcja nie \
dotyczy. Nie usuwasz treści niezwiązanych z instrukcją.
5. Bez zdań marketingowych i bez "as you can see". Piszesz jak dokumentacja.
"""


WRITER_BATCH_SYSTEM = WRITER_SYSTEM + """
Tym razem dostajesz KILKA sekcji naraz. Obowiązują te same zasady dla każdej
z nich osobno. Odpowiadasz WYŁĄCZNIE obiektem JSON:
{"sections": [{"index": <numer z nagłówka SECTION>, "body": "<nowa treść>"}]}
Sekcję, która nie wymaga zmiany, pomiń w odpowiedzi.
"""


def format_signals(signals: list[Signal], with_context: bool = True) -> str:
    """Zwarta reprezentacja faktów - ~15 tokenów na fakt."""
    rows = []
    for s in signals:
        row = f"- [w{s.weight}] {s.kind.value} {s.action} `{s.name}` ({s.file})"
        if with_context and s.context:
            row += f" :: {s.context}"
        rows.append(row)
    return "\n".join(rows) if rows else "(brak)"


def planner_user(signals: list[Signal], sections_outline: str,
                 commit_messages: list[str], fallback_diff: str = "",
                 repo_name: str = "") -> str:
    commits = "\n".join(f"- {m.splitlines()[0][:120]}"
                        for m in commit_messages[:5]) or "(brak)"
    parts = [
        f"## REPO\n{repo_name or '(nieznane)'}",
        f"## SIGNALS\n{format_signals(signals)}",
        f"## README_OUTLINE\n{sections_outline}",
        f"## COMMITS\n{commits}",
    ]
    if fallback_diff:
        parts.append(
            "## DIFF_EXCERPT\n"
            "(ekstraktor nie znalazł jednoznacznych faktów - oto skrócony diff)\n"
            f"{fallback_diff}"
        )
    parts.append("## OUTPUT\nZwróć JSON zgodny ze schematem z instrukcji systemowej.")
    return "\n\n".join(parts)


def writer_user(section: Section | None, instruction: str,
                signals: list[Signal], new_title: str | None = None,
                readme_style_hint: str = "") -> str:
    if section is not None:
        head = (f"## TARGET_SECTION\nindex: {section.index}\n"
                f"title: {section.title}\nlevel: {section.level}")
        body = f"## CURRENT_SECTION_BODY\n{section.body.strip() or '(pusta)'}"
    else:
        head = f"## TARGET_SECTION\nnowa sekcja\ntitle: {new_title}\nlevel: 2"
        body = "## CURRENT_SECTION_BODY\n(pusta)"

    parts = [head, body, f"## INSTRUCTION\n{instruction}",
             f"## FACTS\n{format_signals(signals)}"]
    if readme_style_hint:
        parts.append(f"## STYLE_HINT\n{readme_style_hint}")
    parts.append("## OUTPUT\nZwróć wyłącznie nową treść sekcji (markdown).")
    return "\n\n".join(parts)


def writer_batch_user(jobs: list[tuple[int, str, str, str, list[Signal]]],
                      readme_style_hint: str = "") -> str:
    """jobs: (index, tytuł, instrukcja, obecna treść, fakty).

    Kilka małych sekcji w jednym wywołaniu: instrukcja systemowa i wskazówki
    stylu liczą się raz, nie N razy. Przy dużych sekcjach opłaca się odwrotnie
    (patrz writer.write_sections) - stąd decyzja jest adaptacyjna.
    """
    blocks = []
    for index, title, instruction, body, sigs in jobs:
        blocks.append(
            f"### SECTION {index} :: {title}\n"
            f"#### INSTRUCTION\n{instruction}\n"
            f"#### FACTS\n{format_signals(sigs)}\n"
            f"#### CURRENT_SECTION_BODY\n{body.strip() or '(pusta)'}"
        )
    parts = [f"## SECTIONS\n\n" + "\n\n".join(blocks)]
    if readme_style_hint:
        parts.append(f"## STYLE_HINT\n{readme_style_hint}")
    parts.append("## OUTPUT\nZwróć JSON: {\"sections\": [{\"index\": int, "
                 "\"body\": str}]}")
    return "\n\n".join(parts)


def repair_user(previous: str, issues: str) -> str:
    """Prompt naprawczy po odrzuceniu przez weryfikator - jedna, tania próba."""
    return (f"## PREVIOUS_ATTEMPT\n{previous}\n\n"
            f"## VALIDATION_ERRORS\n{issues}\n\n"
            "## OUTPUT\nPopraw wyłącznie wskazane błędy. Zwróć nową treść sekcji.")
