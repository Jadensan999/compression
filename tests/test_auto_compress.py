"""Tests pour la compression automatique et la vérification des .bin."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from app.auto_compress import _pick_best, auto_compress, verify_bin
from app.compress_image import compress_image
from app.metrics import QualityResult
from app.results import CompressionResult
from app.bin_container import read_header


class AutoCompressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_document_est_sans_perte_et_verifie(self):
        source = self.dir / "notes.txt"
        source.write_text("bonjour\n" * 2000, encoding="utf-8")
        result = auto_compress(source, self.dir / "notes.bin", target_reduction_percent=70.0)
        self.assertTrue(result.conform)
        self.assertTrue(result.reduction_ok)
        self.assertGreaterEqual(result.reduction_percent, 70.0)
        header = read_header(result.container)
        self.assertEqual(header["media_type"], "document")
        self.assertFalse(header["lossy"])
        verification = verify_bin(result.container, source)
        self.assertTrue(verification["ok"])

    def test_image_utilise_mode_avec_perte(self):
        source = self.dir / "image.png"
        Image.new("RGB", (64, 64), (120, 20, 20)).save(source)
        result = auto_compress(source, self.dir / "image.bin", target_reduction_percent=10.0)
        header = read_header(result.container)
        self.assertEqual(header["media_type"], "image")
        self.assertTrue(header["lossy"])
        verification = verify_bin(result.container, source)
        self.assertTrue(verification["ok"])

    def test_tiff_est_compressible_en_jpegxl(self):
        source = self.dir / "image.tiff"
        y, x = np.mgrid[0:96, 0:96]
        pixels = np.dstack([(x * 2) % 256, (y * 2) % 256, (x + y) % 256]).astype(np.uint8)
        Image.fromarray(pixels).save(source)
        try:
            result = compress_image(source, self.dir / "tiff_jxl.bin", "jpegxl")
            self.assertTrue(result.quality.conform)
        except Exception as error:
            self.fail(f"JPEG-XL doit accepter un TIFF via conversion PNG : {error}")
        automatic = auto_compress(source, self.dir / "tiff_auto.bin", target_reduction_percent=70.0)
        self.assertTrue(automatic.reduction_ok)
        self.assertTrue(automatic.conform)
        self.assertTrue(verify_bin(automatic.container, source)["ok"])

    def test_pire_essai_non_conforme_nest_pas_choisi(self):
        def result(name: str, size: int, quality: QualityResult) -> CompressionResult:
            return CompressionResult(
                container=self.dir / name,
                codec=Path(name).stem,
                params={},
                original_size=1000,
                compressed_size=size,
                container_size=size,
                reduction_percent=(1 - size / 1000) * 100,
                elapsed_seconds=0.0,
                quality=quality,
                conform=quality.conform,
            )

        mauvais = result("mauvais.bin", 100, QualityResult(20.0, 0.5, False, False, False))
        bon = result("bon.bin", 400, QualityResult(40.0, 0.98, True, True, True))
        self.assertEqual(_pick_best([mauvais, bon], 70.0).codec, "bon")

    def test_verification_sans_original_detecte_decompression(self):
        source = self.dir / "data.json"
        source.write_text('{"a": 1}\n' * 500, encoding="utf-8")
        result = auto_compress(source, self.dir / "data.bin", target_reduction_percent=10.0)
        verification = verify_bin(result.container)
        self.assertTrue(verification["ok"])


if __name__ == "__main__":
    unittest.main()