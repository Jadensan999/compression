"""Tests du conteneur .bin (écriture, lecture, intégrité, indépendance de session)."""

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.bin_container import (
    BinContainerError,
    extract_container,
    read_header,
    write_container,
)

ROOT = Path(__file__).resolve().parents[1]
PREFIX = struct.Struct("<6sBI")


def make_header(**overrides):
    header = {
        "media_type": "image",
        "original_extension": ".png",
        "codec": "avif",
        "lossy": True,
        "params": {"quality": 60},
        "metadata": {"width": 8, "height": 8},
        "original_size": 1234,
        "payload_size": 0,
    }
    header.update(overrides)
    return header


class BinContainerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.container = self.dir / "sortie.bin"
        self.output = self.dir / "restaure.png"

    def write_sample(self, payload=b" donnees compressees "):
        header = make_header(payload_size=len(payload))
        fields = {k: v for k, v in header.items() if k != "payload_size"}
        write_container(self.container, **fields, payload=payload)
        return header

    def test_aller_retour_avec_octets(self):
        payload = b"donnees compressees"
        expected = self.write_sample(payload)
        self.assertEqual(read_header(self.container), expected)
        self.assertEqual(extract_container(self.container, self.output), expected)
        self.assertEqual(self.output.read_bytes(), payload)

    def test_aller_retour_avec_fichier_volumineux(self):
        payload = bytes(range(256)) * 10000  # 2,56 Mo : plusieurs lectures par blocs
        source = self.dir / "charge.bin"
        source.write_bytes(payload)
        expected = make_header(payload_size=len(payload))
        fields = {k: v for k, v in expected.items() if k != "payload_size"}
        write_container(self.container, **fields, payload=source)
        extract_container(self.container, self.output)
        self.assertEqual(self.output.read_bytes(), payload)

    def test_donnees_corrompues_sont_refusees(self):
        payload = b"donnees compressees"
        self.write_sample(payload)
        raw = bytearray(self.container.read_bytes())
        prefix = PREFIX.unpack(raw[: PREFIX.size])
        payload_start = PREFIX.size + prefix[2]
        raw[payload_start + 2] ^= 0xFF
        self.container.write_bytes(raw)
        with self.assertRaises(BinContainerError):
            extract_container(self.container, self.output)
        self.assertFalse(self.output.exists(), "Un fichier corrompu ne doit pas être livré.")

    def test_en_tete_corrompue_est_refusee(self):
        self.write_sample()
        raw = bytearray(self.container.read_bytes())
        raw[PREFIX.size + 4] ^= 0x20
        self.container.write_bytes(raw)
        with self.assertRaises(BinContainerError):
            extract_container(self.container, self.output)

    def test_conteneur_tronque_est_refuse(self):
        self.write_sample()
        self.container.write_bytes(self.container.read_bytes()[:-5])
        with self.assertRaises(BinContainerError):
            extract_container(self.container, self.output)

    def test_signature_et_version_controlees(self):
        self.write_sample()
        raw = bytearray(self.container.read_bytes())
        raw[0:6] = b"XXXXXX"
        self.container.write_bytes(raw)
        with self.assertRaises(BinContainerError):
            read_header(self.container)

        raw[0:6] = b"MEDBIN"
        raw[6] = 99
        self.container.write_bytes(raw)
        with self.assertRaises(BinContainerError):
            read_header(self.container)

    def test_taille_declaree_incoherente_est_refusee(self):
        self.write_sample(b"1234567890123456789")  # 19 octets
        raw = bytearray(self.container.read_bytes())
        start = PREFIX.size
        end = start + PREFIX.unpack(raw[: PREFIX.size])[2]
        header_json = raw[start:end].replace(b'"payload_size":19', b'"payload_size":18')
        self.assertNotEqual(header_json, raw[start:end])
        raw[start:end] = header_json
        self.container.write_bytes(raw)
        with self.assertRaises(BinContainerError):
            extract_container(self.container, self.output)

    def test_decompression_dans_un_nouveau_processus(self):
        """Aucun état en mémoire ne doit être requis pour relire un .bin."""
        self.write_sample()
        code = (
            "import sys; from app.bin_container import extract_container; "
            "h = extract_container(sys.argv[1], sys.argv[2]); "
            "print(h['media_type'], h['codec'], h['original_extension'])"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.container), str(self.output)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "image avif .png")
        self.assertEqual(self.output.read_bytes(), b" donnees compressees ")


if __name__ == "__main__":
    unittest.main()
