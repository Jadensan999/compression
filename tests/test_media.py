"""Détection automatique du type et de l'extension d'origine."""

import tempfile
import unittest
import wave
from pathlib import Path

from app import ffmpeg_tools
from app.media import UnsupportedMediaError, detect_media


class MediaDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_formats_texte(self):
        samples = {
            "notes.txt": "Bonjour le monde\n",
            "page.html": "<html><body>test</body></html>",
            "data.json": '{"a": 1, "b": [2, 3]}',
            "table.csv": "a,b,c\n1,2,3\n",
            "reglage.yaml": "cle: valeur\n",
        }
        for name, content in samples.items():
            path = self.dir / name
            path.write_text(content, encoding="utf-8")
            info = detect_media(path)
            self.assertEqual(info.media_type, "document", name)
            self.assertEqual(info.extension, path.suffix, name)

    def test_image_et_extension_d_origine(self):
        from PIL import Image

        path = self.dir / "Image.PNG"
        Image.new("RGB", (16, 16), "red").save(path)
        info = detect_media(path)
        self.assertEqual(info.media_type, "image")
        self.assertEqual(info.extension, ".PNG")
        self.assertEqual(info.metadata["width"], 16)

    def test_audio(self):
        path = self.dir / "son.wav"
        with wave.open(str(path), "wb") as sound:
            sound.setnchannels(1)
            sound.setsampwidth(2)
            sound.setframerate(8000)
            sound.writeframes(b"\x00\x00" * 800)
        info = detect_media(path)
        self.assertEqual(info.media_type, "audio")
        self.assertEqual(info.extension, ".wav")

    def test_video(self):
        path = self.dir / "clip.mkv"
        ffmpeg_tools.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc=duration=0.2:size=64x64:rate=5",
                "-pix_fmt", "yuv420p", str(path),
            ]
        )
        info = detect_media(path)
        self.assertEqual(info.media_type, "video")
        self.assertEqual(info.extension, ".mkv")

    def test_extension_inconnue_detectee_par_le_contenu(self):
        path = self.dir / "sans_extension_ou_bizarre.xyz"
        path.write_text("du texte même avec une extension inhabituelle", encoding="utf-8")
        self.assertEqual(detect_media(path).media_type, "document")

    def test_fichier_binaire_inconnu_refuse(self):
        path = self.dir / "inconnu.xyz"
        path.write_bytes(bytes(range(256)) * 4)
        with self.assertRaises(UnsupportedMediaError):
            detect_media(path)


if __name__ == "__main__":
    unittest.main()
