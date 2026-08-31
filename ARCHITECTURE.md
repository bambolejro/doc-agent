# Architektura i decyzje projektowe

## 1. Jak rozumiem problem

Dokumentacja rozjeżdża się z kodem nie dlatego, że nikt nie umie jej napisać,
ale dlatego, że **nikt nie wie, że trzeba** — zmiana flagi CLI w PR-ze o 400
linii nie krzyczy „popraw README". Zadanie agenta jest więc podwójne:

1. **wykryć**, że dana zmiana unieważnia dokumentację (to jest trudna część),
2. **zredagować** poprawkę (to jest łatwa część — modele są w tym dobre).

Z tego wynika kryterium sukcesu. Agent, który przy każdym commicie generuje
„ładniejsze README", jest bezużyteczny: zasypie zespół szumem, ludzie wyłączą
go po tygodniu. Wartość ma agent, który **milczy w 90% przypadków** i trafnie
odzywa się w tych 10%, w których dokumentacja faktycznie zaczęła kłamać.

Dlatego domyślną odpowiedzią całego systemu — na każdym poziomie, od triage'u
plików po prompt plannera — jest „nie trzeba nic zmieniać".

To samo założenie odpowiada za spełnienie wymagań niefunkcjonalnych. Skoro
większość przebiegów ma kończyć się decyzją negatywną, to najtańszy agent jest
tym, który **umie tę decyzję podjąć bez modelu**.

## 2. Kształt rozwiązania: pipeline, nie pętla ReAct

Rozważałem trzy warianty:

| Wariant | Zaleta | Dlaczego odrzucony |
|---|---|---|
| Agent ReAct z narzędziami (`read_file`, `grep`, `edit`) i swobodną pętlą | elastyczny, radzi sobie z nietypowymi repo | nieprzewidywalny koszt i czas (5–30 wywołań), trudny do testowania, przy wąskim zadaniu płacimy za „myślenie", które można zakodować |
| Jedno wywołanie: cały diff + całe README → nowe README | najprostszy w implementacji | koszt rośnie z rozmiarem repo i README; model przepisuje cały plik, więc każdy patch dotyka wszystkiego; brak punktu, w którym da się coś zweryfikować |
| **Pipeline z bramkami i dwoma wywołaniami LLM** | przewidywalny koszt, każdy etap testowalny, LLM tylko tam, gdzie wnosi wartość | mniej „uniwersalny": ekstraktor faktów trzeba rozszerzać na kolejne języki |

Wybrałem trzeci. Zadanie jest wąskie i dobrze zdefiniowane, więc autonomia
modelu w wyborze kroków nie kupuje nic poza wariancją. **Agentowość zostaje
tam, gdzie ma sens**: decyzja *czy* dokumentacja wymaga zmiany, decyzja *gdzie*
oraz samokrytyka (weryfikator → naprawa → ewentualne odrzucenie własnego
patcha).

```mermaid
flowchart TD
    A[git --name-status<br/>~10 ms] --> B{Gate 0: triage plików<br/>0 tokenów}
    B -->|lockfile, testy, assety, docs| X1[odrzucone<br/>60-90% bajtów diffu]
    B -->|kod i pliki konfiguracyjne| C[git diff<br/>tylko istotne pliki]
    C --> D{Gate 1: ekstrakcja faktów<br/>regex + AST, 0 tokenów}
    D --> E{Gate 2: są fakty?}
    E -->|nie, mały diff| X2[KONIEC<br/>0 wywołań LLM]
    E -->|tak / duży diff| F[LLM #1: planner - Haiku<br/>fakty + SPIS sekcji README]
    F -->|README aktualne| X3[KONIEC<br/>1 wywołanie]
    F -->|plan: sekcje 2, 4, 7| G[LLM #2: writer - Sonnet<br/>batch lub równolegle]
    G --> H{Weryfikator<br/>0 tokenów}
    H -->|błędy| I[1 próba naprawy]
    I --> H
    H -->|nie da się naprawić| X4[patch odrzucony<br/>raport dla człowieka]
    H -->|OK| J[patch README<br/>propose / apply / check]
```

## 3. Strategia tokenowa

Siedem mechanizmów, od najtańszego do najdroższego. Kolejność nie jest
przypadkowa — każdy kolejny działa na tym, co przepuścił poprzedni.

**1. Dwufazowe czytanie gita.** Najpierw `--name-status` (kilkaset bajtów),
dopiero po triage'u `git diff` dla wybranych plików. Diff lockfile'a o 400
liniach nigdy nie powstaje w pamięci. ([`git_source.py`](docagent/git_source.py))

**2. Gate 0 — triage plików.** Lockfile, snapshoty, assety, testy, katalogi
`migrations/`, sama dokumentacja (inaczej agent zapętla się na własnym
outpucie). Plus druga faza: diff, w którym każda zmieniona linia jest pusta
albo jest komentarzem, odpada jako kosmetyczny. ([`triage.py`](docagent/triage.py))

**3. Gate 1 — fakty zamiast diffu.** To największa oszczędność jakościowa.
Zamiast 500 tokenów diffu model dostaje 15 tokenów faktu:

```
- [w3] cli_flag added `--max-retries` (src/taskq/cli.py) :: parser.add_argument("--max-retries", ...)
```

Ekstraktor rozpoznaje flagi CLI (argparse/click/typer/commander), zmienne
środowiskowe, endpointy HTTP (FastAPI/Flask/Express), zależności, publiczne
API, punkty wejścia, `EXPOSE`/`ENV` z Dockerfile'a, cele w Makefile.
Sygnał niesie linijkę kodu jako **dowód** — to samo pole służy potem
weryfikatorowi. Fakt dodany i usunięty w jednym diffie (przeniesienie kodu,
reformatowanie) znosi się w parze i nie generuje szumu.
([`signals.py`](docagent/signals.py))

**4. Gate 2 — decyzja bez modelu.** Brak faktów + diff poniżej progu = koniec,
zero wywołań. Przy dużym diffie bez rozpoznanych faktów wolimy dopłacić za
jedno tanie wywołanie plannera (ze skróconym diffem) niż przegapić zmianę —
ekstraktor regexowy nie jest wszechwiedzący i architektura to przyznaje.

**5. README jako spis, nie treść.** Planner dostaje `[index] ## Tytuł ::
pierwsze 160 znaków` na sekcję. README o 19 kB kompresuje się do ~600
tokenów. Pełną treść widzą tylko sekcje wskazane w planie.
([`readme_index.py`](docagent/readme_index.py))

**6. Adaptacyjne batchowanie writera.** Kilka małych sekcji → jedno wywołanie
(instrukcja systemowa i wskazówki stylu liczone raz). Duże sekcje → wywołania
per sekcja, równolegle: krótszy kontekst daje lepszą jakość, a wątki odzyskują
czas. Próg: 4 000 znaków. Ta optymalizacja powstała **po pomiarze** —
na mikro-repo cztery osobne wywołania writera przegrywały z naiwnym promptem
(narzut system promptu ×4). Zejście z 5 wywołań do 2 zdjęło połowę tokenów
wejściowych. ([`writer.py`](docagent/writer.py))

**7. Dwa poziomy cache'u.** Prompt caching po stronie API (system prompt jest
stały — żadnych wstawek z konkretnego PR-a, więc trafia w cache zawsze) oraz
cache wyników na dysku, kluczowany odciskiem zmian + hashem README + wersją
agenta. Rerun CI na tym samym PR to 0 tokenów. Cache'ujemy też — a może przede
wszystkim — wynik negatywny „README jest aktualne", bo to najczęstszy wynik.
([`cache.py`](docagent/cache.py))

Dodatkowo: `prefill: "{"` wymusza start odpowiedzi od JSON-a (model nie pisze
wstępu), a `Budget` daje twardy sufit wywołań i tokenów — jeden patologiczny PR
(migracja 300 plików) nie może wygenerować rachunku.

### Zmierzony efekt

Repo realistycznego rozmiaru: README 19 kB, PR dotykający 3 plików kodu +
testy + 400-linijkowy lockfile (`py demo/scaling_demo.py`):

|  | tok. wejściowe | tok. wyjściowe | wywołań LLM | koszt |
|---|---:|---:|---:|---:|
| naiwny prompt (cały diff + całe README → całe README) | 8 164 | 4 762 | 1 | $0,0959 |
| docagent | 2 419 | 366 | 2 | $0,0075 |

Uczciwe zastrzeżenie: **na mikro-repo z README o 0,7 kB naiwne podejście jest
tańsze** (`py demo/token_comparison.py` pokazuje to wprost, ze znakiem minus).
Przewaga architektury rośnie z rozmiarem README i diffu, bo naiwny prompt
skaluje się z jednym i drugim, a docagent prawie wyłącznie z liczbą realnie
dotkniętych sekcji. Repozytoria, w których ten problem w ogóle boli, są duże.

### Szybkość

Etapy nie-LLM: ~0,2 s (git 0,12 s, triage 0,04 s, ekstrakcja 0,001 s,
weryfikacja 0,1 s). Czas przebiegu to praktycznie latencja wywołań modelu, więc
optymalizacje idą w ich liczbę i długość, nie w kod Pythona: 2 wywołania
zamiast N, batch albo równoległość, planner na najszybszym modelu, krótkie
wyjścia (patch sekcji zamiast całego pliku — 13× mniej tokenów wyjściowych,
a to one dominują latencję).

## 4. Zaufanie: dlaczego to nie „prompt i nadzieja"

Trudną częścią nie jest wygenerowanie tekstu, ale **niewpuszczenie do repo
tekstu, który kłamie**. Dokumentacja z halucynowaną flagą `--verbose` jest
gorsza niż dokumentacja nieaktualna, bo wygląda na aktualną.

Zamiast pytać drugi model, czy pierwszy się nie pomylił (drogo, niepewnie),
sprawdzam to, co da się sprawdzić maszynowo —
[`verifier.py`](docagent/verifier.py), 0 tokenów:

1. **Struktura** — żaden istniejący nagłówek nie zniknął.
2. **Zakres** — zmieniły się wyłącznie sekcje z planu (patch jest chirurgiczny:
   podmieniamy zakres linii jednej sekcji, resztę pliku bajt w bajt).
3. **Grounding** — każda flaga, zmienna, endpoint i URL, który *pojawił się*
   w README, musi istnieć w kodzie. To wyłapuje halucynacje wprost.
4. **Usunięcia** — to, co zniknęło z kodu, nie może zostać w README.
5. **Sanity markdown** — niezamknięty blok ```, sekcja spuchnięta 3×,
   sekcja skrócona o ponad połowę, pusty blok kodu (typowa awaria przy
   usuwaniu: model wywala całą linię z komendą zamiast jednej flagi).

Błąd „fatalny" uruchamia jedną próbę naprawy z listą zarzutów, a jeśli i to nie
pomoże — **patch jest odrzucany**, a człowiek dostaje raport. Agent, który umie
powiedzieć „nie potrafię tego bezpiecznie zrobić", jest wart więcej niż agent,
który zawsze coś commituje.

Do tego dochodzą zabezpieczenia w promptach: writer ma zakaz wymyślania nazw
(dostaje wyłącznie fakty z ekstraktora), zakaz przepisywania akapitów spoza
instrukcji i nakaz trzymania stylu oraz języka istniejącej sekcji.

> Ten mechanizm zadziałał już w trakcie budowy PoC: weryfikator dwukrotnie
> zablokował patch i za każdym razem miał rację — pierwszy raz na moim błędzie
> w składaniu sekcji (obcinanie bloku ```bash), drugi raz na wypatroszonym
> przykładzie użycia. To najlepszy dowód, że ta bramka nie jest ozdobą.

### Człowiek w pętli

Domyślny tryb to `propose`: komentarz w PR z patchem i uzasadnieniem, żadnego
zapisu. `apply` (commit na branch PR-a) włącza się dopiero etykietą `docs:auto`
— czyli świadomą decyzją zespołu, per PR. Trzeci tryb, `check`, to bramka CI:
kod wyjścia 1, gdy PR zmienia API i nie rusza dokumentacji.

## 5. Routing modeli

| Etap | Model | Uzasadnienie |
|---|---|---|
| planner | Haiku 4.5 | klasyfikacja JSON→JSON na krótkim wejściu; najszybszy i najtańszy, jakość wystarczająca |
| writer | Sonnet 5 | redakcja prozy technicznej — tu jakość jest widoczna dla czytelnika |
| writer (duży blast radius) | Opus 5 | gdy suma wag sygnałów ≥ 8, zmiana zwykle wymaga przeredagowania sekcji, nie dopisania punktu listy |

Modele są nadpisywalne zmiennymi środowiskowymi
(`DOCAGENT_MODEL_PLANNER` itd.), a cały dostęp do LLM siedzi za jednym
interfejsem z jedną metodą — stąd atrapa modelu, która pozwala testować
pipeline offline i deterministycznie.

## 6. Jak mierzyłbym jakość (poza PoC)

Metryki kosztowe i czasowe agent raportuje sam (`--json`, artefakt w CI), więc
regresję widać od razu. Brakującym elementem jest **jakość decyzji**, i tu
zrobiłbym tak:

1. **Zbiór złoty z historii repo.** Wybieram 100–200 zmergowanych PR-ów
   i etykietuję: czy zmieniały README (i które sekcje). To etykiety *darmowe* —
   są w historii gita. Puszczam agenta na commicie rodzica i liczę
   **precision/recall decyzji „czy"** oraz trafność „gdzie".
2. Recall ważniejszy od precision na etapie „czy" (przegapiona zmiana kosztuje
   więcej niż zbędny komentarz), ale precision ma twardy próg akceptacji —
   poniżej ~80% zespół zacznie ignorować komentarze agenta.
3. **Jakość redakcji** — tu bez człowieka się nie obejdzie, ale da się to
   sprowadzić do taniej ankiety: recenzent PR-a klika 👍/👎 pod komentarzem
   agenta, a reakcje zliczamy jako sygnał offline.
4. **Testy regresyjne promptów** na zestawie scenariuszy jak w `demo/` —
   każda zmiana promptu przechodzi ten zestaw przed wdrożeniem.

## 7. Ograniczenia i świadome kompromisy

- **Ekstraktor faktów jest regexowy.** Nie zobaczy zmiany semantyki wewnątrz
  funkcji („teraz zwraca listę, nie generator"). Łagodzi to ścieżka awaryjna
  (skrócony diff do plannera), ale to półśrodek. Docelowo: parsowanie AST
  publicznego API przed/po i porównanie sygnatur.
- **Rozpoznane języki** to Python i JS/TS plus typowe pliki konfiguracyjne.
  Kolejne języki to kolejne wzorce w jednym module — koszt liniowy, ale realny.
- **Weryfikator sprawdza fakty, nie sens.** Wyłapie flagę, której nie ma
  w kodzie; nie wyłapie zdania poprawnego formalnie, a wprowadzającego w błąd.
- **Cache jest lokalny na katalog.** W CI wymaga `actions/cache`; nie ma
  współdzielonego magazynu między branchami.

## Co poza zakresem PoC

Kolejność odpowiada temu, co zrobiłbym najpierw:

1. **Wiele plików dokumentacji** — `docs/**`, mapowanie fakt → plik → sekcja.
   Naturalne rozszerzenie: `readme_index` operuje już na sekcjach, nie plikach.
2. **AST-owe porównanie publicznego API** przed/po (zamiast regexów na diffie).
3. **Ewaluacja na historii repo** według pkt. 6 — bez niej każda zmiana promptu
   jest ruchem w ciemno.
4. **Dokumentacja poza repo** (Confluence, Notion) — ten sam pipeline, inny
   sink; warstwa zapisu jest już odseparowana.
5. **Generowanie brakujących sekcji od zera** — dziś agent aktualizuje istniejący
   README i odmawia, gdy pliku nie ma. Świadomie: tworzenie dokumentacji
   od zera to inne zadanie, z innym profilem ryzyka.
6. **Obserwowalność** — tokeny i koszt per repo/zespół, alert na regresję
   kosztową, dashboard „ile PR-ów wymagało poprawki dokumentacji".

## Mapa kodu

| Plik | Odpowiedzialność |
|---|---|
| [`pipeline.py`](docagent/pipeline.py) | orkiestracja — cały przepływ w jednym miejscu |
| [`triage.py`](docagent/triage.py) | Gate 0: co w ogóle może dotyczyć dokumentacji |
| [`signals.py`](docagent/signals.py) | Gate 1: diff → atomowe fakty |
| [`planner.py`](docagent/planner.py) | Gate 2 + LLM #1: plan zmian |
| [`writer.py`](docagent/writer.py) | LLM #2: treść sekcji, batching, routing modelu |
| [`verifier.py`](docagent/verifier.py) | bramka jakości bez tokenów |
| [`readme_index.py`](docagent/readme_index.py) | sekcje README, chirurgiczny patch, diff |
| [`prompts.py`](docagent/prompts.py) | prompty (system stały → prompt caching) |
| [`cache.py`](docagent/cache.py), [`metrics.py`](docagent/metrics.py) | cache wyników, raport kosztu i czasu |
| [`llm/`](docagent/llm) | provider Anthropic (stdlib urllib) + atrapa modelu |
