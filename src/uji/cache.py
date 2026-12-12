"""Answers cached on disk, so re-running after changing an assertion costs nothing."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .providers import Completion, Message


class Cache:
    def __init__(self, path: str | Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, text TEXT NOT NULL, latency_ms REAL,"
            " tokens_in INTEGER, tokens_out INTEGER, created_at REAL NOT NULL)"
        )

    @staticmethod
    def key(fingerprint: dict[str, Any], messages: list[Message]) -> str:
        blob = json.dumps(
            {"provider": fingerprint, "messages": [[m.role, m.content] for m in messages]},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, key: str) -> Completion | None:
        row = self.db.execute(
            "SELECT text, latency_ms, tokens_in, tokens_out FROM answers WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return Completion(row[0], row[1] or 0.0, row[2], row[3], cached=True)

    def put(self, key: str, completion: Completion) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?, ?, ?)",
            (key, completion.text, completion.latency_ms, completion.tokens_in, completion.tokens_out, time.time()),
        )

    def clear(self) -> int:
        return self.db.execute("DELETE FROM answers").rowcount

    def close(self) -> None:
        self.db.close()
