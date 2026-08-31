"""Gate 0 - deterministyczny filtr. Zero tokenów, ~milisekundy.

Zasada: LLM jest najdroższym i najwolniejszym elementem pipeline'u, więc
wpuszczamy do niego tylko to, co ma szansę zmienić README. Odrzucamy:

* pliki nieistotne dla użytkownika repo (lockfile, snapshoty, assety, testy),
* zmiany czysto kosmetyczne (whitespace, przeniesienie importów, komentarze),
* samą dokumentację (inaczej agent zapętla się na własnym outpucie).

W praktyce na typowym PR to odrzuca 60-90% bajtów diffu.
"""
from __future__ import annotations

import fnmatch

from .config import Config
from .git_source import ChangeSet
from .models import ChangeKind, FileChange, Relevance

# Rozszerzenia, w których w ogóle szukamy sygnałów dokumentacyjnych.
CODE_SUFFIXES = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".kt",
    ".rb", ".php", ".cs", ".sh", ".ps1",
)
CONFIG_FILES = (
    "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
    "package.json", "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
    "Makefile", ".env.example", "env.example", "compose.yaml",
)


def _matches(path: str, globs: tuple[str, ...]) -> str | None:
    norm = path.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    for g in globs:
        if fnmatch.fnmatch(norm, g) or fnmatch.fnmatch(base, g):
            return g
    return None


def _is_cosmetic(f: FileChange) -> bool:
    """Diff, w którym każda dodana/usunięta linia jest pusta lub komentarzem.

    Uruchamiane po pobraniu diffu; dla plików bez diffu zwraca False.
    """
    if not f.diff:
        return False
    meaningful = 0
    for line in f.diff.splitlines():
        if not line or line[0] not in "+-":
            continue
        payload = line[1:].strip()
        if not payload:
            continue
        if payload.startswith(("#", "//", "/*", "*", '"""', "'''")):
            continue
        meaningful += 1
    return meaningful == 0


def classify(cs: ChangeSet, cfg: Config) -> list[FileChange]:
    """Nadaje każdemu plikowi Relevance. Nie czyta zawartości plików."""
    for f in cs.files:
        norm = f.path.replace("\\", "/")
        hit = _matches(norm, cfg.ignore_globs)
        if hit:
            f.relevance = Relevance.IGNORED
            f.reason = f"ignore-glob {hit}"
            continue
        if _matches(norm, cfg.doc_globs):
            f.relevance = Relevance.DOC_ITSELF
            f.reason = "to sama dokumentacja"
            continue
        base = norm.rsplit("/", 1)[-1]
        if base in CONFIG_FILES or norm.endswith(CODE_SUFFIXES):
            f.relevance = Relevance.DOC_RELEVANT
            f.reason = "kod lub plik konfiguracyjny"
            continue
        f.relevance = Relevance.IGNORED
        f.reason = "typ pliku bez wpływu na README"
    return cs.files


def relevant_paths(files: list[FileChange], budget_max_files: int) -> list[str]:
    """Ścieżki do pobrania pełnego diffu, posortowane po 'gęstości sygnału'.

    Nowe pliki i pliki konfiguracyjne najpierw - one najczęściej wymagają
    zmiany README. Duże refaktory (setki linii w jednym pliku) na końcu.
    """
    def score(f: FileChange) -> tuple[int, int]:
        prio = 0
        base = f.path.replace("\\", "/").rsplit("/", 1)[-1]
        if base in CONFIG_FILES:
            prio -= 3
        if f.kind in (ChangeKind.ADDED, ChangeKind.DELETED):
            prio -= 2
        return (prio, -(f.added + f.removed))

    rel = [f for f in files if f.relevance is Relevance.DOC_RELEVANT]
    rel.sort(key=score)
    return [f.path for f in rel[:budget_max_files]]


def drop_cosmetic(files: list[FileChange]) -> list[FileChange]:
    """Druga faza Gate 0 - po wczytaniu diffów odrzucamy zmiany kosmetyczne."""
    for f in files:
        if f.relevance is Relevance.DOC_RELEVANT and _is_cosmetic(f):
            f.relevance = Relevance.IGNORED
            f.reason = "tylko komentarze/whitespace"
    return files


def triage_stats(files: list[FileChange]) -> dict[str, int]:
    out = {"total": len(files), "relevant": 0, "ignored": 0, "docs": 0,
           "diff_chars": 0}
    for f in files:
        if f.relevance is Relevance.DOC_RELEVANT:
            out["relevant"] += 1
            out["diff_chars"] += len(f.diff)
        elif f.relevance is Relevance.DOC_ITSELF:
            out["docs"] += 1
        else:
            out["ignored"] += 1
    return out
