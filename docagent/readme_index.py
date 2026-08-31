"""Indeks README: rozbicie pliku na sekcje i złożenie go z powrotem.

Po co: README bywa długie (5-20k tokenów). Wysyłanie całości przy każdej
zmianie kodu jest marnotrawstwem. Dzielimy plik na sekcje po nagłówkach,
do plannera wysyłamy tylko *spis* (numer, tytuł, 160 znaków streszczenia),
a pełną treść - tylko tych 1-3 sekcji, które planner wskazał.

Patch aplikujemy chirurgicznie: podmieniamy zakres linii jednej sekcji,
resztę pliku zostawiamy bajt w bajt. Dzięki temu agent nie może "przy okazji"
przepisać całego README (klasyczny problem generowania całych plików).
"""
from __future__ import annotations

import difflib
import hashlib
import re

from .models import Section, SectionEdit

RE_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
RE_FENCE = re.compile(r"^\s*(```|~~~)")


def parse_sections(text: str) -> list[Section]:
    """Nagłówki wewnątrz bloków kodu są ignorowane (komentarze bashowe!)."""
    lines = text.splitlines()
    in_fence = False
    heads: list[tuple[int, int, str]] = []  # (line_idx, level, title)
    for i, line in enumerate(lines):
        if RE_FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = RE_HEADING.match(line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2).strip()))

    sections: list[Section] = []
    if not heads or heads[0][0] > 0:
        end = heads[0][0] if heads else len(lines)
        preamble = "\n".join(lines[:end])
        if preamble.strip():
            sections.append(Section(index=0, level=0, title="(preambuła)",
                                    body=preamble, start_line=0, end_line=end))

    for n, (start, level, title) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        body = "\n".join(lines[start + 1:end])
        sections.append(Section(index=len(sections), level=level, title=title,
                                body=body, start_line=start, end_line=end))
    return sections


def outline(sections: list[Section], summary_chars: int = 160) -> str:
    """Kompaktowy spis treści dla plannera - to jest cały README w ~200 tokenach."""
    rows = []
    for s in sections:
        prefix = "#" * s.level if s.level else "-"
        rows.append(f"[{s.index}] {prefix} {s.title} :: {s.summary(summary_chars)}")
    return "\n".join(rows)


def render(sections: list[Section], edits: list[SectionEdit],
           original: str) -> str:
    """Składa nowy README: tylko sekcje z `edits` są podmieniane."""
    lines = original.splitlines()
    by_index = {e.section_index: e for e in edits if e.action == "update"}
    out: list[str] = []
    consumed = 0

    for s in sections:
        if s.start_line > consumed:
            out.extend(lines[consumed:s.start_line])
        edit = by_index.get(s.index)
        if s.level:
            heading = "#" * s.level + " " + (edit.title if edit else s.title)
            out.append(heading)
            body = edit.new_body if edit else s.body
            # Model zwraca treść bez otaczających pustych linii; przywracamy je,
            # żeby patch dotykał tylko realnie zmienionych wierszy, a nie
            # formatowania sąsiedztwa nagłówków.
            if edit and body.strip():
                body = "\n" + body.strip("\n") + "\n"
        else:
            body = edit.new_body if edit else s.body
        # split("\n"), nie splitlines(): splitlines() gubi ostatnią pustą linię,
        # czyli oddech przed kolejnym nagłówkiem - a to zmieniałoby cały plik.
        out.extend(body.split("\n"))
        consumed = s.end_line

    if consumed < len(lines):
        out.extend(lines[consumed:])

    # Nowe sekcje dopinamy na końcu, przed ewentualną stopką licencyjną.
    new_sections = [e for e in edits if e.action == "create"]
    if new_sections:
        anchor = _footer_anchor(out)
        block: list[str] = []
        for e in new_sections:
            block.append("")
            block.append(f"## {e.title}")
            block.append("")
            block.extend(e.new_body.strip().splitlines())
        out[anchor:anchor] = block

    text = "\n".join(out).rstrip() + "\n"
    return re.sub(r"\n{4,}", "\n\n\n", text)


def _footer_anchor(lines: list[str]) -> int:
    """Indeks, przed który wstawiamy nowe sekcje (nad License/Licencja)."""
    for i, line in enumerate(lines):
        m = RE_HEADING.match(line)
        if m and m.group(2).strip().lower() in ("license", "licence", "licencja"):
            return i
    return len(lines)


def unified_diff(old: str, new: str, path: str = "README.md") -> str:
    return "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}", n=3,
    ))


def readme_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
