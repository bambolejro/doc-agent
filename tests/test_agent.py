"""Testy jednostkowe (stdlib unittest - bez zależności).

    py -m unittest discover -s tests -v

Testujemy to, co MUSI być deterministyczne: triage, ekstrakcję sygnałów,
indeks README, składanie patcha i weryfikator. Warstwa LLM jest za atrapą,
więc te testy nie dotykają sieci i biegną w ~50 ms.
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docagent.config import Config
from docagent.git_source import ChangeSet
from docagent.models import (ChangeKind, FileChange, Relevance, SectionEdit,
                             Signal, SignalKind)
from docagent.readme_index import outline, parse_sections, render, unified_diff
from docagent.signals import extract
from docagent.triage import classify, drop_cosmetic, relevant_paths
from docagent.verifier import verify

README = """\
# projekt

Opis.

## Installation

```bash
pip install -r requirements.txt
```

## Usage

- `--queue` - nazwa kolejki

## License

MIT
"""


def _cs(files: list[FileChange]) -> ChangeSet:
    return ChangeSet(base="A", head="B", files=files, commit_messages=["test"])


class TestTriage(unittest.TestCase):
    def test_odrzuca_szum(self):
        cs = _cs([
            FileChange("poetry.lock", ChangeKind.MODIFIED, 400, 400),
            FileChange("tests/test_cli.py", ChangeKind.MODIFIED, 20, 2),
            FileChange("docs/guide.md", ChangeKind.MODIFIED, 5, 1),
            FileChange("src/app/cli.py", ChangeKind.MODIFIED, 3, 1),
            FileChange("assets/logo.png", ChangeKind.ADDED, 1, 0),
        ])
        classify(cs, Config())
        by_path = {f.path: f.relevance for f in cs.files}
        self.assertIs(by_path["poetry.lock"], Relevance.IGNORED)
        self.assertIs(by_path["tests/test_cli.py"], Relevance.IGNORED)
        self.assertIs(by_path["assets/logo.png"], Relevance.IGNORED)
        self.assertIs(by_path["docs/guide.md"], Relevance.DOC_ITSELF)
        self.assertIs(by_path["src/app/cli.py"], Relevance.DOC_RELEVANT)

    def test_pliki_konfiguracyjne_maja_priorytet(self):
        cs = _cs([
            FileChange("src/app/big.py", ChangeKind.MODIFIED, 500, 300),
            FileChange("Dockerfile", ChangeKind.MODIFIED, 2, 1),
        ])
        classify(cs, Config())
        self.assertEqual(relevant_paths(cs.files, 10)[0], "Dockerfile")

    def test_zmiany_kosmetyczne_odpadaja(self):
        f = FileChange("src/app/cli.py", ChangeKind.MODIFIED, 3, 1,
                       diff="+# nowy komentarz\n-\n+   \n")
        drop_cosmetic([f])
        self.assertIs(f.relevance, Relevance.IGNORED)


class TestSignals(unittest.TestCase):
    def test_wyciaga_flage_env_endpoint_zaleznosc(self):
        files = [
            FileChange("src/app/cli.py", ChangeKind.MODIFIED, 2, 0, diff=(
                '+    parser.add_argument("--max-retries", type=int, default=3)\n'
                '+    timeout = os.getenv("TASKQ_TIMEOUT", "30")\n')),
            FileChange("src/app/api.py", ChangeKind.MODIFIED, 2, 0, diff=(
                '+@app.post("/tasks/{task_id}/retry")\n'
                '+def retry_task(task_id: str):\n')),
            FileChange("requirements.txt", ChangeKind.MODIFIED, 1, 0,
                       diff="+httpx==0.27.2\n"),
        ]
        found = {(s.kind, s.name, s.action) for s in extract(files)}
        self.assertIn((SignalKind.CLI_FLAG, "--max-retries", "added"), found)
        self.assertIn((SignalKind.ENV_VAR, "TASKQ_TIMEOUT", "added"), found)
        self.assertIn((SignalKind.HTTP_ROUTE, "POST /tasks/{task_id}/retry",
                       "added"), found)
        self.assertIn((SignalKind.DEPENDENCY, "httpx", "added"), found)
        self.assertIn((SignalKind.PUBLIC_API, "retry_task", "added"), found)

    def test_pomija_funkcje_prywatne(self):
        f = FileChange("src/app/cli.py", ChangeKind.MODIFIED, 1, 0,
                       diff="+def _describe(args):\n")
        self.assertEqual(extract([f]), [])

    def test_przeniesienie_kodu_nie_generuje_sygnalu(self):
        """Ta sama flaga usunięta i dodana = reformatowanie, nie zmiana API."""
        f = FileChange("src/app/cli.py", ChangeKind.MODIFIED, 1, 1, diff=(
            '-    parser.add_argument("--queue", default="default")\n'
            '+    parser.add_argument("--queue", default=DEFAULT_QUEUE)\n'))
        self.assertEqual(
            [s for s in extract([f]) if s.kind is SignalKind.CLI_FLAG], [])


class TestReadmeIndex(unittest.TestCase):
    def test_parsuje_sekcje(self):
        secs = parse_sections(README)
        self.assertEqual([s.title for s in secs],
                         ["projekt", "Installation", "Usage", "License"])

    def test_ignoruje_naglowki_w_blokach_kodu(self):
        text = "# tytuł\n\n```bash\n# to komentarz, nie nagłówek\n```\n"
        self.assertEqual([s.title for s in parse_sections(text)], ["tytuł"])

    def test_outline_kompresuje_dlugie_readme(self):
        """Sedno oszczędności: planner dostaje spis, nie treść."""
        long_readme = README + "".join(
            f"\n## Sekcja {i}\n\n" + ("Akapit z opisem działania systemu. " * 20)
            + "\n"
            for i in range(12)
        )
        compressed = outline(parse_sections(long_readme))
        self.assertLess(len(compressed), len(long_readme) * 0.35)

    def test_patch_dotyka_tylko_jednej_sekcji(self):
        secs = parse_sections(README)
        usage = next(s for s in secs if s.title == "Usage")
        edit = SectionEdit(section_index=usage.index, title="Usage",
                           new_body="- `--queue` - nazwa kolejki\n"
                                    "- `--max-retries` - liczba ponowień\n")
        new = render(secs, [edit], README)
        diff = unified_diff(README, new)
        added = [ln for ln in diff.splitlines() if ln.startswith("+")
                 and not ln.startswith("+++")]
        removed = [ln for ln in diff.splitlines() if ln.startswith("-")
                   and not ln.startswith("---")]
        self.assertEqual(len(added), 1)
        self.assertEqual(removed, [])
        self.assertIn("## Installation", new)
        self.assertIn("## License", new)


class TestVerifier(unittest.TestCase):
    def setUp(self):
        self.secs = parse_sections(README)
        self.usage = next(s for s in self.secs if s.title == "Usage")

    def _verify(self, new_body: str, signals: list[Signal], in_code=()):
        edit = SectionEdit(section_index=self.usage.index, title="Usage",
                           new_body=new_body)
        new = render(self.secs, [edit], README)
        return verify(README, new, [edit], self.secs, signals,
                      lambda token: token in in_code)

    def test_przepuszcza_udokumentowany_fakt(self):
        sig = Signal(SignalKind.CLI_FLAG, "--max-retries", "added",
                     "src/app/cli.py", 3)
        verdict = self._verify("- `--queue` - nazwa kolejki\n"
                               "- `--max-retries` - liczba ponowień\n", [sig])
        self.assertTrue(verdict.ok, [i.detail for i in verdict.issues])

    def test_blokuje_halucynowana_flage(self):
        verdict = self._verify("- `--queue` - nazwa kolejki\n"
                               "- `--verbose` - gadatliwe logi\n", [])
        self.assertFalse(verdict.ok)
        self.assertTrue(any(i.code == "grounding" for i in verdict.fatal))

    def test_blokuje_halucynowany_url(self):
        verdict = self._verify(
            "- `--queue` - nazwa kolejki\n\nDokumentacja: https://taskq.example/docs\n",
            [])
        self.assertTrue(any("URL" in i.detail for i in verdict.fatal))

    def test_zglasza_pozostawiona_wzmianke_po_usunieciu(self):
        sig = Signal(SignalKind.CLI_FLAG, "--queue", "removed",
                     "src/app/cli.py", 3)
        verdict = self._verify("- `--queue` - nazwa kolejki\n", [sig])
        self.assertTrue(any(i.code == "stale" for i in verdict.issues))

    def test_blokuje_wypatroszony_blok_kodu(self):
        secs = parse_sections(README)
        inst = next(s for s in secs if s.title == "Installation")
        edit = SectionEdit(section_index=inst.index, title="Installation",
                           new_body="```bash\n```\n")
        new = render(secs, [edit], README)
        verdict = verify(README, new, [edit], secs, [], lambda t: True)
        self.assertFalse(verdict.ok)

    def test_blokuje_zmiane_poza_planem(self):
        edit = SectionEdit(section_index=self.usage.index, title="Usage",
                           new_body="- `--queue` - nazwa kolejki\n")
        new = render(self.secs, [edit], README).replace("MIT", "Apache-2.0")
        verdict = verify(README, new, [edit], self.secs, [], lambda t: True)
        self.assertFalse(verdict.ok)
        self.assertTrue(any(i.code == "scope" for i in verdict.fatal))


if __name__ == "__main__":
    unittest.main(verbosity=2)
