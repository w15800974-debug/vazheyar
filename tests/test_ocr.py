"""Unit tests for OCR preprocessing and postprocessing."""

from __future__ import annotations

from unittest import TestCase, mock

from PIL import Image, ImageStat

from vazheyar.ocr import OcrError, clean_ocr_text, preprocess_for_ocr, run_ocr_on_image


class OcrTests(TestCase):
    def test_preprocess_inverts_dark_mode_and_upscales(self) -> None:
        dark_img = Image.new("RGB", (100, 40), (18, 22, 30))
        out = preprocess_for_ocr(dark_img)
        # Upscaled 3x + 24px border on each side -> (300 + 48, 120 + 48)
        self.assertEqual(out.size, (348, 168))
        # Dark background must become bright (> 200) for Tesseract
        self.assertGreater(ImageStat.Stat(out).mean[0], 200)

    def test_preprocess_preserves_light_mode_and_adds_padding(self) -> None:
        light_img = Image.new("RGBA", (300, 200), (245, 245, 245, 255))
        out = preprocess_for_ocr(light_img)
        self.assertEqual(out.size, (648, 448))  # 2x upscale + 48px border
        self.assertGreater(ImageStat.Stat(out).mean[0], 220)

    def test_clean_ocr_text_joins_soft_wraps_and_hyphens(self) -> None:
        raw = "This is a soft-\nwrapped sentence across\ntwo lines.\n\n- Bullet one\n- Bullet two"
        expected = "This is a softwrapped sentence across two lines.\n\n- Bullet one\n- Bullet two"
        self.assertEqual(clean_ocr_text(raw), expected)

    def test_run_ocr_missing_tesseract_raises_clean_error(self) -> None:
        img = Image.new("RGB", (120, 40), (255, 255, 255))
        with mock.patch("vazheyar.ocr.shutil.which", return_value=None):
            with self.assertRaises(OcrError):
                run_ocr_on_image(img)
