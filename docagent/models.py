"""Struktury danych przepływające przez pipeline agenta.

Wszystko jest zwykłym dataclassem - żadnej magii, łatwo serializować do JSON
(potrzebne dla cache'u i dla logów w CI).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any


class ChangeKind(str, Enum):
    ADDED = "A"
    MODIFIED = "M"
    DELETED = "D"
    RENAMED = "R"


class Relevance(str, Enum):
    """Wynik deterministycznego triage'u (Gate 0) - zero tokenów."""

    DOC_RELEVANT = "doc_relevant"   # może wpływać na README -> idzie dalej
    IGNORED = "ignored"             # lockfile, test, formatowanie -> odrzucone
    DOC_ITSELF = "doc_itself"       # sama dokumentacja - nie zapętlamy agenta


@dataclass
class FileChange:
    path: str
    kind: ChangeKind
    added: int = 0
    removed: int = 0
    relevance: Relevance = Relevance.DOC_RELEVANT
    reason: str = ""            # dlaczego odrzucone/przyjęte (do logu)
    diff: str = ""              # unified diff, wypełniany tylko dla przyjętych plików
    old_path: str | None = None


class SignalKind(str, Enum):
    """Typy faktów, które realnie zmieniają README."""

    PUBLIC_API = "public_api"          # nowa/usunięta funkcja/klasa publiczna
    CLI_FLAG = "cli_flag"              # argparse / click / typer
    ENV_VAR = "env_var"                # os.environ / getenv / settings
    DEPENDENCY = "dependency"          # requirements / pyproject / package.json
    HTTP_ROUTE = "http_route"          # FastAPI / Flask / Express
    ENTRYPOINT = "entrypoint"          # nowy skrypt / __main__ / bin
    CONFIG_FILE = "config_file"        # docker-compose, Dockerfile, .env.example
    SCRIPT = "script"                  # make target, npm script
    REMOVAL = "removal"                # usunięcie czegoś, co README może opisywać


@dataclass
class Signal:
    """Jeden atomowy fakt wyciągnięty z diffu - bez udziału LLM."""

    kind: SignalKind
    name: str                  # np. "--max-retries", "DATABASE_URL", "POST /users"
    action: str                # "added" | "removed" | "changed"
    file: str
    weight: int = 1            # 3 = prawie na pewno dotyka README, 1 = może
    context: str = ""          # 1-2 linie kodu jako dowód (grounding)

    def key(self) -> str:
        return f"{self.kind.value}:{self.action}:{self.name}"


@dataclass
class Section:
    """Sekcja README wyodrębniona po nagłówkach markdown."""

    index: int
    level: int
    title: str
    body: str
    start_line: int
    end_line: int

    @property
    def slug(self) -> str:
        return self.title.strip().lower().replace(" ", "-")

    def summary(self, limit: int = 160) -> str:
        flat = " ".join(self.body.split())
        return flat[:limit]


@dataclass
class SectionPlan:
    """Decyzja plannera (LLM #1) dla jednej sekcji README."""

    section_index: int
    action: str                 # "update" | "create" | "skip"
    instruction: str            # co konkretnie zmienić
    signal_keys: list[str] = field(default_factory=list)
    new_title: str | None = None   # dla action == "create"


@dataclass
class Plan:
    needs_update: bool
    rationale: str
    sections: list[SectionPlan] = field(default_factory=list)


@dataclass
class SectionEdit:
    """Wynik writera (LLM #2) - nowa treść jednej sekcji."""

    section_index: int
    title: str
    new_body: str
    action: str = "update"


@dataclass
class VerdictIssue:
    code: str
    detail: str
    fatal: bool = False


@dataclass
class Verdict:
    ok: bool
    issues: list[VerdictIssue] = field(default_factory=list)

    @property
    def fatal(self) -> list[VerdictIssue]:
        return [i for i in self.issues if i.fatal]


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_hits: int = 0
    latency_s: float = 0.0
    per_call: list[dict[str, Any]] = field(default_factory=list)

    def merge(self, other: "Usage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_input_tokens += other.cached_input_tokens
        self.cache_hits += other.cache_hits
        self.latency_s += other.latency_s
        self.per_call.extend(other.per_call)


@dataclass
class RunResult:
    changed: bool
    reason: str
    old_readme: str = ""
    new_readme: str = ""
    diff: str = ""
    plan: Plan | None = None
    signals: list[Signal] = field(default_factory=list)
    files: list[FileChange] = field(default_factory=list)
    verdict: Verdict | None = None
    usage: Usage = field(default_factory=Usage)
    stage_timings: dict[str, float] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)
