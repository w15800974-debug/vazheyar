"""Application configuration, SQLite translation cache, and history storage."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


def get_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = base / "vazheyar"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    path = base / "vazheyar"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_cache_dir() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    path = base / "vazheyar"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class AppConfig:
    """User preferences persisted in settings.json."""

    source_lang: str = "auto"  # auto | en | fa
    target_lang: str = "auto"  # auto | fa | en
    engine: str = "auto"  # auto | google_gtx | google_clients5 | lingva | mymemory
    ocr_lang: str = "eng"  # eng | eng+fas
    ocr_capture_mode: str = "direct"  # direct | gnome
    clipboard_watch: bool = False
    auto_close_unpinned: bool = True
    autostart: bool = True
    proxy_mode: str = "system"  # system | none | manual
    manual_proxy_url: str = ""
    lingva_url: str = "https://lingva.ml"
    shortcut_translate: str = "<Super><Shift>t"
    shortcut_ocr: str = "<Super><Shift>o"
    shortcuts_initialized: bool = False
    popup_width: int = 480
    popup_height: int = 390

    @classmethod
    def load(cls, path: Path | None = None) -> AppConfig:
        cfg_path = path or (get_config_dir() / "settings.json")
        if not cfg_path.exists():
            return cls()
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        defaults = cls()
        kwargs: dict[str, Any] = {}
        for field_name, default_val in asdict(defaults).items():
            val = raw.get(field_name, default_val)
            if isinstance(default_val, bool):
                kwargs[field_name] = bool(val)
            elif isinstance(default_val, int):
                try:
                    kwargs[field_name] = int(val)
                except (TypeError, ValueError):
                    kwargs[field_name] = default_val
            else:
                kwargs[field_name] = str(val) if val is not None else default_val
        return cls(**kwargs)

    def save(self, path: Path | None = None) -> None:
        cfg_path = path or (get_config_dir() / "settings.json")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cfg_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(cfg_path)


class TranslationCache:
    """Persistent SQLite cache for fast repeated translations."""

    def __init__(self, db_path: Path | None = None, ttl_seconds: int = 30 * 86400, max_rows: int = 5000) -> None:
        self.db_path = db_path or (get_cache_dir() / "cache.db")
        self.ttl_seconds = ttl_seconds
        self.max_rows = max_rows
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_updated_at ON translations(updated_at)")

    @staticmethod
    def make_key(engine: str, src_lang: str, tgt_lang: str, text: str) -> str:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return f"{engine}:{src_lang}:{tgt_lang}:{digest}"

    def get(self, engine: str, src_lang: str, tgt_lang: str, text: str) -> dict[str, Any] | None:
        key = self.make_key(engine, src_lang, tgt_lang, text)
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload, updated_at FROM translations WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            payload_raw, updated_at = row
            if now - updated_at > self.ttl_seconds:
                conn.execute("DELETE FROM translations WHERE cache_key = ?", (key,))
                return None
            try:
                return json.loads(payload_raw)
            except json.JSONDecodeError:
                return None

    def put(self, engine: str, src_lang: str, tgt_lang: str, text: str, payload: dict[str, Any]) -> None:
        key = self.make_key(engine, src_lang, tgt_lang, text)
        now = time.time()
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO translations (cache_key, payload, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at
                """,
                (key, serialized, now),
            )
            count = conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0]
            if count > self.max_rows:
                trim_n = count - self.max_rows
                conn.execute(
                    """
                    DELETE FROM translations WHERE cache_key IN (
                        SELECT cache_key FROM translations ORDER BY updated_at ASC LIMIT ?
                    )
                    """,
                    (trim_n,),
                )


class HistoryStore:
    """SQLite storage for recent user translations."""

    def __init__(self, db_path: Path | None = None, max_items: int = 500) -> None:
        self.db_path = db_path or (get_data_dir() / "history.db")
        self.max_items = max_items
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    source_text TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    src_lang TEXT NOT NULL,
                    tgt_lang TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    mode TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_hist_created ON history(created_at DESC)")

    def add(
        self,
        source_text: str,
        translated_text: str,
        src_lang: str,
        tgt_lang: str,
        engine: str,
        mode: str = "manual",
    ) -> None:
        source_clean = source_text.strip()
        trans_clean = translated_text.strip()
        if not source_clean or not trans_clean:
            return
        now = time.time()
        with self._lock, self._connect() as conn:
            latest = conn.execute(
                "SELECT id, source_text, translated_text FROM history ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if latest and latest["source_text"] == source_clean and latest["translated_text"] == trans_clean:
                conn.execute("UPDATE history SET created_at = ? WHERE id = ?", (now, latest["id"]))
            else:
                conn.execute(
                    """
                    INSERT INTO history (created_at, source_text, translated_text, src_lang, tgt_lang, engine, mode)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (now, source_clean, trans_clean, src_lang, tgt_lang, engine, mode),
                )
                conn.execute(
                    """
                    DELETE FROM history WHERE id NOT IN (
                        SELECT id FROM history ORDER BY created_at DESC LIMIT ?
                    )
                    """,
                    (self.max_items,),
                )

    def list_recent(self, limit: int = 80, query: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    """
                    SELECT * FROM history
                    WHERE source_text LIKE ? OR translated_text LIKE ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM history ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def delete(self, item_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM history WHERE id = ?", (item_id,))

    def clear(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM history")
