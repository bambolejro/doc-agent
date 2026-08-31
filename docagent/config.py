"""Konfiguracja agenta. Wszystko w jednym miejscu, żeby dało się tuningować
bez grzebania w kodzie (i żeby CI mogło nadpisać przez env/flagi)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

# --- Routing modeli -------------------------------------------------------
# Tanie zadanie klasyfikacyjne (JSON in -> JSON out) leci na Haiku.
# Pisanie prozy dokumentacyjnej leci na Sonneta.
# Opus rezerwujemy na zmiany o dużym "blast radius" (patrz escalate_weight).
MODEL_PLANNER = os.getenv("DOCAGENT_MODEL_PLANNER", "claude-haiku-4-5-20251001")
MODEL_WRITER = os.getenv("DOCAGENT_MODEL_WRITER", "claude-sonnet-5")
MODEL_WRITER_HEAVY = os.getenv("DOCAGENT_MODEL_WRITER_HEAVY", "claude-opus-5")

# Cena $/1M tokenów - tylko do raportowania kosztu w metrykach.
PRICES = {
    "claude-haiku-4-5-20251001": (1.00, 5.00),
    "claude-sonnet-5": (3.00, 15.00),
    "claude-opus-5": (15.00, 75.00),
    "mock": (0.0, 0.0),
}


@dataclass
class Budget:
    """Twarde limity - agent w CI nie może uciec z kosztami."""

    max_llm_calls: int = 12
    max_input_tokens: int = 60_000
    max_output_tokens: int = 8_000
    max_sections_per_run: int = 4
    max_diff_chars_per_file: int = 6_000
    max_files: int = 40


@dataclass
class Config:
    repo: str = "."
    readme: str = "README.md"
    base: str = "HEAD~1"
    head: str = "HEAD"
    mode: str = "propose"              # propose | apply | check
    budget: Budget = field(default_factory=Budget)
    provider: str = "auto"             # auto | anthropic | mock
    cache_dir: str = ".docagent-cache"
    use_cache: bool = True
    escalate_weight: int = 8           # suma wag sygnałów -> mocniejszy writer
    verify_retries: int = 1
    verbose: bool = False

    # Ścieżki, których nigdy nie czytamy (Gate 0). Kolejność: najpierw ignore.
    ignore_globs: tuple[str, ...] = (
        "*.lock", "*.lockb", "package-lock.json", "poetry.lock", "uv.lock",
        "*.min.js", "*.min.css", "*.map",
        "*.png", "*.jpg", "*.jpeg", "*.gif", "*.svg", "*.ico", "*.pdf",
        "*.csv", "*.parquet", "*.ipynb",
        "**/__pycache__/**", "**/.venv/**", "**/node_modules/**", "**/dist/**",
        "**/build/**", "**/.git/**", "**/vendor/**",
        "**/test_*.py", "**/*_test.py", "**/tests/**", "**/*.spec.ts",
        "**/*.test.ts", "**/*.test.js", "**/__tests__/**",
        "**/.github/**", "**/migrations/**", "**/fixtures/**",
        "*.snap", "*.pyc", "*.so", "*.dll",
    )
    doc_globs: tuple[str, ...] = ("*.md", "*.mdx", "*.rst", "docs/**")

    @property
    def readme_path(self) -> str:
        return os.path.join(self.repo, self.readme)
