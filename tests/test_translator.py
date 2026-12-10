"""Unit tests for translation engine, language detection, chunking, fallback, and cache."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest import TestCase, mock

from vazheyar.config import AppConfig, TranslationCache
from vazheyar.network import NetworkError
from vazheyar.translator import (
    TranslatorService,
    detect_script_lang,
    is_rtl_text,
    resolve_lang_pair,
    split_text_chunks,
)


class TranslatorTests(TestCase):
    def test_script_and_bidi_detection(self) -> None:
        self.assertEqual(detect_script_lang("Hello world from Ubuntu"), "en")
        self.assertEqual(detect_script_lang("سلام دنیا از اوبونتو"), "fa")
        self.assertFalse(is_rtl_text("Hello world! (test)"))
        self.assertTrue(is_rtl_text("سلام! این یک متن فارسی است."))
        self.assertTrue(is_rtl_text("پایتون (Python) زبان خوبی است"))
        self.assertFalse(is_rtl_text("Python is great"))

    def test_resolve_lang_pair(self) -> None:
        self.assertEqual(resolve_lang_pair("Hello there", "auto", "auto"), ("auto", "fa"))
        self.assertEqual(resolve_lang_pair("سلام خوبی", "auto", "auto"), ("auto", "en"))
        self.assertEqual(resolve_lang_pair("Hello", "en", "auto"), ("en", "fa"))
        self.assertEqual(resolve_lang_pair("Hello", "fa", "fa"), ("en", "fa"))

    def test_split_text_chunks(self) -> None:
        short = "Hello world."
        self.assertEqual(split_text_chunks(short, max_chars=100), ["Hello world."])

        long_para = " ".join(["sentence." for _ in range(40)])
        chunks = split_text_chunks(long_para, max_chars=80)
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertLessEqual(len(ch), 80)

    def test_google_gtx_dict_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = TranslationCache(db_path=Path(tmp) / "cache.db")
            service = TranslatorService(cache=cache)
            cfg = AppConfig()

            sample_resp = {
                "sentences": [
                    {"trans": "تاب‌آور", "orig": "resilient"},
                    {"src_translit": "riˈzilyənt"},
                ],
                "src": "en",
                "dict": [
                    {"pos": "adjective", "terms": ["تاب‌آور", "انعطاف‌پذیر"]},
                ],
            }

            with mock.patch("vazheyar.translator.http_get_json", return_value=sample_resp) as mocked:
                res1 = service.translate("resilient", cfg)
                self.assertEqual(res1.translated_text, "تاب‌آور")
                self.assertEqual(res1.detected_source, "en")
                self.assertEqual(res1.target_lang, "fa")
                self.assertEqual(res1.phonetic, "riˈzilyənt")
                self.assertEqual(res1.dictionary[0].pos, "صفت")
                self.assertFalse(res1.from_cache)
                self.assertEqual(mocked.call_count, 1)

                # Second call hits SQLite cache without HTTP call
                res2 = service.translate("resilient", cfg)
                self.assertTrue(res2.from_cache)
                self.assertEqual(res2.translated_text, "تاب‌آور")
                self.assertEqual(mocked.call_count, 1)

    def test_automatic_fallback_chain(self) -> None:
        service = TranslatorService(cache=None)
        cfg = AppConfig(engine="auto")

        def fake_get(url: str, _cfg: AppConfig, params=None, timeout=None):
            if "translate.googleapis.com" in url:
                raise NetworkError("GTX blocked")
            if "clients5.google.com" in url:
                raise NetworkError("Clients5 blocked")
            if "lingva" in url:
                return {"translation": "سلام دنیا", "info": {"detectedSource": "en"}}
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("vazheyar.translator.http_get_json", side_effect=fake_get):
            res = service.translate("Hello world", cfg)
            self.assertEqual(res.translated_text, "سلام دنیا")
            self.assertEqual(res.engine_id, "lingva")

    def test_mymemory_fallback(self) -> None:
        service = TranslatorService(cache=None)
        cfg = AppConfig(engine="mymemory")

        resp = {"responseStatus": 200, "responseData": {"translatedText": "آزمایش موفق"}}
        with mock.patch("vazheyar.translator.http_get_json", return_value=resp):
            res = service.translate("Successful test", cfg)
            self.assertEqual(res.translated_text, "آزمایش موفق")
            self.assertEqual(res.engine_id, "mymemory")
