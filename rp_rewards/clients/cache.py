"""On-disk cache for node responses.

The §5.2.3 beacon scan walks ~6,300 epochs / ~200k slots per mainnet interval;
every committee set and block-attestation list is fetched once and cached so
repeated development runs are fast. Backed by a single SQLite file with
zstd-compressed JSON values, keyed by an opaque string.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import zstandard as zstd


class Cache:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._local = threading.local()
        self._cctx = zstd.ZstdCompressor(level=10)
        self._dctx = zstd.ZstdDecompressor()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, timeout=60)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
        return conn

    def _init_db(self) -> None:
        conn = self._conn()
        conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v BLOB NOT NULL)")
        conn.commit()

    def get(self, key: str) -> Any | None:
        row = self._conn().execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        if row is None:
            return None
        return json.loads(self._dctx.decompress(row[0]))

    def set(self, key: str, value: Any) -> None:
        blob = self._cctx.compress(json.dumps(value, separators=(",", ":")).encode())
        conn = self._conn()
        conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (key, blob))
        conn.commit()

    def get_or_compute(self, key: str, producer) -> Any:
        cached = self.get(key)
        if cached is not None:
            return cached
        value = producer()
        self.set(key, value)
        return value
