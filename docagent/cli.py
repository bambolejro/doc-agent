"""CLI agenta.

    py -m docagent run --repo ../projekt --base origin/main --mode propose

Tryby:
  propose  - liczy patch, wypisuje diff i raport, NIE dotyka plików (default)
  apply    - zapisuje nowy README (do użycia na branchu PR-a)
  check    - jak propose, ale kod wyjścia 1, gdy README jest nieaktualne
             (do bramki w CI: "PR zmienia API, a dokumentacji nie ruszył")
"""
from __future__ import annotations

import argparse
import json
import sys

from .config import Budget, Config
from .metrics import pr_comment, report
from .pipeline import run


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="docagent",
                                description="Agent aktualizujący README na podstawie zmian w repo")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="przeanalizuj zmiany i zaktualizuj dokumentację")
    r.add_argument("--repo", default=".", help="ścieżka do repozytorium git")
    r.add_argument("--readme", default="README.md", help="plik dokumentacji")
    r.add_argument("--base", default="HEAD~1", help="rewizja bazowa (np. origin/main)")
    r.add_argument("--head", default="HEAD", help="rewizja docelowa")
    r.add_argument("--mode", choices=("propose", "apply", "check"), default="propose")
    r.add_argument("--provider", choices=("auto", "anthropic", "mock"), default="auto",
                   help="auto = anthropic, jeśli jest ANTHROPIC_API_KEY, inaczej mock")
    r.add_argument("--no-cache", action="store_true")
    r.add_argument("--max-sections", type=int, default=4)
    r.add_argument("--max-llm-calls", type=int, default=12)
    r.add_argument("--json", action="store_true", help="wypisz wynik jako JSON")
    r.add_argument("--comment-file", help="zapisz komentarz do PR w tym pliku")
    r.add_argument("--quiet", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    # Windows: domyślna strona kodowa konsoli psuje polskie znaki w raporcie.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    args = build_parser().parse_args(argv)
    if args.command != "run":
        return 2

    cfg = Config(
        repo=args.repo,
        readme=args.readme,
        base=args.base,
        head=args.head,
        mode=args.mode,
        provider=args.provider,
        use_cache=not args.no_cache,
        budget=Budget(max_sections_per_run=args.max_sections,
                      max_llm_calls=args.max_llm_calls),
    )

    result = run(cfg)

    if args.json:
        payload = {
            "changed": result.changed,
            "reason": result.reason,
            "diff": result.diff,
            "signals": [
                {"kind": s.kind.value, "name": s.name, "action": s.action,
                 "file": s.file, "weight": s.weight}
                for s in result.signals
            ],
            "usage": {
                "calls": result.usage.calls,
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "cached_input_tokens": result.usage.cached_input_tokens,
                "cache_hits": result.usage.cache_hits,
                "latency_s": result.usage.latency_s,
                "per_call": result.usage.per_call,
            },
            "timings": result.stage_timings,
            "issues": [
                {"code": i.code, "detail": i.detail, "fatal": i.fatal}
                for i in (result.verdict.issues if result.verdict else [])
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif not args.quiet:
        print(report(result, cfg.mode))
        if result.diff:
            print("\n--- proponowany patch " + "-" * 42)
            print(result.diff)

    if args.comment_file:
        with open(args.comment_file, "w", encoding="utf-8") as fh:
            fh.write(pr_comment(result, cfg.readme))

    if cfg.mode == "check" and result.changed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
