"""Unit tests for config, SQLite history, and system/manual proxy resolution."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from vazheyar.config import AppConfig, HistoryStore
from vazheyar.network import normalize_proxy_url, resolve_proxy_for_url


class NetworkAndConfigTests(TestCase):
    def test_config_roundtrip_and_corrupt_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "settings.json"
            cfg = AppConfig(engine="lingva", clipboard_watch=True, proxy_mode="manual", manual_proxy_url="127.0.0.1:10808")
            cfg.save(cfg_path)

            loaded = AppConfig.load(cfg_path)
            self.assertEqual(loaded.engine, "lingva")
            self.assertTrue(loaded.clipboard_watch)
            self.assertEqual(loaded.manual_proxy_url, "127.0.0.1:10808")

            cfg_path.write_text("{bad json", encoding="utf-8")
            recovered = AppConfig.load(cfg_path)
            self.assertEqual(recovered.engine, "auto")

    def test_history_store_dedup_search_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist = HistoryStore(db_path=Path(tmp) / "history.db", max_items=10)
            hist.add("hello", "سلام", "en", "fa", "گوگل", "selection")
            hist.add("hello", "سلام", "en", "fa", "گوگل", "selection")
            self.assertEqual(len(hist.list_recent()), 1)

            hist.add("ubuntu", "اوبونتو", "en", "fa", "گوگل", "ocr")
            self.assertEqual(len(hist.list_recent(query="اوبونتو")), 1)
            item_id = hist.list_recent()[0]["id"]
            hist.delete(item_id)
            self.assertEqual(len(hist.list_recent()), 1)
            hist.clear()
            self.assertEqual(len(hist.list_recent()), 0)

    def test_proxy_normalization_and_modes(self) -> None:
        self.assertEqual(normalize_proxy_url("socks://127.0.0.1:10808"), "socks5h://127.0.0.1:10808")
        self.assertEqual(normalize_proxy_url("socks5://127.0.0.1:10808"), "socks5h://127.0.0.1:10808")
        self.assertEqual(normalize_proxy_url("127.0.0.1:8080"), "http://127.0.0.1:8080")

        cfg_none = AppConfig(proxy_mode="none")
        self.assertEqual(resolve_proxy_for_url("https://example.com", cfg_none), (None, False))

        cfg_manual = AppConfig(proxy_mode="manual", manual_proxy_url="socks5://127.0.0.1:10808")
        self.assertEqual(
            resolve_proxy_for_url("https://example.com", cfg_manual),
            ("socks5h://127.0.0.1:10808", False),
        )

    def test_system_proxy_env_fallback(self) -> None:
        cfg_sys = AppConfig(proxy_mode="system")
        with mock.patch("vazheyar.network.Gio", None):
            with mock.patch.dict(os.environ, {"HTTPS_PROXY": "socks5://127.0.0.1:10808", "NO_PROXY": "localhost,127.0.0.1"}, clear=True):
                self.assertEqual(
                    resolve_proxy_for_url("https://translate.googleapis.com", cfg_sys),
                    ("socks5h://127.0.0.1:10808", False),
                )
                self.assertEqual(
                    resolve_proxy_for_url("https://localhost/api", cfg_sys),
                    (None, True),
                )
