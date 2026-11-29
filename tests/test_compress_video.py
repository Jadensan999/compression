"""Compression vidéo avec perte : PSNR/SSIM, audio éventuel et restauration .bin."""

import tempfile
import unittest
from pathlib import Path

from app import codecs, ffmpeg_tools
from app.bin_container import read_header
from app.compress_video import compress_video, decompress_video
from app.metrics import VideoQualityResult

AVAILABLE = {method.id for method in codecs.available_methods("video")}


class VideoCompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "clip.mp4"
        ffmpeg_tools.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc=duration=0.4:size=96x96:rate=10",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(self.source),
            ]
        )

    def test_chaque_codec_mesure_qualite_et_restaure(self):
        for codec in ("hevc", "vp9", "vp8"):
            if codec not in AVAILABLE:
                continue
            with self.subTest(codec=codec):
                container = self.dir / f"{codec}.bin"
                result = compress_video(self.source, container, codec, crf=28)
                self.assertIsInstance(result.quality, VideoQualityResult)
                self.assertGreaterEqual(result.quality.psnr, 35.0)
                self.assertGreaterEqual(result.quality.ssim, 0.95)
                self.assertTrue(result.conform)
                self.assertIsNotNone(result.quality.audio)
                self.assertTrue(result.quality.audio.measured)

                header = read_header(container)
                self.assertEqual(header["media_type"], "video")
                self.assertEqual(header["codec"], codec)
                self.assertEqual(header["original_extension"], ".mp4")
                self.assertTrue(header["lossy"])
                self.assertEqual(header["params"], {"crf": 28})

                restored = decompress_video(container, self.dir / f"restaure_{codec}.mp4")
                streams = [s["codec_type"] for s in ffmpeg_tools.probe(restored)["streams"]]
                self.assertIn("video", streams)
                self.assertIn("audio", streams)

    @unittest.skipUnless("hevc" in AVAILABLE, "HEVC indisponible")
    def test_qualite_insuffisante_nest_pas_declaree_conforme(self):
        result = compress_video(self.source, self.dir / "mauvais.bin", "hevc", crf=51)
        self.assertFalse(result.conform)
        self.assertTrue(
            result.quality.psnr < 35.0 or result.quality.ssim < 0.95
        )


if __name__ == "__main__":
    unittest.main()
