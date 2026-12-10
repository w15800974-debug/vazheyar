"""Free offline OCR pipeline optimized for screen text using Pillow + Tesseract."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps, ImageStat


class OcrError(RuntimeError):
    """Raised when OCR engine is unavailable or fails."""


@dataclass
class OcrResult:
    text: str
    raw_text: str
    lang: str


def is_tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def preprocess_for_ocr(image: Image.Image) -> Image.Image:
    """Normalize screen crops (upscale, dark-mode inversion, contrast, white margin) for Tesseract."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        # Composite alpha onto neutral background preserving contrast
        bg_sample = ImageStat.Stat(rgba.convert("L")).mean[0]
        bg_color = (20, 20, 20, 255) if bg_sample < 128 else (255, 255, 255, 255)
        canvas = Image.new("RGBA", rgba.size, bg_color)
        canvas.alpha_composite(rgba)
        gray = canvas.convert("L")
    else:
        gray = image.convert("L")

    # Detect dark-mode screenshots (white/light text on dark background) and invert
    stat = ImageStat.Stat(gray)
    if stat.mean[0] < 128:
        gray = ImageOps.invert(gray)

    # Upscale UI/video/PDF crops so 10-14px screen fonts reach Tesseract's ~30px sweet spot
    w, h = gray.size
    if min(w, h) < 120:
        scale = 3
    elif w < 1400 or h < 900:
        scale = 2
    else:
        scale = 1

    if scale > 1:
        gray = gray.resize((w * scale, h * scale), Image.Resampling.LANCZOS)

    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = gray.filter(ImageFilter.UnsharpMask(radius=1.2, percent=135, threshold=3))
    gray = ImageOps.expand(gray, border=24, fill=255)
    return gray


def clean_ocr_text(raw: str) -> str:
    """Merge soft line-wraps within paragraphs while preserving real paragraph breaks and bullets."""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return ""

    blocks = re.split(r"\n\s*\n", normalized)
    cleaned_blocks: list[str] = []
    bullet_re = re.compile(r"^\s*(?:[-*•▪◦]|\d+[.)])\s+")

    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        merged: list[str] = [lines[0]]
        for ln in lines[1:]:
            prev = merged[-1]
            if bullet_re.match(ln):
                merged.append(ln)
                continue
            if prev.endswith("-") and len(prev) >= 2 and prev[-2].isalpha() and ln[0].islower():
                merged[-1] = prev[:-1] + ln
            else:
                merged[-1] = f"{prev} {ln}"
        cleaned_blocks.append("\n".join(merged))

    return "\n\n".join(cleaned_blocks).strip()


def run_ocr_on_image(
    image: Image.Image,
    lang: str = "eng",
    clean_lines: bool = True,
) -> OcrResult:
    """Run Tesseract OCR on an in-memory PIL Image."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        raise OcrError("موتور Tesseract OCR نصب نیست (tesseract-ocr).")

    processed = preprocess_for_ocr(image)
    fd, tmp_name = tempfile.mkstemp(prefix="vazheyar-ocr-", suffix=".png")
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        processed.save(tmp_path, format="PNG")
        raw_text = ""
        for psm in ("6", "3", "11"):
            proc = subprocess.run(
                [tesseract_bin, str(tmp_path), "stdout", "-l", lang, "--oem", "1", "--psm", psm],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0:
                err = proc.stderr.strip()
                raise OcrError(f"خطای Tesseract: {err or proc.returncode}")
            candidate = proc.stdout.strip()
            if candidate:
                raw_text = candidate
                break

        final_text = clean_ocr_text(raw_text) if clean_lines else raw_text
        return OcrResult(text=final_text, raw_text=raw_text, lang=lang)
    except subprocess.TimeoutExpired as exc:
        raise OcrError("زمان پردازش OCR به پایان رسید.") from exc
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
