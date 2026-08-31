"""Demo end-to-end: agent na czterech scenariuszach + tabela metryk.

    py demo/make_sample_repo.py     # raz, żeby zbudować repo testowe
    py demo/run_demo.py             # przejście po scenariuszach

Bez ANTHROPIC_API_KEY leci provider `mock` (deterministycznie, offline).
Z kluczem w środowisku ten sam kod używa prawdziwych modeli - i to jest
sedno demo: architektura się nie zmienia, zmienia się tylko backend.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.join(ROOT, "demo", "sample-repo")

SCENARIOS = [
    ("2. ZMIANA ISTOTNA (nowa flaga, ENV, endpoint, zależność)",
     "feat: retry", "oczekiwane: patch README w 4 sekcjach"),
    ("3. SZUM (refaktor + testy + lockfile)",
     "refactor:", "oczekiwane: brak zmian, minimalny koszt"),
    ("4. USUNIĘCIE flagi --workers",
     "feat!:", "oczekiwane: README wyczyszczone z --workers"),
]


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", REPO, *args], check=True,
                          capture_output=True, text=True).stdout


def commits() -> list[tuple[str, str]]:
    out = git("log", "--format=%h|%s", "--reverse").strip().splitlines()
    return [tuple(line.split("|", 1)) for line in out]


def run_agent(extra: list[str]) -> dict:
    cmd = [sys.executable, "-m", "docagent", "run", "--repo", REPO,
           "--base", "HEAD~1", "--json", *extra]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT,
                          encoding="utf-8", env=env)
    if proc.returncode not in (0, 1):
        print(proc.stdout, proc.stderr)
        raise SystemExit(f"agent zwrócił {proc.returncode}")
    return json.loads(proc.stdout)


def main() -> int:
    if not os.path.isdir(REPO):
        print("najpierw: py demo/make_sample_repo.py")
        return 2

    provider = "anthropic" if os.getenv("ANTHROPIC_API_KEY") else "mock"
    print(f"provider: {provider}\n")

    all_commits = commits()
    rows = []

    for (title, prefix, expectation), (sha, subject) in zip(
            SCENARIOS, [c for c in all_commits if not c[1].startswith("feat: initial")]):
        git("checkout", "-q", sha)
        print("=" * 72)
        print(title)
        print(f"commit: {sha} {subject}")
        print(f"{expectation}")
        print("=" * 72)

        result = run_agent(["--no-cache"])
        u = result["usage"]
        print(f"decyzja: {'ZMIANA README' if result['changed'] else 'bez zmian'}"
              f"  ({result['reason']})")
        if result["signals"]:
            print("sygnały: " + ", ".join(
                f"{s['action']} {s['name']}" for s in result["signals"]))
        if result["diff"]:
            print(result["diff"])
        if result["issues"]:
            print("weryfikator:")
            for issue in result["issues"]:
                print(f"  {'BLOKER' if issue['fatal'] else 'uwaga '} "
                      f"{issue['code']}: {issue['detail']}")
        print(f"LLM: {u['calls']} wywołań, {u['input_tokens']} in / "
              f"{u['output_tokens']} out tokenów, {u['latency_s']}s")
        print(f"etapy: {result['timings']}\n")

        rows.append((title.split(" (")[0], result["changed"], u["calls"],
                     u["input_tokens"], u["output_tokens"]))

        # Pierwsze uruchomienie z cache'em zapełnia go, drugie już z niego czyta
        # (to symuluje rerun CI na tym samym PR - typowa sytuacja).
        run_agent([])
        cached = run_agent([])
        rows.append((" ^ to samo, drugie uruchomienie (cache)",
                     cached["changed"], cached["usage"]["calls"],
                     cached["usage"]["input_tokens"],
                     cached["usage"]["output_tokens"]))

    print("=" * 72)
    print(f"{'scenariusz':<46}{'zmiana':<8}{'LLM':>4}{'tok in':>9}{'tok out':>9}")
    print("-" * 72)
    for name, changed, calls, tin, tout in rows:
        print(f"{name[:45]:<46}{('tak' if changed else 'nie'):<8}"
              f"{calls:>4}{tin:>9}{tout:>9}")
    print("=" * 72)

    git("checkout", "-q", all_commits[-1][0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
