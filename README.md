# Outil de compression multimédia

Application Tkinter de compression/décompression avec perte. Développement progressif.

## État actuel

- [x] Analyse de l’environnement et architecture
- [x] Étape 3 : conteneur binaire `.bin` (`app/bin_container.py`) et ses tests
- [x] Étape 4 : détection des médias (image/audio/vidéo/**documents texte**), compression image et sans perte, métriques PSNR/SSIM
- [x] Étape 5 : compression audio avec perte (Opus, WMA, AC-3, DTS), métriques APSNR/ASDR
- [x] Étape 6 : compression vidéo avec perte (H.265/HEVC, VP9, VP8), PSNR/SSIM + audio mesuré
- [x] Étape 7 : interface Tkinter en fenêtre unique (`app/ui.py`, `main.py`)

## Lancement

```bash
python3 main.py
```

L'interface permet d'importer un média, de voir son aperçu et ses informations, puis de lancer
une **compression automatique**. Le programme choisit la méthode et les paramètres les plus adaptés,
affiche les statistiques avant/après, vérifie la décompression du `.bin`, et propose aussi
une décompression/vérification manuelle d'un `.bin` existant.

## Règles actuelles

- **Texte/document** : compression **sans perte** uniquement.
- **Image/vidéo** : compression **avec perte** uniquement.
- **Audio** : compression avec perte.
- **Objectif** : réduction >= 70 % quand c'est atteignable sans sacrifier la qualité. La qualité
  mesurée reste prioritaire : un essai petit mais non conforme n'est jamais retenu à la place d'un
  essai conforme plus gros. Si 70 % n'est pas atteignable avec un résultat conforme, le meilleur
  résultat conforme est conservé et l'objectif est signalé comme non atteint.
- **Vidéo** : un seul codec testé (HEVC en `preset faster` si disponible, sinon VP8), au plus deux CRF
  (26 puis 22 pour HEVC). Les mesures PSNR/SSIM alignent les images **par index de frame** et sont
  calculées en un seul passage de décodage, ce qui est à la fois précis et rapide sur les vidéos
  de téléphone à cadence variable.
- **Vérification** : après compression, le `.bin` est relu, décompressé et contrôlé (octets identiques
  pour le sans perte, métriques réelles pour le avec perte). Le bouton "Vérifier le .bin" permet de
  refaire ce contrôle.

### Types et extensions pris en charge

La détection ne se limite pas à l’extension : elle utilise Pillow, `ffprobe` et le contenu du fichier.
- Texte : `.txt`, `.html`, `.json`, `.csv`, `.xml`, `.md`, `.yaml`, `.log`, etc. (extension inconnue également détectée par le contenu).
- Images : `.png`, `.jpg`, `.webp`, `.avif`, `.jxl`, `.djvu`, `.bmp`, `.gif`, `.tiff`, etc.
- Audio : `.wav`, `.mp3`, `.m4a`, `.ogg`, `.opus`, `.flac`, `.wma`, `.ac3`, `.dts`, `.amr`, etc.
- Vidéo : `.mp4`, `.mkv`, `.webm`, `.avi`, `.mov`, `.ts`, etc.

L’extension d’origine est conservée dans l’en-tête du `.bin` et utilisée pour la restauration.
Les méthodes sans perte (7z, XZ, Bzip2, Brotli, LZ4) sont vérifiées octet pour octet.

## Format du conteneur `.bin` (version 1)

| Champ | Taille | Description |
|---|---|---|
| Signature | 6 octets | `MEDBIN` |
| Version | 1 octet | `1` |
| Longueur de l’en-tête | 4 octets | `uint32` little-endian |
| En-tête JSON | variable | `media_type`, `original_extension`, `codec`, `lossy`, `params`, `metadata`, `original_size`, `payload_size` |
| Données compressées | variable | flux binaire produit par le codec |
| Checksum | 32 octets | SHA-256 de (en-tête JSON + données compressées) |

L’en-tête contient tout le contexte nécessaire : une décompression peut avoir lieu
dans une autre session, après redémarrage, sans information conservée en mémoire.
Le checksum est vérifié avant la remise du fichier ; en cas d’échec, aucun fichier
de sortie n’est produit.

## Utilisation du module

```python
from app.bin_container import write_container, read_header, extract_container

write_container("sortie.bin", media_type="image", original_extension=".png",
                codec="avif", lossy=True, params={"quality": 60},
                metadata={"width": 800, "height": 600},
                original_size=len(donnees_png), payload=donnees_avif)

infos = read_header("sortie.bin")          # lecture de l'en-tête seul
extract_container("sortie.bin", "image.png")  # vérifie le SHA-256 puis restore
```

```python
from app.compress_image import compress_image, decompress_image
from app.lossless import compress_lossless, decompress_lossless

resultat = compress_image("photo.png", "photo.bin", "avif")
print(resultat.quality.summary(), resultat.conform)
decompress_image("photo.bin", "photo_restauree.png")

resultat = compress_lossless("data.json", "data.bin", "xz")
print(resultat.conform)  # True seulement si les octets sont identiques après décodage
decompress_lossless("data.bin", "data_restaure.json")
```

```python
from app.compress_audio import compress_audio, decompress_audio

resultat = compress_audio("son.wav", "son.bin", "opus", bitrate=96)
print(resultat.quality.summary())
decompress_audio("son.bin", "son_restaure.wav")
```

Pour l'audio, les métriques sont **APSNR** et **ASDR**, calculées sur les échantillons
PCM décodés ; aucun seuil arbitraire n'est appliqué par défaut. Un seuil ASDR peut être
fourni explicitement à `compress_audio(..., min_asdr_db=...)` ; le débit est alors ajusté
et un résultat non atteint n'est jamais déclaré conforme.

```python
from app.compress_video import compress_video, decompress_video

resultat = compress_video("clip.mp4", "clip.bin", "hevc", crf=28)
print(resultat.quality.summary(), resultat.conform)
decompress_video("clip.bin", "clip_restaure.mp4")
```

La vidéo est toujours compressée **avec perte** (CRF ajusté). Les métriques PSNR/SSIM
sont mesurées par les filtres FFmpeg sur les flux décodés ; si la vidéo possède une piste
audio, celle-ci est conservée et mesurée avec APSNR/ASDR.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Dépendances

Voir `requirements.txt` et l’analyse d’environnement. Deux limitations connues :
- **AMR** : ce build FFmpeg sait lire l’AMR mais ne sait pas l’encoder ; la méthode sera désactivée automatiquement.
- **DjVu** : l’écriture nécessite `sudo apt-get install -y djvulibre-bin` (non installé ici, mot de passe sudo requis).
