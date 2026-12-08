"""On-disk layout.

    <root>/state.sqlite3              latest response per source + fetch log
    <root>/raw/YYYY-MM-DD/            responses first seen that day (UTC)
        manifest.jsonl                one line per saved response
        <key>/HHMMSSZ-<sha8>.json     the body, byte for byte as served
    <root>/archive/YYYY/YYYY-MM-DD.tar.zst   packed days

A body is saved only when its SHA-256 differs from the last one saved for
the same source, so the archive holds every distinct version and nothing
else. The raw files are the source of truth; anything derived (tables,
Parquet) can be rebuilt from them.
"""

import fcntl
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS latest (
    key           TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    sha256        TEXT NOT NULL,  -- of the body as served
    fingerprint   TEXT NOT NULL,  -- what decides whether a body is new
    path          TEXT NOT NULL,
    etag          TEXT,
    last_modified TEXT,
    issued        TEXT,           -- issue or data time the body carries
    saved_at      TEXT NOT NULL,
    checked_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fetches (
    id         INTEGER PRIMARY KEY,
    run_at     TEXT NOT NULL,
    key        TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    status     INTEGER,
    outcome    TEXT NOT NULL,  -- saved | unchanged | not-modified | error
    sha256     TEXT,
    error      TEXT,
    elapsed_ms INTEGER
);
CREATE INDEX IF NOT EXISTS fetches_run ON fetches (run_at);
"""


@dataclass
class Latest:
    key: str
    url: str
    sha256: str
    fingerprint: str
    path: str
    etag: str | None
    last_modified: str | None
    issued: str | None
    saved_at: str
    checked_at: str


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.raw = root / "raw"
        self.archive = root / "archive"
        root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "state.sqlite3", timeout=60)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def latest(self, key: str) -> Latest | None:
        row = self.db.execute(
            "SELECT key, url, sha256, fingerprint, path, etag, last_modified, issued,"
            " saved_at, checked_at FROM latest WHERE key = ?",
            (key,),
        ).fetchone()
        return Latest(*row) if row else None

    def all_latest(self, prefix: str = "") -> list[Latest]:
        rows = self.db.execute(
            "SELECT key, url, sha256, fingerprint, path, etag, last_modified, issued,"
            " saved_at, checked_at FROM latest WHERE key LIKE ? ORDER BY key",
            (prefix + "%",),
        ).fetchall()
        return [Latest(*r) for r in rows]

    def save(
        self,
        key: str,
        url: str,
        body: bytes,
        sha256: str,
        fingerprint: str,
        headers: dict[str, str],
        status: int,
        fetched_at: datetime,
        issued: str | None,
    ) -> Path:
        """Write a new version of a source and record it as the latest."""
        day = self.raw / fetched_at.strftime("%Y-%m-%d")
        rel = Path(key) / f"{fetched_at.strftime('%H%M%S')}Z-{sha256[:8]}.json"
        path = day / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(body)
        os.replace(tmp, path)

        entry = {
            "key": key,
            "url": url,
            "path": str(rel),
            "fetched_at": iso(fetched_at),
            "status": status,
            "sha256": sha256,
            "size": len(body),
            "fingerprint": fingerprint,
            "issued": issued,
            "headers": headers,
        }
        # Several groups may run at once: lock while appending.
        with open(day / "manifest.jsonl", "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")

        self.db.execute(
            "INSERT INTO latest (key, url, sha256, fingerprint, path, etag,"
            " last_modified, issued, saved_at, checked_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET url = excluded.url,"
            " sha256 = excluded.sha256, fingerprint = excluded.fingerprint,"
            " path = excluded.path,"
            " etag = excluded.etag, last_modified = excluded.last_modified,"
            " issued = excluded.issued, saved_at = excluded.saved_at,"
            " checked_at = excluded.checked_at",
            (
                key,
                url,
                sha256,
                fingerprint,
                str(path.relative_to(self.root)),
                headers.get("ETag"),
                headers.get("Last-Modified"),
                issued,
                iso(fetched_at),
                iso(fetched_at),
            ),
        )
        self.db.commit()
        return path

    def touch(
        self, key: str, fetched_at: datetime, headers: dict[str, str] | None = None
    ) -> None:
        """Record that a source was checked and had not changed."""
        if headers is not None:
            self.db.execute(
                "UPDATE latest SET checked_at = ?, etag = ?, last_modified = ?"
                " WHERE key = ?",
                (
                    iso(fetched_at),
                    headers.get("ETag"),
                    headers.get("Last-Modified"),
                    key,
                ),
            )
        else:
            self.db.execute(
                "UPDATE latest SET checked_at = ? WHERE key = ?",
                (iso(fetched_at), key),
            )
        self.db.commit()

    def log(
        self,
        run_at: datetime,
        key: str,
        fetched_at: datetime,
        outcome: str,
        status: int | None = None,
        sha256: str | None = None,
        error: str | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO fetches (run_at, key, fetched_at, status, outcome,"
            " sha256, error, elapsed_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                iso(run_at),
                key,
                iso(fetched_at),
                status,
                outcome,
                sha256,
                error,
                elapsed_ms,
            ),
        )
        self.db.commit()
