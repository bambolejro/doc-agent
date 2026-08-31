"""Krok 2: przepisanie wskazanych sekcji (LLM #2).

Trzy decyzje, które tu widać:

* Jedna sekcja = jedno wywołanie. Krótszy kontekst -> mniej tokenów, mniejsze
  ryzyko, że model "przy okazji" przepisze coś, o co nikt nie prosił.
* Wywołania lecą RÓWNOLEGLE (wątki, bo to czekanie na I/O). Przy 3 sekcjach
  czas odpowiedzi to czas najdłuższego wywołania, nie suma.
* Routing modelu: przy dużym blast radius (suma wag sygnałów) podnosimy model,
  bo taka zmiana zwykle wymaga przeredagowania, nie dopisania punktu listy.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from . import prompts
from .config import MODEL_WRITER, MODEL_WRITER_HEAVY, Config
from .llm.base import LLMProvider
from .models import Plan, Section, SectionEdit, Signal
from .planner import signals_for
from .signals import total_weight


def pick_writer_model(signals: list[Signal], cfg: Config) -> str:
    return (MODEL_WRITER_HEAVY
            if total_weight(signals) >= cfg.escalate_weight
            else MODEL_WRITER)


def style_hint(sections: list[Section]) -> str:
    """Kilka słów o konwencjach README - tanie, a mocno poprawia spójność."""
    sample = "\n".join(s.body for s in sections[:6])
    bullets = "-" if "\n- " in sample else ("*" if "\n* " in sample else "-")
    polish_markers = ("ście", "ować", "nie ", "aby ", "które")
    lang = "polski" if any(m in sample for m in polish_markers) else "angielski"
    fenced = "bloki kodu w ``` z nazwą języka" if "```" in sample else "bloki kodu wcięciem"
    return f"język: {lang}; listy zaczynają się od '{bullets}'; {fenced}"


# Próg batchowania: jeśli wszystkie docelowe sekcje razem są krótsze niż tyle
# znaków, opłaca się jedno wywołanie na wszystkie (instrukcja systemowa liczona
# raz). Powyżej progu wracamy do wywołań per sekcja: krótszy kontekst na sekcję
# daje lepszą jakość, a równoległość odzyskuje czas.
BATCH_CHAR_LIMIT = 4_000


def write_sections(provider: LLMProvider, plan: Plan, sections: list[Section],
                   signals: list[Signal], cfg: Config) -> tuple[list[SectionEdit], str]:
    hint = style_hint(sections)

    def one(item) -> SectionEdit | None:
        target = sections[item.section_index] if item.action == "update" else None
        picked = signals_for(item, signals)
        model = pick_writer_model(picked, cfg)
        resp = provider.complete(
            system=prompts.WRITER_SYSTEM,
            user=prompts.writer_user(
                section=target,
                instruction=item.instruction,
                signals=picked,
                new_title=item.new_title,
                readme_style_hint=hint,
            ),
            model=model,
            max_tokens=min(2048, cfg.budget.max_output_tokens),
            task="write",
        )
        body = _strip_wrapper(resp.text)
        if not body.strip():
            return None
        return SectionEdit(
            section_index=item.section_index,
            title=(target.title if target else (item.new_title or "Nowa sekcja")),
            new_body=body,
            action=item.action,
        )

    items = plan.sections[: cfg.budget.max_sections_per_run]
    if not items:
        return [], MODEL_WRITER

    total_chars = sum(
        len(sections[i.section_index].body) if i.action == "update" else 0
        for i in items
    ) + sum(len(i.instruction) for i in items)

    if len(items) > 1 and total_chars <= BATCH_CHAR_LIMIT:
        edits = _write_batched(provider, items, sections, signals, cfg, hint)
        if edits:
            return edits, pick_writer_model(signals, cfg)
        # Batch nie zwrócił poprawnego JSON-a - spadamy na wywołania per sekcja.

    with ThreadPoolExecutor(max_workers=min(4, len(items))) as pool:
        results = list(pool.map(one, items))
    edits = [e for e in results if e is not None]
    return edits, pick_writer_model(signals, cfg)


def _write_batched(provider: LLMProvider, items, sections: list[Section],
                   signals: list[Signal], cfg: Config,
                   hint: str) -> list[SectionEdit]:
    jobs = []
    meta: dict[int, tuple] = {}
    for n, item in enumerate(items):
        target = sections[item.section_index] if item.action == "update" else None
        picked = signals_for(item, signals)
        title = target.title if target else (item.new_title or "Nowa sekcja")
        jobs.append((n, title, item.instruction,
                     target.body if target else "", picked))
        meta[n] = (item, title)

    resp = provider.complete(
        system=prompts.WRITER_BATCH_SYSTEM,
        user=prompts.writer_batch_user(jobs, readme_style_hint=hint),
        model=pick_writer_model(signals, cfg),
        max_tokens=min(4096, cfg.budget.max_output_tokens),
        prefill="{",
        task="write_batch",
    )
    try:
        data = resp.json()
    except (ValueError, KeyError):
        return []

    edits: list[SectionEdit] = []
    for raw in data.get("sections", []):
        n = raw.get("index")
        if n not in meta:
            continue
        item, title = meta[n]
        body = _strip_wrapper(str(raw.get("body", "")))
        if not body.strip():
            continue
        edits.append(SectionEdit(section_index=item.section_index, title=title,
                                 new_body=body, action=item.action))
    return edits


def repair(provider: LLMProvider, edit: SectionEdit, issues: str,
           cfg: Config) -> SectionEdit:
    """Jedna próba naprawy po odrzuceniu przez weryfikator."""
    resp = provider.complete(
        system=prompts.WRITER_SYSTEM,
        user=prompts.repair_user(edit.new_body, issues),
        model=MODEL_WRITER,
        max_tokens=min(2048, cfg.budget.max_output_tokens),
        task="write",
    )
    body = _strip_wrapper(resp.text)
    return SectionEdit(section_index=edit.section_index, title=edit.title,
                       new_body=body or edit.new_body, action=edit.action)


# Otoczki, w które model może zapakować całą odpowiedź. Uwaga: ``` z nazwą
# języka (```bash) to NIE otoczka - to zwykły blok kodu w treści sekcji.
WRAPPER_OPEN = ("```", "```markdown", "```md", "~~~", "~~~markdown")


def _strip_wrapper(text: str) -> str:
    """Usuwa nagłówek sekcji i otaczającą otoczkę markdown, jeśli model je dokleił.

    Rozbieranie otoczki jest celowo zachowawcze: zdejmujemy ją tylko wtedy, gdy
    pierwsza linia to sam znacznik otwarcia, ostatnia to znacznik zamknięcia,
    a w środku jest parzysta liczba ograniczników. Naiwna wersja ("cokolwiek
    zaczynające się od ```") kaleczyła sekcje typu Installation, które
    NORMALNIE zaczynają się blokiem ```bash - i produkowała README
    z niezamkniętym blokiem kodu.
    """
    out = text.strip()
    lines = out.splitlines()
    if (len(lines) >= 2 and lines[0].strip() in WRAPPER_OPEN
            and lines[-1].strip() in ("```", "~~~")):
        inner = lines[1:-1]
        if sum(1 for ln in inner if ln.strip().startswith(("```", "~~~"))) % 2 == 0:
            out = "\n".join(inner).strip()
            lines = out.splitlines()
    if lines and lines[0].lstrip().startswith("#"):
        out = "\n".join(lines[1:]).strip()
    return out + "\n" if out else ""
