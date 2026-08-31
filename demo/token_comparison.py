"""Ile tokenów oszczędza architektura? Porównanie z podejściem naiwnym.

Podejście naiwne ("wrzuć wszystko do promptu"):
    system + CAŁY diff + CAŁE README  ->  model generuje CAŁE nowe README

Podejście docagenta:
    triage -> fakty -> planner (fakty + spis sekcji) -> writer (1-3 sekcje)

Skrypt liczy jedno i drugie na tych samych commitach repo demo. Tokeny
szacujemy jako znaki/4 (tyle wystarcza do porównania rzędów wielkości;
prawdziwe zużycie agenta i tak jest raportowane z API w `--json`).

    py demo/token_comparison.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.join(ROOT, "demo", "sample-repo")
CHARS_PER_TOKEN = 4

# Cennik jak w docagent.config (USD / 1M tokenów).
PRICE_SONNET = (3.00, 15.00)
PRICE_HAIKU = (1.00, 5.00)


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", REPO, *args], check=True,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def naive_cost(base: str = "HEAD~1") -> tuple[int, int, float]:
    """Cały diff + całe README na wejściu, całe README na wyjściu."""
    diff = git("diff", f"{base}..HEAD")
    readme = git("show", "HEAD:README.md")
    tokens_in = (len(diff) + len(readme) + 1_500) // CHARS_PER_TOKEN  # +system
    tokens_out = len(readme) // CHARS_PER_TOKEN
    cost = (tokens_in / 1e6 * PRICE_SONNET[0]
            + tokens_out / 1e6 * PRICE_SONNET[1])
    return tokens_in, tokens_out, cost


def agent_cost() -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "docagent", "run", "--repo", REPO,
         "--base", "HEAD~1", "--json", "--no-cache"],
        capture_output=True, text=True, cwd=ROOT, encoding="utf-8",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    data = json.loads(proc.stdout)
    u = data["usage"]
    # Model mock nic nie kosztuje - do porównania wyceniamy tokeny tak, jakby
    # planner poszedł na Haiku, a writer na Sonneta (czyli realny routing).
    cost = 0.0
    for call in u["per_call"]:
        price = PRICE_HAIKU if call["task"] == "plan" else PRICE_SONNET
        cost += call["in"] / 1e6 * price[0] + call["out"] / 1e6 * price[1]
    return {"in": u["input_tokens"], "out": u["output_tokens"],
            "calls": u["calls"], "cost": cost, "changed": data["changed"]}


def main() -> int:
    if not os.path.isdir(REPO):
        print("najpierw: py demo/make_sample_repo.py")
        return 2

    head_before = git("rev-parse", "HEAD").strip()
    commits = [line.split("|", 1) for line in
               git("log", "--format=%h|%s", "--reverse").strip().splitlines()]

    print(f"{'scenariusz':<34}{'naive in':>10}{'naive $':>10}"
          f"{'agent in':>10}{'agent $':>10}{'oszczędność':>13}")
    print("-" * 87)

    totals = [0, 0.0, 0, 0.0]
    for sha, subject in commits[1:]:
        git("checkout", "-q", sha)
        n_in, n_out, n_cost = naive_cost()
        a = agent_cost()
        saving = 100 * (1 - a["cost"] / n_cost) if n_cost else 0
        print(f"{subject[:33]:<34}{n_in:>10}{n_cost:>10.4f}"
              f"{a['in']:>10}{a['cost']:>10.4f}{saving:>12.1f}%")
        totals[0] += n_in
        totals[1] += n_cost
        totals[2] += a["in"]
        totals[3] += a["cost"]

    print("-" * 87)
    saving = 100 * (1 - totals[3] / totals[1]) if totals[1] else 0
    print(f"{'RAZEM':<34}{totals[0]:>10}{totals[1]:>10.4f}"
          f"{totals[2]:>10}{totals[3]:>10.4f}{saving:>12.1f}%")
    print("\nUwaga: to porównanie rzędów wielkości na małym repo. Przewaga rośnie "
          "\nz rozmiarem README i diffu - naive skaluje się z oboma, docagent "
          "\nprawie wyłącznie z liczbą realnie dotkniętych sekcji.")

    git("checkout", "-q", head_before)
    return 0


if __name__ == "__main__":
    sys.exit(main())
