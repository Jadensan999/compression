"""Mesures réelles de PSNR/SSIM après décodage."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from app import ffmpeg_tools
from app.metrics import PSNR_MIN, SSIM_MIN, compare_images, compare_video


def make_image(path: Path, array: np.ndarray) -> None:
    Image.fromarray(array).save(path)


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        rng = np.random.default_rng(7)
        self.original = rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)
        self.source = self.dir / "original.png"
        make_image(self.source, self.original)

    def test_image_identique_est_conforme(self):
        copy = self.dir / "copie.png"
        make_image(copy, self.original.copy())
        result = compare_images(self.source, copy)
        self.assertGreaterEqual(result.psnr, PSNR_MIN)
        self.assertGreaterEqual(result.ssim, SSIM_MIN)
        self.assertTrue(result.conform)

    def test_forte_degradation_est_non_conforme(self):
        degraded = self.dir / "degrade.png"
        broken = np.clip(self.original.astype(np.int16) + 90, 0, 255).astype(np.uint8)
        make_image(degraded, broken)
        result = compare_images(self.source, degraded)
        self.assertLess(result.psnr, PSNR_MIN)
        self.assertFalse(result.conform)

    def test_dimensions_differentes_ne_sont_pas_declarees_conformes(self):
        other = self.dir / "autre.png"
        make_image(other, np.zeros((32, 32, 3), dtype=np.uint8))
        result = compare_images(self.source, other)
        self.assertIsNone(result.psnr)
        self.assertFalse(result.conform)

    def test_video_cadence_fractionnaire_reste_conforme(self):
        source = self.dir / "video.mp4"
        encoded = self.dir / "video.mkv"
        ffmpeg_tools.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", "testsrc=duration=1:size=64x64:rate=30000/1001",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)]
        )
        ffmpeg_tools.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(source),
             "-c:v", "libx265", "-crf", "18", "-preset", "veryfast",
             "-pix_fmt", "yuv420p", str(encoded)]
        )
        result = compare_video(source, encoded)
        self.assertIsNotNone(result.psnr)
        self.assertIsNotNone(result.ssim)
        self.assertGreaterEqual(result.psnr, PSNR_MIN)
        self.assertGreaterEqual(result.ssim, SSIM_MIN)
        self.assertTrue(result.conform)


if __name__ == "__main__":
    unittest.main()
