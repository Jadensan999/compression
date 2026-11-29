"""Compression image réelle, qualité mesurée et restauration .bin."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from app import codecs
from app.bin_container import read_header
from app.compress_image import compress_image, decompress_image

AVAILABLE = {method.id for method in codecs.available_methods("image")}


def gradient() -> np.ndarray:
    y, x = np.mgrid[0:96, 0:96]
    return np.dstack([(x * 2) % 256, (y * 2) % 256, (x + y) % 256]).astype(np.uint8)


class ImageCompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "source.png"
        Image.fromarray(gradient()).save(self.source)

    @unittest.skipUnless("avif" in AVAILABLE, "AVIF indisponible")
    def test_avif_conforme_et_restaure(self):
        container = self.dir / "avif.bin"
        result = compress_image(self.source, container, "avif")
        self.assertTrue(result.conform)
        self.assertGreaterEqual(result.quality.psnr, 35.0)
        self.assertGreaterEqual(result.quality.ssim, 0.95)
        header = read_header(container)
        self.assertEqual(header["media_type"], "image")
        self.assertEqual(header["codec"], "avif")
        self.assertEqual(header["original_extension"], ".png")
        self.assertTrue(header["lossy"])
        self.assertEqual(header["params"], result.params)

        restored = decompress_image(container, self.dir / "restaure_avif.png")
        with Image.open(restored) as image:
            self.assertEqual(image.size, (96, 96))

    @unittest.skipUnless("jpegxl" in AVAILABLE, "JPEG-XL indisponible")
    def test_jpegxl_conforme_et_restaure(self):
        container = self.dir / "jxl.bin"
        result = compress_image(self.source, container, "jpegxl")
        self.assertTrue(result.conform)
        self.assertGreaterEqual(result.quality.ssim, 0.95)
        restored = decompress_image(container, self.dir / "restaure_jxl.png")
        with Image.open(restored) as image:
            self.assertEqual(image.size, (96, 96))

    @unittest.skipUnless("png8" in AVAILABLE, "PNG-8 indisponible")
    def test_png8_non_conforme_est_signale_comme_tel(self):
        result = compress_image(self.source, self.dir / "png8.bin", "png8")
        self.assertEqual(result.conform, result.quality.conform)
        if not result.conform:
            self.assertTrue(
                result.quality.psnr < 35.0 or result.quality.ssim < 0.95
            )

    @unittest.skipUnless("avif" in AVAILABLE, "AVIF indisponible")
    def test_extension_originale_conservee(self):
        jpeg = self.dir / "photo.JPG"
        Image.fromarray(gradient()).save(jpeg, format="JPEG", quality=95)
        container = self.dir / "photo.bin"
        compress_image(jpeg, container, "avif")
        header = read_header(container)
        self.assertEqual(header["original_extension"], ".JPG")
        restored = decompress_image(container, self.dir)
        self.assertEqual(restored.suffix, ".JPG")
        with Image.open(restored) as image:
            self.assertEqual(image.size, (96, 96))


if __name__ == "__main__":
    unittest.main()
