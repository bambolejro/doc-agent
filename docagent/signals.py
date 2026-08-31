"""Ekstrakcja sygnałów - drugi (i najważniejszy) mechanizm oszczędzania tokenów.

Zamiast wysyłać do modelu surowy diff (setki linii szumu: zmiany zmiennych
lokalnych, refaktory, typowanie), wyciągamy z niego regexami/AST listę
atomowych FAKTÓW, które faktycznie mogą wymagać zmiany README:

    "dodano flagę --max-retries", "usunięto ENV DATABASE_URL",
    "dodano endpoint POST /users", "doszła zależność httpx"

Każdy fakt to ~10-20 tokenów zamiast ~500 tokenów diffu. Dodatkowo każdy
sygnał nosi ze sobą linijkę kodu jako dowód - to samo pole służy potem
weryfikatorowi do sprawdzenia, czy model nie zmyślił.

Kompromis, który świadomie akceptujemy: regexy nie wychwycą wszystkiego
(np. zmiany semantyki wewnątrz funkcji). Dlatego pipeline ma safety net -
jeśli diff jest duży, a sygnałów zero, dokładamy skrócony diff do promptu
plannera (patrz pipeline._fallback_diff).
"""
from __future__ import annotations

import ast
import re

from .models import FileChange, Relevance, Signal, SignalKind

# --- Wzorce dla języków skryptowych --------------------------------------
RE_CLI = re.compile(r"""add_argument\(\s*["'](--?[\w-]+)["']""")
RE_CLICK = re.compile(r"""@(?:click|typer)\.[\w.]*option\(\s*["'](--?[\w-]+)["']""")
RE_ARG_JS = re.compile(r"""\.option\(\s*["'](--?[\w-]+)""")
RE_ENV = re.compile(
    r"""(?:os\.environ(?:\.get)?[\[(]|os\.getenv\(|getenv\(|process\.env\.)"""
    r"""\s*["']?([A-Z][A-Z0-9_]{2,})"""
)
RE_ENV_DECL = re.compile(r"""^([A-Z][A-Z0-9_]{2,})\s*=""")
RE_ROUTE_PY = re.compile(
    r"""@(?:app|router|api|bp|blueprint)\.(get|post|put|patch|delete|route)"""
    r"""\(\s*["']([^"']+)["']""",
    re.I,
)
RE_ROUTE_JS = re.compile(
    r"""(?:app|router)\.(get|post|put|patch|delete)\(\s*["']([^"']+)["']"""
)
RE_DEF = re.compile(r"""^\s*(?:async\s+)?def\s+([a-zA-Z]\w*)\s*\(""")
RE_CLASS = re.compile(r"""^\s*class\s+([A-Z]\w*)""")
RE_EXPORT_TS = re.compile(
    r"""^\s*export\s+(?:async\s+)?(?:function|class|const)\s+([a-zA-Z]\w*)"""
)
RE_MAKE_TARGET = re.compile(r"""^([a-zA-Z][\w.-]*):(?!=)""")
RE_DOCKER_EXPOSE = re.compile(r"""^EXPOSE\s+(\d+)""", re.I)
RE_DOCKER_ENV = re.compile(r"""^ENV\s+([A-Z][A-Z0-9_]+)""", re.I)
RE_REQ = re.compile(r"""^([A-Za-z][\w.\-]+)\s*(?:[=<>!~]=|$)""")
RE_DEP_TOML_JSON = re.compile(
    r"""["']?([A-Za-z][\w.\-@/]+)["']?\s*[:=]\s*["'][\^~>=<\d]"""
)
RE_MAIN_GUARD = re.compile(r"""__name__\s*==\s*["']__main__["']""")

WEIGHTS = {
    SignalKind.CLI_FLAG: 3,
    SignalKind.ENV_VAR: 3,
    SignalKind.HTTP_ROUTE: 3,
    SignalKind.ENTRYPOINT: 3,
    SignalKind.DEPENDENCY: 2,
    SignalKind.PUBLIC_API: 2,
    SignalKind.CONFIG_FILE: 2,
    SignalKind.SCRIPT: 2,
    SignalKind.REMOVAL: 1,
}


def _diff_lines(diff: str) -> list[tuple[str, str]]:
    """Zwraca [(action, treść)] gdzie action to 'added' albo 'removed'."""
    out: list[tuple[str, str]] = []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            out.append(("added", line[1:]))
        elif line.startswith("-"):
            out.append(("removed", line[1:]))
    return out


def _emit(sink: dict[str, Signal], kind: SignalKind, name: str, action: str,
          file: str, context: str) -> None:
    sig = Signal(kind=kind, name=name, action=action, file=file,
                 weight=WEIGHTS.get(kind, 1), context=context.strip()[:160])
    key = sig.key()
    # Ten sam fakt dodany i usunięty w jednym diffie = przeniesienie kodu,
    # nie zmiana kontraktu. Znosimy takie pary.
    twin = f"{kind.value}:{'removed' if action == 'added' else 'added'}:{name}"
    if twin in sink:
        del sink[twin]
        return
    sink.setdefault(key, sig)


def _python_api_signals(f: FileChange, sink: dict[str, Signal]) -> None:
    """Publiczne API pythonowe wyciągamy z diffu linia po linii."""
    for action, text in _diff_lines(f.diff):
        m = RE_DEF.match(text) or RE_CLASS.match(text)
        if m and not m.group(1).startswith("_"):
            _emit(sink, SignalKind.PUBLIC_API, m.group(1), action, f.path, text)


def extract_from_file(f: FileChange, sink: dict[str, Signal]) -> None:
    path = f.path.replace("\\", "/")
    base = path.rsplit("/", 1)[-1]

    for action, text in _diff_lines(f.diff):
        stripped = text.strip()

        for rx in (RE_CLI, RE_CLICK, RE_ARG_JS):
            for m in rx.finditer(text):
                _emit(sink, SignalKind.CLI_FLAG, m.group(1), action, path, text)

        for m in RE_ENV.finditer(text):
            _emit(sink, SignalKind.ENV_VAR, m.group(1), action, path, text)

        for rx in (RE_ROUTE_PY, RE_ROUTE_JS):
            for m in rx.finditer(text):
                verb = m.group(1).upper()
                verb = "ANY" if verb == "ROUTE" else verb
                _emit(sink, SignalKind.HTTP_ROUTE, f"{verb} {m.group(2)}",
                      action, path, text)

        if base == "Dockerfile":
            m = RE_DOCKER_EXPOSE.match(stripped)
            if m:
                _emit(sink, SignalKind.CONFIG_FILE, f"port {m.group(1)}",
                      action, path, text)
            m = RE_DOCKER_ENV.match(stripped)
            if m:
                _emit(sink, SignalKind.ENV_VAR, m.group(1), action, path, text)

        if base == "Makefile":
            m = RE_MAKE_TARGET.match(text)
            if m:
                _emit(sink, SignalKind.SCRIPT, f"make {m.group(1)}",
                      action, path, text)

        if base == "requirements.txt":
            m = RE_REQ.match(stripped)
            if m:
                _emit(sink, SignalKind.DEPENDENCY, m.group(1), action, path, text)
        elif base in (".env.example", "env.example"):
            m = RE_ENV_DECL.match(stripped)
            if m:
                _emit(sink, SignalKind.ENV_VAR, m.group(1), action, path, text)
        elif base in ("pyproject.toml", "package.json") and stripped:
            m = RE_DEP_TOML_JSON.match(stripped)
            if m:
                _emit(sink, SignalKind.DEPENDENCY, m.group(1), action, path, text)

        if path.endswith((".ts", ".tsx", ".js", ".jsx")):
            m = RE_EXPORT_TS.match(text)
            if m:
                _emit(sink, SignalKind.PUBLIC_API, m.group(1), action, path, text)

        if RE_MAIN_GUARD.search(stripped):
            _emit(sink, SignalKind.ENTRYPOINT, path, action, path, text)

    if path.endswith(".py"):
        _python_api_signals(f, sink)


def extract(files: list[FileChange]) -> list[Signal]:
    sink: dict[str, Signal] = {}
    for f in files:
        if f.relevance is not Relevance.DOC_RELEVANT or not f.diff:
            continue
        extract_from_file(f, sink)

    # Nowy/usunięty plik to sam w sobie sygnał (README często wymienia strukturę).
    for f in files:
        if f.relevance is not Relevance.DOC_RELEVANT:
            continue
        base = f.path.replace("\\", "/").rsplit("/", 1)[-1]
        if f.kind.value == "A" and base in ("Dockerfile", "docker-compose.yml",
                                            "Makefile", "pyproject.toml"):
            _emit(sink, SignalKind.CONFIG_FILE, base, "added", f.path,
                  "nowy plik konfiguracyjny")
        if f.kind.value == "D":
            _emit(sink, SignalKind.REMOVAL, f.path, "removed", f.path,
                  "plik usunięty")

    sigs = list(sink.values())
    sigs.sort(key=lambda s: (-s.weight, s.kind.value, s.name))
    return sigs


def public_api_from_source(source: str) -> set[str]:
    """Pomocnik dla weryfikatora: publiczne symbole z pełnego pliku .py."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    return {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and not node.name.startswith("_")
    }


def total_weight(signals: list[Signal]) -> int:
    return sum(s.weight for s in signals)
