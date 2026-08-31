# docagent

Agent utrzymujący dokumentację (`README.md`) w zgodzie z kodem. Analizuje zmiany
w repozytorium, ocenia ich wpływ na dokumentację i albo proponuje patch
(komentarz w PR), albo commituje go sam.

Zaprojektowany pod dwa wymagania niefunkcjonalne: **szybkość** i **zużycie
tokenów**. Stąd kształt rozwiązania: cztery deterministyczne bramki filtrujące
przed pierwszym wywołaniem modelu i dwa (nie N) wywołania LLM na przebieg.

Pełne uzasadnienie decyzji projektowych: [ARCHITECTURE.md](ARCHITECTURE.md).

## Szybki start

Nie wymaga instalacji zależności — tylko Python 3.11+ i `git`.

```bash
py demo/make_sample_repo.py    # zbuduj repo testowe (4 commity, 3 scenariusze)
py demo/run_demo.py            # agent na każdym scenariuszu + tabela metryk
py demo/scaling_demo.py        # to samo na repo realistycznego rozmiaru
py -m unittest discover -s tests
```

Bez `ANTHROPIC_API_KEY` agent używa providera `mock` — atrapy modelu, która
implementuje ten sam kontrakt na heurystykach. Cały pipeline (triage, plan,
patch, weryfikacja, cache, metryki) działa wtedy offline i deterministycznie.
Po ustawieniu klucza ten sam kod korzysta z prawdziwych modeli:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
py -m docagent run --repo ../moj-projekt --base origin/main --mode propose
```

## Użycie

```bash
py -m docagent run --repo . --base origin/main --mode propose
```

Opcje:

- `--repo` — ścieżka do repozytorium git (domyślnie `.`)
- `--readme` — plik dokumentacji (domyślnie `README.md`)
- `--base` / `--head` — zakres zmian (domyślnie `HEAD~1..HEAD`)
- `--mode`
  - `propose` — liczy patch, wypisuje diff i raport, **nie** dotyka plików
  - `apply` — zapisuje nowy README
  - `check` — jak `propose`, ale zwraca kod wyjścia `1`, gdy dokumentacja jest
    nieaktualna (bramka w CI: „ten PR zmienia API i nie rusza README")
- `--provider` — `auto` (domyślnie) / `anthropic` / `mock`
- `--json` — wynik maszynowo (decyzja, patch, sygnały, tokeny, czasy etapów)
- `--comment-file` — zapisuje gotowy komentarz do PR-a
- `--no-cache`, `--max-sections`, `--max-llm-calls` — kontrola kosztu

Zmienne środowiskowe: `ANTHROPIC_API_KEY`, `DOCAGENT_MODEL_PLANNER`,
`DOCAGENT_MODEL_WRITER`, `DOCAGENT_MODEL_WRITER_HEAVY`.

## Jak to działa

```
git --name-status                  ~10 ms, 0 tokenów
   │
   ├─ Gate 0  triage plików        lockfile / testy / assety / dokumentacja → out
   │
git diff (tylko to, co zostało)
   │
   ├─ Gate 1  ekstrakcja faktów    regex/AST: flagi CLI, ENV, endpointy, deps
   │
   ├─ Gate 2  brak faktów?         → koniec, 0 wywołań LLM
   │
LLM #1  planner (Haiku)            fakty + SPIS sekcji → które sekcje zmienić
   │
   ├─ planner mówi „nic"?          → koniec, 1 wywołanie
   │
LLM #2  writer (Sonnet)            treść sekcji; batch albo równolegle
   │
Weryfikator                        0 tokenów: struktura, zakres, grounding
   │                               → 1 próba naprawy → albo odrzucenie patcha
patch README + raport metryk
```

Do modelu nie idzie ani surowy diff, ani całe README. Idą **fakty** wyciągnięte
z diffu (`dodano flagę --max-retries`, `usunięto ENV DATABASE_URL`) oraz
**spis sekcji** README. Pełną treść dostają tylko te 1–3 sekcje, które planner
wskazał jako dotknięte.

## Zmierzone efekty

Repo realistycznego rozmiaru (README 19 kB, PR: 3 pliki kodu + testy +
400-linijkowy lockfile), `py demo/scaling_demo.py`:

|                   | tok. wejściowe | tok. wyjściowe | wywołań LLM | koszt |
|-------------------|---------------:|---------------:|------------:|------:|
| naiwny prompt     | 8 164          | 4 762          | 1           | $0,0959 |
| docagent          | 2 419          | 366            | 2           | $0,0075 |

**~92% taniej**, 13× mniej tokenów wyjściowych. Etapy nie-LLM zajmują ~0,2 s,
więc czas przebiegu to praktycznie latencja dwóch wywołań modelu.

Na commicie będącym czystym refaktorem (zmiana stałych + testy + lockfile) agent
kończy z jednym tanim wywołaniem plannera i decyzją „bez zmian"; przy braku
sygnałów w małym diffie — bez żadnego wywołania. Powtórny przebieg na tym samym
PR (rerun CI) to trafienie w cache: 0 tokenów.

## CI

[`.github/workflows/doc-agent.yml`](.github/workflows/doc-agent.yml) uruchamia
agenta na każdym PR:

- domyślnie **propose** → jeden „sticky" komentarz z patchem, aktualizowany przy
  kolejnych pushach; człowiek zostaje w pętli decyzyjnej,
- etykieta `docs:auto` na PR → **apply**: agent commituje README na branch PR-a,
- katalog `.docagent-cache` trzymany w `actions/cache`,
- metryki lądują jako artefakt buildu (regresję kosztową widać od razu).

## Struktura

```
docagent/
  pipeline.py       orkiestracja - cały przepływ w jednym miejscu
  triage.py         Gate 0: co w ogóle może dotyczyć dokumentacji
  signals.py        Gate 1: diff -> lista atomowych faktów
  readme_index.py   README -> sekcje; patch tylko wskazanych sekcji
  planner.py        LLM #1: fakty + spis sekcji -> plan zmian
  writer.py         LLM #2: treść sekcji (batch / równolegle, routing modelu)
  verifier.py       bramka jakości bez tokenów (grounding, zakres, struktura)
  prompts.py        prompty (system stały -> działa prompt caching)
  cache.py          cache wyników na dysku
  metrics.py        raport: tokeny, koszt, czasy etapów
  llm/              provider Anthropic (urllib) + atrapa modelu
demo/               generator repo testowego, scenariusze, pomiary
tests/              16 testów jednostkowych (unittest, bez sieci)
```

## Ograniczenia

Świadomie poza zakresem tego PoC — szerzej w
[ARCHITECTURE.md](ARCHITECTURE.md#co-poza-zakresem-poc):

- aktualizuje istniejący `README.md`, nie tworzy dokumentacji od zera,
- jeden plik dokumentacji na przebieg (nie `docs/**`),
- ekstraktor faktów zna Pythona i JS/TS oraz typowe pliki konfiguracyjne;
  dla innych języków zostaje ścieżka awaryjna (skrócony diff do plannera),
- brak ewaluacji na zbiorze historycznych PR-ów — jest tylko zestaw scenariuszy
  demo i testy jednostkowe.
