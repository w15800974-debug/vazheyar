"""Free, keyless English <-> Persian translation engine with automatic fallback & SQLite cache."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .config import AppConfig, TranslationCache
from .network import NetworkError, http_get_json

PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")
LATIN_CHAR_RE = re.compile(r"[A-Za-z]")

POS_PERSIAN_MAP = {
    "noun": "اسم",
    "verb": "فعل",
    "adjective": "صفت",
    "adverb": "قید",
    "pronoun": "ضمیر",
    "preposition": "حرف اضافه",
    "conjunction": "حرف ربط",
    "interjection": "صوت / حرف ندا",
    "abbreviation": "مخفف",
    "determiner": "تعیین‌کننده",
    "article": "حرف تعریف",
    "phrase": "عبارت",
    "exclamation": "تعجب",
}

ENGINE_LABELS = {
    "google_gtx": "گوگل ترنسلیت",
    "google_clients5": "گوگل (آینه)",
    "lingva": "لینگوا",
    "mymemory": "MyMemory",
    "cache": "حافظه نهان",
}

LANG_LABELS = {
    "auto": "خودکار",
    "en": "انگلیسی",
    "fa": "فارسی",
}


@dataclass
class DictionaryEntry:
    pos: str
    terms: list[str]


@dataclass
class TranslationResult:
    source_text: str
    translated_text: str
    detected_source: str
    target_lang: str
    engine_id: str
    engine_label: str
    phonetic: str = ""
    dictionary: list[DictionaryEntry] = field(default_factory=list)
    from_cache: bool = False

    def to_cache_payload(self) -> dict[str, Any]:
        return {
            "translated_text": self.translated_text,
            "detected_source": self.detected_source,
            "target_lang": self.target_lang,
            "engine_id": self.engine_id,
            "engine_label": self.engine_label,
            "phonetic": self.phonetic,
            "dictionary": [{"pos": d.pos, "terms": d.terms} for d in self.dictionary],
        }

    @classmethod
    def from_cache_payload(cls, source_text: str, payload: dict[str, Any]) -> TranslationResult:
        dict_items = [
            DictionaryEntry(pos=str(item.get("pos", "")), terms=[str(t) for t in item.get("terms", [])])
            for item in payload.get("dictionary", [])
            if item.get("terms")
        ]
        return cls(
            source_text=source_text,
            translated_text=str(payload.get("translated_text", "")),
            detected_source=str(payload.get("detected_source", "en")),
            target_lang=str(payload.get("target_lang", "fa")),
            engine_id=str(payload.get("engine_id", "cache")),
            engine_label=str(payload.get("engine_label", ENGINE_LABELS["cache"])),
            phonetic=str(payload.get("phonetic", "")),
            dictionary=dict_items,
            from_cache=True,
        )


def is_rtl_text(text: str) -> bool:
    """Detect whether text should be laid out RTL using Unicode bidirectional classes."""
    if not text:
        return True
    for ch in text:
        if ch.isspace() or ch.isdigit():
            continue
        bidi = unicodedata.bidirectional(ch)
        if bidi in ("R", "AL"):
            return True
        if bidi == "L":
            return False
    persian_n = len(PERSIAN_CHAR_RE.findall(text))
    latin_n = len(LATIN_CHAR_RE.findall(text))
    return persian_n >= latin_n


def detect_script_lang(text: str) -> str:
    """Heuristic detection between Persian ('fa') and English ('en')."""
    persian_n = len(PERSIAN_CHAR_RE.findall(text))
    latin_n = len(LATIN_CHAR_RE.findall(text))
    if persian_n == 0 and latin_n == 0:
        return "en"
    if persian_n > latin_n * 0.45:
        return "fa"
    return "en"


def resolve_lang_pair(text: str, source_pref: str, target_pref: str) -> tuple[str, str]:
    """Resolve effective `(source_lang, target_lang)` for EN <-> FA."""
    src = source_pref if source_pref in ("auto", "en", "fa") else "auto"
    tgt = target_pref if target_pref in ("auto", "en", "fa") else "auto"

    if tgt == "auto":
        if src == "fa":
            tgt = "en"
        elif src == "en":
            tgt = "fa"
        else:
            detected = detect_script_lang(text)
            tgt = "en" if detected == "fa" else "fa"

    if src == tgt:
        src = "en" if tgt == "fa" else "fa"
    return src, tgt


def split_text_chunks(text: str, max_chars: int = 3200) -> list[str]:
    """Split long text cleanly along paragraph/sentence boundaries."""
    stripped = text.strip()
    if len(stripped) <= max_chars:
        return [stripped]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for para in stripped.split("\n"):
        piece = para
        if len(piece) > max_chars:
            # Flush pending buffer before splitting an oversized paragraph.
            if current:
                chunks.append("\n".join(current))
                current, current_len = [], 0
            words = re.split(r"(?<=[.!?؟])\s+", piece)
            sub_buf: list[str] = []
            sub_len = 0
            for w in words:
                if len(w) > max_chars:
                    if sub_buf:
                        chunks.append(" ".join(sub_buf))
                        sub_buf, sub_len = [], 0
                    for i in range(0, len(w), max_chars):
                        chunks.append(w[i : i + max_chars])
                elif sub_len + len(w) + 1 > max_chars and sub_buf:
                    chunks.append(" ".join(sub_buf))
                    sub_buf = [w]
                    sub_len = len(w)
                else:
                    sub_buf.append(w)
                    sub_len += len(w) + 1
            if sub_buf:
                chunks.append(" ".join(sub_buf))
            continue

        added = len(piece) + (1 if current else 0)
        if current_len + added > max_chars and current:
            chunks.append("\n".join(current))
            current = [piece]
            current_len = len(piece)
        else:
            current.append(piece)
            current_len += added

    if current:
        chunks.append("\n".join(current))
    return [c for c in chunks if c.strip()]


def _translate_google_gtx(text: str, src: str, tgt: str, config: AppConfig) -> TranslationResult:
    chunks = split_text_chunks(text, max_chars=3000)
    translated_parts: list[str] = []
    detected_src = src if src != "auto" else detect_script_lang(text)
    phonetic = ""
    dict_entries: list[DictionaryEntry] = []

    for idx, chunk in enumerate(chunks):
        data = None
        last_err: Exception | None = None
        for client_id in ("dict-chrome-ex", "gtx"):
            try:
                data = http_get_json(
                    "https://translate.googleapis.com/translate_a/single",
                    config,
                    params={
                        "client": client_id,
                        "sl": src,
                        "tl": tgt,
                        "hl": "fa",
                        "dt": ["t", "bd", "rm"],
                        "dj": "1",
                        "q": chunk,
                    },
                )
                break
            except Exception as exc:
                last_err = exc
        if data is None:
            raise NetworkError(str(last_err or "Google Translate request failed"))

        if isinstance(data, dict):
            sentences = data.get("sentences") or []
            chunk_trans = "".join(s.get("trans", "") for s in sentences if isinstance(s, dict) and s.get("trans"))
            if not chunk_trans:
                raise NetworkError("Empty translation from Google GTX")
            translated_parts.append(chunk_trans)
            if idx == 0:
                detected_src = str(data.get("src") or detected_src)
                for s in sentences:
                    if isinstance(s, dict) and (s.get("src_translit") or s.get("translit")):
                        phonetic = str(s.get("src_translit") or s.get("translit"))
                        break
                for d in data.get("dict") or []:
                    if not isinstance(d, dict):
                        continue
                    raw_pos = str(d.get("pos") or "").lower()
                    pos_label = POS_PERSIAN_MAP.get(raw_pos, str(d.get("pos") or ""))
                    terms = [str(t) for t in (d.get("terms") or [])[:6] if str(t).strip()]
                    if terms:
                        dict_entries.append(DictionaryEntry(pos=pos_label, terms=terms))
        elif isinstance(data, list) and data and isinstance(data[0], list):
            chunk_trans = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0])
            if not chunk_trans:
                raise NetworkError("Empty array translation from Google GTX")
            translated_parts.append(chunk_trans)
            if idx == 0 and len(data) > 2 and isinstance(data[2], str):
                detected_src = data[2]
        else:
            raise NetworkError("Unexpected response format from Google GTX")

    return TranslationResult(
        source_text=text,
        translated_text="\n".join(translated_parts).strip(),
        detected_source=detected_src,
        target_lang=tgt,
        engine_id="google_gtx",
        engine_label=ENGINE_LABELS["google_gtx"],
        phonetic=phonetic,
        dictionary=dict_entries,
    )


def _translate_google_clients5(text: str, src: str, tgt: str, config: AppConfig) -> TranslationResult:
    chunks = split_text_chunks(text, max_chars=2600)
    translated_parts: list[str] = []
    detected_src = src if src != "auto" else detect_script_lang(text)

    for chunk in chunks:
        data = http_get_json(
            "https://clients5.google.com/translate_a/t",
            config,
            params={
                "client": "dict-chrome-ex",
                "sl": src,
                "tl": tgt,
                "q": chunk,
            },
        )
        if isinstance(data, dict) and isinstance(data.get("sentences"), list):
            part = "".join(s.get("trans", "") for s in data["sentences"] if isinstance(s, dict))
            detected_src = str(data.get("src") or detected_src)
        elif isinstance(data, list):
            parts: list[str] = []
            for item in data:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, list) and item:
                    parts.append(str(item[0]))
                    if len(item) > 1 and isinstance(item[1], str) and src == "auto":
                        detected_src = item[1]
            part = "".join(parts)
        else:
            raise NetworkError("Unexpected format from Google Clients5")
        if not part.strip():
            raise NetworkError("Empty translation from Google Clients5")
        translated_parts.append(part)

    return TranslationResult(
        source_text=text,
        translated_text="\n".join(translated_parts).strip(),
        detected_source=detected_src,
        target_lang=tgt,
        engine_id="google_clients5",
        engine_label=ENGINE_LABELS["google_clients5"],
    )


def _translate_lingva(text: str, src: str, tgt: str, config: AppConfig) -> TranslationResult:
    base_urls = [config.lingva_url.rstrip("/")]
    for mirror in ("https://lingva.ml", "https://lingva.garudalinux.org", "https://translate.plausibility.cloud"):
        if mirror not in base_urls:
            base_urls.append(mirror)

    chunks = split_text_chunks(text, max_chars=1800)
    last_err: Exception | None = None

    for base in base_urls:
        try:
            translated_parts: list[str] = []
            detected_src = src if src != "auto" else detect_script_lang(text)
            for chunk in chunks:
                encoded = quote(chunk, safe="")
                data = http_get_json(f"{base}/api/v1/{src}/{tgt}/{encoded}", config)
                if not isinstance(data, dict) or not str(data.get("translation", "")).strip():
                    raise NetworkError(f"Empty translation from Lingva ({base})")
                translated_parts.append(str(data["translation"]))
                info = data.get("info")
                if isinstance(info, dict) and info.get("detectedSource"):
                    detected_src = str(info["detectedSource"])
            return TranslationResult(
                source_text=text,
                translated_text="\n".join(translated_parts).strip(),
                detected_source=detected_src,
                target_lang=tgt,
                engine_id="lingva",
                engine_label=ENGINE_LABELS["lingva"],
            )
        except Exception as exc:
            last_err = exc
    raise NetworkError(f"Lingva failed: {last_err}")


def _translate_mymemory(text: str, src: str, tgt: str, config: AppConfig) -> TranslationResult:
    explicit_src = detect_script_lang(text) if src == "auto" else src
    if explicit_src == tgt:
        explicit_src = "en" if tgt == "fa" else "fa"

    chunks = split_text_chunks(text, max_chars=450)
    translated_parts: list[str] = []
    for chunk in chunks:
        data = http_get_json(
            "https://api.mymemory.translated.net/get",
            config,
            params={"q": chunk, "langpair": f"{explicit_src}|{tgt}"},
        )
        if not isinstance(data, dict):
            raise NetworkError("Invalid MyMemory response")
        resp_data = data.get("responseData") or {}
        trans = str(resp_data.get("translatedText") or "").strip()
        if not trans or int(data.get("responseStatus", 200)) >= 400:
            raise NetworkError(str(data.get("responseDetails") or "MyMemory error"))
        translated_parts.append(trans)

    return TranslationResult(
        source_text=text,
        translated_text="\n".join(translated_parts).strip(),
        detected_source=explicit_src,
        target_lang=tgt,
        engine_id="mymemory",
        engine_label=ENGINE_LABELS["mymemory"],
    )


BACKEND_DISPATCH = {
    "google_gtx": _translate_google_gtx,
    "google_clients5": _translate_google_clients5,
    "lingva": _translate_lingva,
    "mymemory": _translate_mymemory,
}


class TranslatorService:
    """High-level translation orchestrator with cache + multi-engine failover."""

    def __init__(self, cache: TranslationCache | None = None) -> None:
        self.cache = cache

    def translate(
        self,
        text: str,
        config: AppConfig,
        source_lang: str | None = None,
        target_lang: str | None = None,
        bypass_cache: bool = False,
    ) -> TranslationResult:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("متنی برای ترجمه وارد نشده است.")

        src, tgt = resolve_lang_pair(
            cleaned,
            source_lang or config.source_lang,
            target_lang or config.target_lang,
        )
        pref_engine = (config.engine or "auto").strip()
        cache_scope = f"{pref_engine}:{src}:{tgt}"

        if self.cache is not None and not bypass_cache:
            cached = self.cache.get(cache_scope, src, tgt, cleaned)
            if cached:
                return TranslationResult.from_cache_payload(cleaned, cached)

        order = ["google_gtx", "google_clients5", "lingva", "mymemory"]
        if pref_engine in BACKEND_DISPATCH:
            order = [pref_engine] + [e for e in order if e != pref_engine]

        errors: list[str] = []
        for engine_id in order:
            fn = BACKEND_DISPATCH[engine_id]
            try:
                res = fn(cleaned, src, tgt, config)
                if self.cache is not None:
                    self.cache.put(cache_scope, src, tgt, cleaned, res.to_cache_payload())
                return res
            except Exception as exc:
                errors.append(f"{engine_id}: {exc}")

        raise NetworkError(
            "اتصال به سرویس‌های ترجمه برقرار نشد. تنظیمات اینترنت یا پروکسی را بررسی کنید.\n"
            + "\n".join(errors[:2])
        )
