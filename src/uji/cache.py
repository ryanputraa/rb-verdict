"""Answers cached on disk, so re-running after changing an assertion costs nothing."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .providers import Completion, Message

#: Part of every key, so a change in how keys are built never serves an old answer.
KEY_VERSION = 2


class Cache:
    """A SQLite file of answers, keyed by a hash of the provider's settings and the messages.

    The key holds every setting that can change an answer (model, base URL, sampling settings,
    extra body, the command) and never an API key: keys come from the environment, and headers or
    environment variables whose names look secret are left out.
    """

    def __init__(self, path: str | Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, text TEXT NOT NULL, latency_ms REAL,"
            " tokens_in INTEGER, tokens_out INTEGER, created_at REAL NOT NULL)"
        )

    @staticmethod
    def key(fingerprint: dict[str, Any], messages: list[Message]) -> str:
        blob = json.dumps(
            {"v": KEY_VERSION, "provider": fingerprint, "messages": [[m.role, m.content] for m in messages]},
            sort_keys=True,
            ensure_ascii=False,
            default=str,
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

    def __enter__(self) -> Cache:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
