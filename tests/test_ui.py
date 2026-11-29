"""Test rapide de l'interface : chargement et stratégie automatique."""

import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image


@unittest.skipUnless(os.environ.get("DISPLAY"), "Aucun écran disponible pour Tkinter")
class UITests(unittest.TestCase):
    def test_chargement_image_affiche_strategie(self):
        from app.ui import App

        app = App()
        app.withdraw()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                source = Path(temporary) / "image.png"
                Image.new("RGB", (32, 32), "blue").save(source)
                app.set_media(source)
                self.assertEqual(app.media_info.media_type, "image")
                self.assertEqual(app.output_dir.get(), str(source.parent))
                self.assertEqual(str(app.compress_button["state"]), "normal")
                self.assertEqual(str(app.verify_button["state"]), "disabled")
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
