"""Warstwa dostępu do repozytorium.

Świadomie NIE używamy bibliotek typu GitPython - `git` jest w każdym CI,
a subprocess jest szybszy niż import ciężkiej zależności. Diff pobieramy
w dwóch krokach: najpierw tani `--name-status` (kilkaset bajtów), potem
pełny diff TYLKO dla plików, które przeszły triage. To pierwsza i największa
oszczędność: nigdy nie materializujemy diffu lockfile'a o 40k linii.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass

from .models import ChangeKind, FileChange


class GitError(RuntimeError):
    pass


def _run(repo: str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} -> {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


@dataclass
class ChangeSet:
    base: str
    head: str
    files: list[FileChange]
    commit_messages: list[str]

    @property
    def fingerprint(self) -> str:
        """Stabilny identyfikator zmiany - klucz cache'u."""
        import hashlib

        h = hashlib.sha256()
        for f in sorted(self.files, key=lambda x: x.path):
            h.update(f"{f.path}|{f.kind.value}|{f.added}|{f.removed}\n".encode())
        return h.hexdigest()[:16]


_KIND_MAP = {"A": ChangeKind.ADDED, "M": ChangeKind.MODIFIED,
             "D": ChangeKind.DELETED, "R": ChangeKind.RENAMED}


def collect_changeset(repo: str, base: str, head: str = "HEAD") -> ChangeSet:
    """Etap 1: lista zmienionych plików + statystyki. Koszt: ~1 wywołanie gita."""
    raw = _run(repo, "diff", "--numstat", "--find-renames", f"{base}..{head}")
    stats: dict[str, tuple[int, int]] = {}
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, removed, path = parts[0], parts[1], parts[-1]
        stats[path] = (
            int(added) if added.isdigit() else 0,
            int(removed) if removed.isdigit() else 0,
        )

    raw_status = _run(repo, "diff", "--name-status", "--find-renames", f"{base}..{head}")
    files: list[FileChange] = []
    for line in raw_status.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        code = parts[0]
        kind = _KIND_MAP.get(code[0], ChangeKind.MODIFIED)
        old_path = None
        if kind is ChangeKind.RENAMED and len(parts) >= 3:
            old_path, path = parts[1], parts[2]
        else:
            path = parts[1]
        added, removed = stats.get(path, (0, 0))
        files.append(FileChange(path=path, kind=kind, added=added,
                                removed=removed, old_path=old_path))

    messages = [
        m.strip() for m in
        _run(repo, "log", "--format=%s%n%b---END---", f"{base}..{head}")
        .split("---END---") if m.strip()
    ]
    return ChangeSet(base=base, head=head, files=files, commit_messages=messages)


def load_diffs(repo: str, cs: ChangeSet, paths: list[str], max_chars: int) -> None:
    """Etap 2: pełny diff tylko dla wskazanych plików (po triage'u).

    Jedno wywołanie gita na wszystkie pliki - nie N wywołań.
    """
    if not paths:
        return
    raw = _run(repo, "diff", "-U2", "--no-color", f"{cs.base}..{cs.head}", "--", *paths)
    by_path: dict[str, list[str]] = {}
    current: str | None = None
    for line in raw.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/")[-1]
            by_path[current] = []
        elif current is not None:
            if line.startswith(("index ", "--- ", "+++ ", "new file mode",
                                "deleted file mode", "similarity index",
                                "rename from", "rename to")):
                continue
            by_path[current].append(line)
    for f in cs.files:
        if f.path in by_path:
            f.diff = "\n".join(by_path[f.path])[:max_chars]


def file_content(repo: str, rev: str, path: str) -> str:
    """Treść pliku w danej rewizji (do groundingu - weryfikacji faktów)."""
    try:
        return _run(repo, "show", f"{rev}:{path}")
    except GitError:
        return ""


def tracked_files(repo: str, rev: str = "HEAD") -> list[str]:
    try:
        return _run(repo, "ls-tree", "-r", "--name-only", rev).splitlines()
    except GitError:
        return []
