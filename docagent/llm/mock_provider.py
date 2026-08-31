"""MockProvider - "atrapa LLM" implementująca ten sam kontrakt.

Dwa powody istnienia:

1. Demo i testy działają bez klucza API i bez sieci (deterministycznie,
   w milisekundach) - cały pipeline, cache, weryfikator i generowanie patcha
   są sprawdzalne bez ani jednego tokena.
2. Pokazuje, że pipeline nie jest "promptem w pętli", a architekturą:
   podmiana modelu na atrapę nie wymaga zmiany ani linijki w orkiestracji.

Mock czyta ten sam prompt co prawdziwy model i odpowiada heurystykami
(dopasowanie sygnału do sekcji po słowach kluczowych). Jakość jest oczywiście
gorsza od modelu - i to jest w porządku, on ma tylko domykać przepływ.
"""
from __future__ import annotations

import json
import re
import time

from .base import LLMProvider, LLMResponse

# Słowa kluczowe w tytułach sekcji README -> typy sygnałów, które tam pasują.
SECTION_KEYWORDS = {
    "cli_flag": ("usage", "użycie", "uzycie", "cli", "commands", "komendy",
                 "quick start", "quickstart", "uruchomienie", "options", "opcje"),
    "env_var": ("config", "konfiguracja", "environment", "środowisk", "srodowisk",
                "settings", "ustawienia", "zmienne"),
    "http_route": ("api", "endpoint", "endpointy", "reference", "routes"),
    "dependency": ("install", "instalacja", "requirements", "wymagania",
                   "getting started", "setup"),
    "public_api": ("api", "usage", "użycie", "uzycie", "reference", "modules"),
    "entrypoint": ("usage", "użycie", "uzycie", "quick start", "uruchomienie",
                   "run", "cli"),
    "config_file": ("docker", "deployment", "wdrożenie", "install", "instalacja",
                    "konfiguracja", "config"),
    "script": ("development", "rozwój", "make", "scripts", "skrypty",
               "contributing"),
    "removal": ("usage", "użycie", "uzycie", "api"),
}

FALLBACK_TITLES = {
    "cli_flag": "Usage",
    "env_var": "Configuration",
    "http_route": "API",
    "dependency": "Installation",
    "public_api": "API",
    "entrypoint": "Usage",
    "config_file": "Configuration",
    "script": "Development",
    "removal": "Usage",
}

RE_SIGNAL = re.compile(
    r"^- \[w(?P<w>\d)\] (?P<kind>\w+) (?P<action>added|removed|changed) "
    r"`(?P<name>[^`]+)` \((?P<file>[^)]*)\)"
)
RE_OUTLINE = re.compile(r"^\[(?P<idx>\d+)\] (?P<prefix>#{0,6}|-) (?P<title>.*?) :: ")


def _section(prompt: str, header: str) -> str:
    m = re.search(rf"^## {header}\s*$(.*?)(?=^## |\Z)", prompt, re.S | re.M)
    return m.group(1).strip() if m else ""


def _subsection(chunk: str, header: str) -> str:
    m = re.search(rf"^#### {header}\s*$(.*?)(?=^#{{2,4}} |\Z)", chunk,
                  re.S | re.M)
    return m.group(1).strip() if m else ""


class MockProvider(LLMProvider):
    name = "mock"

    def complete(self, *, system: str, user: str, model: str,
                 max_tokens: int = 1024, temperature: float = 0.0,
                 prefill: str | None = None, task: str = "generic",
                 cache_system: bool = True) -> LLMResponse:
        started = time.perf_counter()
        if task == "plan":
            text = self._plan(user)
        elif task == "write":
            text = self._write(user)
        elif task == "write_batch":
            text = self._write_batch(user)
        else:
            text = "{}"
        # Przybliżenie tokenów: ~4 znaki na token (do metryk w trybie mock).
        return LLMResponse(
            text=text, model="mock",
            input_tokens=(len(system) + len(user)) // 4,
            output_tokens=len(text) // 4,
            latency_s=time.perf_counter() - started,
        )

    # --- task: plan -------------------------------------------------------
    def _plan(self, user: str) -> str:
        signals = []
        for line in _section(user, "SIGNALS").splitlines():
            m = RE_SIGNAL.match(line.strip())
            if m:
                signals.append(m.groupdict())

        outline = []
        for line in _section(user, "README_OUTLINE").splitlines():
            m = RE_OUTLINE.match(line.strip())
            if m:
                outline.append((int(m.group("idx")), m.group("title").lower()))

        if not signals:
            return json.dumps({"needs_update": False,
                               "rationale": "brak sygnałów dokumentacyjnych",
                               "sections": []}, ensure_ascii=False)

        buckets: dict[int, list[dict]] = {}
        missing: dict[str, list[dict]] = {}
        for sig in signals:
            kind = sig["kind"]
            words = SECTION_KEYWORDS.get(kind, ())
            hit = next((idx for idx, title in outline
                        if any(w in title for w in words)), None)
            if hit is None:
                missing.setdefault(FALLBACK_TITLES.get(kind, "Usage"), []).append(sig)
            else:
                buckets.setdefault(hit, []).append(sig)

        sections = []
        for idx, sigs in sorted(buckets.items()):
            sections.append({
                "section_index": idx,
                "action": "update",
                "instruction": self._instruction(sigs),
                "signal_keys": [f"{s['kind']}:{s['action']}:{s['name']}" for s in sigs],
            })
        for title, sigs in missing.items():
            sections.append({
                "section_index": -1,
                "action": "create",
                "new_title": title,
                "instruction": self._instruction(sigs),
                "signal_keys": [f"{s['kind']}:{s['action']}:{s['name']}" for s in sigs],
            })

        return json.dumps({
            "needs_update": bool(sections),
            "rationale": f"{len(signals)} sygnałów dotyka {len(sections)} sekcji",
            "sections": sections,
        }, ensure_ascii=False)

    @staticmethod
    def _instruction(sigs: list[dict]) -> str:
        added = [s["name"] for s in sigs if s["action"] == "added"]
        removed = [s["name"] for s in sigs if s["action"] == "removed"]
        parts = []
        if added:
            parts.append("udokumentuj: " + ", ".join(added))
        if removed:
            parts.append("usuń wzmianki o: " + ", ".join(removed))
        return "; ".join(parts)

    # --- task: write ------------------------------------------------------
    def _write(self, user: str) -> str:
        return self._rewrite(_section(user, "CURRENT_SECTION_BODY"),
                             _section(user, "FACTS"))

    # --- task: write_batch ------------------------------------------------
    def _write_batch(self, user: str) -> str:
        """Kilka sekcji w jednym wywołaniu - odpowiedź jako JSON."""
        blocks = re.split(r"^### SECTION (\d+) ::.*$", user, flags=re.M)[1:]
        out = []
        for raw_index, chunk in zip(blocks[::2], blocks[1::2]):
            body = _subsection(chunk, "CURRENT_SECTION_BODY")
            facts = _subsection(chunk, "FACTS")
            new_body = self._rewrite(body, facts)
            if new_body.strip():
                out.append({"index": int(raw_index), "body": new_body})
        return json.dumps({"sections": out}, ensure_ascii=False)

    def _rewrite(self, body: str, facts: str) -> str:
        added, removed = [], []
        for line in facts.splitlines():
            m = RE_SIGNAL.match(line.strip())
            if not m:
                continue
            (added if m.group("action") == "added" else removed).append(
                (m.group("kind"), m.group("name")))

        # Usuwanie ma dwa tryby: punkt listy wywalamy w całości, a z linii
        # w bloku kodu wycinamy sam token (inaczej z `python -m taskq.cli
        # --queue default --workers 4` zostałby pusty blok kodu).
        kept: list[str] = []
        in_fence = False
        for ln in body.splitlines():
            if ln.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
                kept.append(ln)
                continue
            hit = next((name for _, name in removed if name in ln), None)
            if hit is None:
                kept.append(ln)
            elif in_fence:
                cleaned = re.sub(rf"\s*{re.escape(hit)}(\s+[^\s-]\S*)?", "", ln)
                kept.append(cleaned.rstrip())
            # poza blokiem kodu: linia opisująca usunięty element odpada
        while kept and not kept[-1].strip():
            kept.pop()
        if added:
            # Pustą linię wstawiamy tylko wtedy, gdy nie kontynuujemy listy.
            if kept and not kept[-1].lstrip().startswith(("-", "*", "+")):
                kept.append("")
            for kind, name in added:
                kept.append(f"- `{name}` - {_describe(kind)}")
        return "\n".join(kept).strip() + "\n"


def _describe(kind: str) -> str:
    return {
        "cli_flag": "opcja wiersza poleceń (uzupełnij opis)",
        "env_var": "zmienna środowiskowa (uzupełnij opis)",
        "http_route": "endpoint HTTP (uzupełnij opis)",
        "dependency": "wymagana zależność",
        "public_api": "publiczny element API",
        "entrypoint": "punkt wejścia",
        "config_file": "element konfiguracji",
        "script": "polecenie deweloperskie",
    }.get(kind, "nowy element")
