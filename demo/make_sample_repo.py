"""Generator przykładowego repozytorium do demo (powtarzalny, offline).

Tworzy `demo/sample-repo` z czterema commitami odpowiadającymi trzem
scenariuszom, na których warto oceniać takiego agenta:

  c1  baseline: mały projekt + README, które jest zgodne z kodem
  c2  ZMIANA ISTOTNA: nowa flaga CLI, nowa zmienna środowiskowa,
      nowy endpoint, nowa zależność  -> README musi się zmienić
  c3  SZUM: refaktor, testy, lockfile, reformatowanie
      -> agent powinien zakończyć bez wywołania modelu (0 tokenów)
  c4  USUNIĘCIE: znika flaga --workers
      -> README trzeba wyczyścić, nie dopisać

Uruchomienie:  py demo/make_sample_repo.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(ROOT, "sample-repo")


def git(*args: str) -> None:
    subprocess.run(["git", "-C", REPO, *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def write(path: str, content: str) -> None:
    full = os.path.join(REPO, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def remove(path: str) -> None:
    full = os.path.join(REPO, path)
    if os.path.exists(full):
        os.remove(full)


# --- commit 1: baseline ---------------------------------------------------

CLI_V1 = '''\
"""taskq - prosta kolejka zadań uruchamiana z wiersza poleceń."""
import argparse
import os


def build_parser():
    parser = argparse.ArgumentParser(prog="taskq")
    parser.add_argument("--queue", default="default", help="nazwa kolejki")
    parser.add_argument("--workers", type=int, default=4, help="liczba workerów")
    return parser


def main():
    args = build_parser().parse_args()
    broker = os.environ["TASKQ_BROKER_URL"]
    print(f"start queue={args.queue} workers={args.workers} broker={broker}")


if __name__ == "__main__":
    main()
'''

API_V1 = '''\
from fastapi import FastAPI

app = FastAPI()


@app.get("/tasks")
def list_tasks():
    return {"tasks": []}
'''

REQ_V1 = "fastapi==0.115.0\nuvicorn==0.30.6\n"

README_V1 = """\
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

TESTS_V1 = '''\
from taskq.cli import build_parser


def test_defaults():
    args = build_parser().parse_args([])
    assert args.queue == "default"
'''

# --- commit 2: zmiana istotna --------------------------------------------

CLI_V2 = '''\
"""taskq - prosta kolejka zadań uruchamiana z wiersza poleceń."""
import argparse
import os


def build_parser():
    parser = argparse.ArgumentParser(prog="taskq")
    parser.add_argument("--queue", default="default", help="nazwa kolejki")
    parser.add_argument("--workers", type=int, default=4, help="liczba workerów")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="liczba ponowień zadania przed przeniesieniem do DLQ")
    return parser


def main():
    args = build_parser().parse_args()
    broker = os.environ["TASKQ_BROKER_URL"]
    timeout = int(os.getenv("TASKQ_TIMEOUT", "30"))
    print(f"start queue={args.queue} workers={args.workers} "
          f"retries={args.max_retries} timeout={timeout} broker={broker}")


if __name__ == "__main__":
    main()
'''

API_V2 = '''\
import httpx
from fastapi import FastAPI

app = FastAPI()


@app.get("/tasks")
def list_tasks():
    return {"tasks": []}


@app.post("/tasks/{task_id}/retry")
def retry_task(task_id: str):
    """Ponawia zadanie, które trafiło do DLQ."""
    return {"task_id": task_id, "status": "requeued"}
'''

REQ_V2 = "fastapi==0.115.0\nuvicorn==0.30.6\nhttpx==0.27.2\n"

# --- commit 3: szum ------------------------------------------------------

CLI_V3 = '''\
"""taskq - prosta kolejka zadań uruchamiana z wiersza poleceń."""

import argparse
import os

DEFAULT_QUEUE = "default"
DEFAULT_WORKERS = 4


def build_parser():
    # wyciągnięte stałe, żeby nie powtarzać literałów
    parser = argparse.ArgumentParser(prog="taskq")
    parser.add_argument("--queue", default=DEFAULT_QUEUE, help="nazwa kolejki")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="liczba workerów")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="liczba ponowień zadania przed przeniesieniem do DLQ")
    return parser


def _describe(args, broker, timeout):
    return (f"start queue={args.queue} workers={args.workers} "
            f"retries={args.max_retries} timeout={timeout} broker={broker}")


def main():
    args = build_parser().parse_args()
    broker = os.environ["TASKQ_BROKER_URL"]
    timeout = int(os.getenv("TASKQ_TIMEOUT", "30"))
    print(_describe(args, broker, timeout))


if __name__ == "__main__":
    main()
'''

TESTS_V3 = '''\
import pytest

from taskq.cli import build_parser


def test_defaults():
    args = build_parser().parse_args([])
    assert args.queue == "default"


@pytest.mark.parametrize("workers", [1, 2, 8])
def test_workers(workers):
    args = build_parser().parse_args(["--workers", str(workers)])
    assert args.workers == workers


def test_retries_default():
    assert build_parser().parse_args([]).max_retries == 3
'''

LOCKFILE = "\n".join(f'package-{i} = "1.0.{i}"' for i in range(400)) + "\n"

# --- commit 4: usunięcie -------------------------------------------------

CLI_V4 = '''\
"""taskq - prosta kolejka zadań uruchamiana z wiersza poleceń."""

import argparse
import os

DEFAULT_QUEUE = "default"


def build_parser():
    parser = argparse.ArgumentParser(prog="taskq")
    parser.add_argument("--queue", default=DEFAULT_QUEUE, help="nazwa kolejki")
    parser.add_argument("--max-retries", type=int, default=3,
                        help="liczba ponowień zadania przed przeniesieniem do DLQ")
    return parser


def _describe(args, broker, timeout):
    return (f"start queue={args.queue} retries={args.max_retries} "
            f"timeout={timeout} broker={broker}")


def main():
    args = build_parser().parse_args()
    broker = os.environ["TASKQ_BROKER_URL"]
    timeout = int(os.getenv("TASKQ_TIMEOUT", "30"))
    print(_describe(args, broker, timeout))


if __name__ == "__main__":
    main()
'''


def build() -> None:
    if os.path.exists(REPO):
        shutil.rmtree(REPO, onerror=_force_rm)
    os.makedirs(REPO)
    subprocess.run(["git", "init", "-q", "-b", "main", REPO], check=True)
    git("config", "user.email", "docagent@example.com")
    git("config", "user.name", "docagent demo")
    git("config", "commit.gpgsign", "false")

    write("src/taskq/__init__.py", "")
    write("src/taskq/cli.py", CLI_V1)
    write("src/taskq/api.py", API_V1)
    write("requirements.txt", REQ_V1)
    write("README.md", README_V1)
    write("tests/test_cli.py", TESTS_V1)
    git("add", "-A")
    git("commit", "-qm", "feat: initial taskq (CLI + HTTP API)")

    write("src/taskq/cli.py", CLI_V2)
    write("src/taskq/api.py", API_V2)
    write("requirements.txt", REQ_V2)
    git("add", "-A")
    git("commit", "-qm",
        "feat: retry zadań (--max-retries, POST /tasks/{id}/retry, TASKQ_TIMEOUT)")

    write("src/taskq/cli.py", CLI_V3)
    write("tests/test_cli.py", TESTS_V3)
    write("poetry.lock", LOCKFILE)
    git("add", "-A")
    git("commit", "-qm", "refactor: stałe + testy parametryzowane, lockfile")

    write("src/taskq/cli.py", CLI_V4)
    git("add", "-A")
    git("commit", "-qm", "feat!: workery liczone automatycznie, usunięto --workers")

    print(f"gotowe: {REPO}")
    subprocess.run(["git", "-C", REPO, "log", "--oneline"], check=True)


def _force_rm(func, path, exc_info):
    import stat

    os.chmod(path, stat.S_IWRITE)
    func(path)


if __name__ == "__main__":
    build()
    sys.exit(0)
