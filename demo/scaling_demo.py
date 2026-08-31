"""Ten sam agent, realistyczny rozmiar repo. Tu widać sens architektury.

Repo demo jest mikroskopijne (README ~0,7 kB), więc naiwny prompt "wrzuć
wszystko" wypada tam nawet lepiej - i uczciwie to pokazujemy w
token_comparison.py. Ten skrypt buduje drugie repo, bliższe realnemu
projektowi:

* README ~14 kB (24 sekcje: opis, instalacja, użycie, konfiguracja, API,
  deployment, troubleshooting, FAQ...),
* PR dotykający kodu w 3 plikach + 400-linijkowy lockfile + testy.

i mierzy oba podejścia na tym samym commicie.

    py demo/scaling_demo.py
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from demo.make_sample_repo import (API_V1, API_V2, CLI_V1, CLI_V2, LOCKFILE,
                                   REQ_V1, REQ_V2, TESTS_V1, TESTS_V3)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.join(ROOT, "demo", "scaled-repo")
CHARS_PER_TOKEN = 4
PRICE_SONNET = (3.00, 15.00)
PRICE_HAIKU = (1.00, 5.00)

FILLER_SECTIONS = [
    ("Architecture", "Serwis składa się z kolejki, workerów i API. "),
    ("Deployment", "Wdrożenie odbywa się przez obraz kontenera. "),
    ("Monitoring", "Metryki eksponowane są w formacie Prometheusa. "),
    ("Backup", "Stan kolejki jest zrzucany na obiektowy storage. "),
    ("Security", "Dostęp do API wymaga tokenu podpisanego kluczem. "),
    ("Performance", "Przepustowość zależy od liczby workerów. "),
    ("Troubleshooting", "Typowe problemy i sposoby diagnozy. "),
    ("Migration", "Migracje schematu uruchamiane są przed startem. "),
    ("FAQ", "Najczęściej zadawane pytania zespołów integrujących. "),
    ("Roadmap", "Planowane kierunki rozwoju usługi. "),
    ("Contributing", "Zasady zgłaszania zmian i przegląd kodu. "),
    ("Glossary", "Słownik pojęć używanych w dokumentacji. "),
]


def _big_readme(base: str) -> str:
    """README wielkości typowej dla dojrzałego projektu (~14 kB)."""
    parts = [base]
    for title, sentence in FILLER_SECTIONS:
        parts.append(f"\n## {title}\n\n" + (sentence * 18) + "\n")
        parts.append(f"\n### {title} - szczegóły\n\n" + (sentence * 16) + "\n")
    return "".join(parts)


BASE_README = """\
# taskq

Minimalna kolejka zadań z CLI i HTTP API.

## Installation

```bash
pip install -r requirements.txt
```

## Usage

Uruchomienie workerów:

```bash
python -m taskq.cli --queue default --workers 4
```

Dostępne opcje:

- `--queue` - nazwa kolejki (domyślnie `default`)
- `--workers` - liczba procesów roboczych (domyślnie 4)

## Configuration

Konfiguracja odbywa się przez zmienne środowiskowe:

- `TASKQ_BROKER_URL` - adres brokera, wymagany

## API

- `GET /tasks` - lista zadań w kolejce

## Development

```bash
pytest
```

## License

MIT
"""


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", REPO, *args], check=True,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def _force_rm(func, path, exc_info):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def write(path: str, content: str) -> None:
    full = os.path.join(REPO, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def build() -> None:
    if os.path.exists(REPO):
        shutil.rmtree(REPO, onerror=_force_rm)
    os.makedirs(REPO)
    subprocess.run(["git", "init", "-q", "-b", "main", REPO], check=True)
    git("config", "user.email", "docagent@example.com")
    git("config", "user.name", "docagent demo")

    write("src/taskq/__init__.py", "")
    write("src/taskq/cli.py", CLI_V1)
    write("src/taskq/api.py", API_V1)
    write("requirements.txt", REQ_V1)
    write("tests/test_cli.py", TESTS_V1)
    write("README.md", _big_readme(BASE_README))
    git("add", "-A")
    git("commit", "-qm", "chore: baseline z pełną dokumentacją")

    # PR jak z życia: trochę kodu, dużo szumu.
    write("src/taskq/cli.py", CLI_V2)
    write("src/taskq/api.py", API_V2)
    write("requirements.txt", REQ_V2)
    write("tests/test_cli.py", TESTS_V3)
    write("poetry.lock", LOCKFILE)
    git("add", "-A")
    git("commit", "-qm", "feat: retry zadań + testy + lockfile")


def main() -> int:
    build()
    readme = git("show", "HEAD:README.md")
    diff = git("diff", "HEAD~1..HEAD")

    naive_in = (len(diff) + len(readme) + 1_500) // CHARS_PER_TOKEN
    naive_out = len(readme) // CHARS_PER_TOKEN
    naive_cost = (naive_in / 1e6 * PRICE_SONNET[0]
                  + naive_out / 1e6 * PRICE_SONNET[1])

    proc = subprocess.run(
        [sys.executable, "-m", "docagent", "run", "--repo", REPO,
         "--base", "HEAD~1", "--json", "--no-cache"],
        capture_output=True, text=True, cwd=ROOT, encoding="utf-8",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    data = json.loads(proc.stdout)
    u = data["usage"]
    agent_cost = 0.0
    for call in u["per_call"]:
        price = PRICE_HAIKU if call["task"] == "plan" else PRICE_SONNET
        agent_cost += call["in"] / 1e6 * price[0] + call["out"] / 1e6 * price[1]

    print(f"README: {len(readme)} znaków | diff: {len(diff)} znaków "
          f"(w tym lockfile i testy)\n")
    print(f"{'':<26}{'tok in':>10}{'tok out':>10}{'wywołań':>10}{'$':>10}")
    print("-" * 66)
    print(f"{'naiwny prompt':<26}{naive_in:>10}{naive_out:>10}{1:>10}"
          f"{naive_cost:>10.4f}")
    print(f"{'docagent':<26}{u['input_tokens']:>10}{u['output_tokens']:>10}"
          f"{u['calls']:>10}{agent_cost:>10.4f}")
    print("-" * 66)
    if naive_cost:
        print(f"koszt: {100 * (1 - agent_cost / naive_cost):.1f}% taniej, "
              f"tokeny wejściowe: "
              f"{naive_in / max(u['input_tokens'], 1):.1f}x mniej")
    print(f"\ndecyzja agenta: {'ZMIANA' if data['changed'] else 'bez zmian'} "
          f"({data['reason']})")
    print(f"etapy (s): {data['timings']}")
    print("\nRóżnica bierze się z trzech rzeczy: triage nie wpuszcza lockfile'a "
          "\ni testów, planner dostaje spis sekcji zamiast README, a writer "
          "\nprzepisuje 3 sekcje zamiast generować cały plik od nowa.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
