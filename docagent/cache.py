"""Cache na dysku - trzeci mechanizm oszczędzania tokenów.

Dwa poziomy:

* wynik całego uruchomienia, kluczowany po (odcisk zmian + hash README).
  Ponowne odpalenie na tym samym PR (a to się dzieje: rerun CI, kolejny push
  do niezmienionych plików) kosztuje 0 tokenów i ~50 ms.
* cache pojedynczej sekcji, kluczowany po (instrukcja + fakty + treść sekcji).
  Gdy do PR-a dojdzie commit dotykający tylko jednej sekcji, pozostałe
  odpowiedzi bierzemy z dysku.

W CI katalog cache'u wystarczy podpiąć pod actions/cache.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any


class Cache:
    def __init__(self, directory: str, enabled: bool = True, ttl_days: int = 30):
        self.dir = directory
        self.enabled = enabled
        self.ttl = ttl_days * 86400
        self.hits = 0
        self.misses = 0
        if enabled:
            os.makedirs(directory, exist_ok=True)

    @staticmethod
    def key(*parts: str) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(p.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()[:24]

    def _path(self, key: str) -> str:
        return os.path.join(self.dir, f"{key}.json")

    def get(self, key: str) -> Any | None:
        if not self.enabled:
            return None
        path = self._path(key)
        try:
            stat = os.stat(path)
        except OSError:
            self.misses += 1
            return None
        if time.time() - stat.st_mtime > self.ttl:
            self.misses += 1
            return None
        try:
            with open(path, encoding="utf-8") as fh:
                self.hits += 1
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            self.misses += 1
            return None

    def put(self, key: str, value: Any) -> None:
        if not self.enabled:
            return
        tmp = self._path(key) + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(value, fh, ensure_ascii=False)
            os.replace(tmp, self._path(key))
        except OSError:
            pass
