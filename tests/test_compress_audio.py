"""Compression audio avec perte : codecs, métriques APSNR/ASDR et restauration."""

import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from app import codecs, ffmpeg_tools
from app.bin_container import read_header
from app.compress_audio import compress_audio, decompress_audio
from app.metrics import AudioQualityResult

AVAILABLE = {method.id for method in codecs.available_methods("audio")}
BITRATES = {"opus": 96, "wma": 96, "ac3": 128, "dts": 384}


def make_tone(path: Path, frequency: int = 440, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        samples = (
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * frequency * t / rate)))
            for t in range(rate)
        )
        sound.writeframes(b"".join(samples))


class AudioCompressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "son.wav"
        make_tone(self.source)

    def test_chaque_codec_disponible_est_mesure_et_restaure(self):
        for codec in ("opus", "wma", "ac3", "dts"):
            if codec not in AVAILABLE:
                continue
            with self.subTest(codec=codec):
                container = self.dir / f"{codec}.bin"
                result = compress_audio(
                    self.source, container, codec, bitrate=BITRATES[codec]
                )
                self.assertTrue(result.conform)
                self.assertIsInstance(result.quality, AudioQualityResult)
                self.assertIsNotNone(result.quality.apsnr_db)
                self.assertIsNotNone(result.quality.asdr_db)
                header = read_header(container)
                self.assertEqual(header["media_type"], "audio")
                self.assertEqual(header["codec"], codec)
                self.assertEqual(header["original_extension"], ".wav")
                self.assertTrue(header["lossy"])
                self.assertIn("bitrate_kbps", header["params"])

                restored = decompress_audio(container, self.dir / f"restaure_{codec}.wav")
                with wave.open(str(restored), "rb") as sound:
                    self.assertEqual(sound.getnchannels(), 1)
                    self.assertEqual(sound.getframerate(), 8000)
                    self.assertGreater(sound.getnframes(), 0)

    @unittest.skipUnless("opus" in AVAILABLE, "Opus indisponible")
    def test_extension_originale_conservee_mp3(self):
        mp3 = self.dir / "son.mp3"
        ffmpeg_tools.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(self.source), "-c:a", "libmp3lame", str(mp3)]
        )
        container = self.dir / "son.bin"
        compress_audio(mp3, container, "opus", bitrate=96)
        self.assertEqual(read_header(container)["original_extension"], ".mp3")
        restored = decompress_audio(container, self.dir)
        self.assertEqual(restored.suffix, ".mp3")
        data = ffmpeg_tools.probe(restored)
        self.assertTrue(any(s["codec_type"] == "audio" for s in data["streams"]))

    @unittest.skipUnless("opus" in AVAILABLE, "Opus indisponible")
    def test_seuil_non_atteint_nest_pas_declare_conforme(self):
        result = compress_audio(
            self.source,
            self.dir / "seuil.bin",
            "opus",
            max_attempts=2,
            min_asdr_db=1000.0,
        )
        self.assertFalse(result.conform)
        self.assertTrue(result.quality.measured)


if __name__ == "__main__":
    unittest.main()
