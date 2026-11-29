"""Compression sans perte des documents texte et vérification bit à bit."""

import tempfile
import unittest
from pathlib import Path

from app.bin_container import read_header
from app.lossless import compress_lossless, decompress_lossless

CODECS = ("7z", "xz", "bzip2", "brotli", "lz4")


class LosslessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.sources = {
            ".txt": "Un texte simple.\nAvec plusieurs lignes.\n" * 50,
            ".html": "<html><body><h1>Bonjour</h1></body></html>\n" * 40,
            ".json": '{"cle": "valeur", "liste": [1, 2, 3, 4, 5]}\n' * 40,
        }

    def test_chaque_algorithme_restaure_les_octets_exacts(self):
        for codec in CODECS:
            for extension, text in self.sources.items():
                with self.subTest(codec=codec, extension=extension):
                    source = self.dir / f"document{extension}"
                    source.write_text(text, encoding="utf-8")
                    container = self.dir / f"{codec}{extension}.bin"
                    result = compress_lossless(source, container, codec)
                    self.assertTrue(result.conform)
                    self.assertIsNone(result.quality)
                    header = read_header(container)
                    self.assertEqual(header["media_type"], "document")
                    self.assertEqual(header["original_extension"], extension)
                    self.assertFalse(header["lossy"])
                    restored = decompress_lossless(container, self.dir / f"restaure_{codec}{extension}")
                    self.assertEqual(restored.read_bytes(), source.read_bytes())


if __name__ == "__main__":
    unittest.main()
