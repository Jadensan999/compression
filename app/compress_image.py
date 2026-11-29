"""Compression et décompression des images dans un conteneur .bin."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from PIL import Image

try:
    import pillow_avif  # noqa: F401  # enregistre AVIF dans Pillow
except ImportError:
    pass

from app import codecs, ffmpeg_tools
from app.bin_container import extract_container, write_container
from app.media import detect_media
from app.metrics import compare_images
from app.results import CompressionResult

_CODEC_EXTENSION = {
    "avif": ".avif",
    "jpegxl": ".jxl",
    "png8": ".png",
    "djvu": ".djvu",
}
# Du plus compact au plus fidèle ; on s'arrête dès que les seuils sont atteints.
_QUALITY_LADDER: dict[str, list[Any]] = {
    "avif": [60, 70, 80, 90],
    "jpegxl": [1.0, 0.7, 0.4, 0.1],
    "png8": [256],
    "djvu": [75, 85, 95],
}
Progress = Callable[[float, str], None]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _encode(codec: str, source: Path, destination: Path, parameter: Any) -> None:
    if codec == "avif":
        with Image.open(source) as image:
            image.convert("RGB").save(destination, format="AVIF", quality=int(parameter), speed=6)
    elif codec == "jpegxl":
        # cjxl ne sait pas lire tous les formats gérés par Pillow (par ex. le TIFF).
        # On convertit donc d'abord en PNG, qu'il décode toujours.
        with tempfile.TemporaryDirectory() as temporary:
            intermediate = Path(temporary) / "entree.png"
            with Image.open(source) as image:
                image.convert("RGB").save(intermediate, format="PNG")
            ffmpeg_tools.run(
                ["cjxl", str(intermediate), str(destination), "-d", str(parameter), "-e", "7"]
            )
    elif codec == "png8":
        with Image.open(source) as image:
            image.convert("RGB").quantize(
                colors=int(parameter), method=Image.Quantize.MEDIANCUT
            ).save(destination, format="PNG", optimize=True)
    elif codec == "djvu":
        ppm = destination.with_suffix(".ppm")
        with Image.open(source) as image:
            image.convert("RGB").save(ppm, format="PPM")
        ffmpeg_tools.run(["c44", "-quality", str(int(parameter)), str(ppm), str(destination)])
        ppm.unlink(missing_ok=True)
    else:
        raise ValueError(f"Codec image non pris en charge : {codec}")


def _decode(codec: str, payload: Path, decoded_png: Path) -> None:
    if codec in {"avif", "png8"}:
        with Image.open(payload) as image:
            image.convert("RGB").save(decoded_png, format="PNG")
    elif codec == "jpegxl":
        ffmpeg_tools.run(["djxl", str(payload), str(decoded_png)])
    elif codec == "djvu":
        pnm = decoded_png.with_suffix(".pnm")
        ffmpeg_tools.run(["ddjvu", "-format=pnm", str(payload), str(pnm)])
        with Image.open(pnm) as image:
            image.convert("RGB").save(decoded_png, format="PNG")
        pnm.unlink(missing_ok=True)
    else:
        raise ValueError(f"Codec image non pris en charge : {codec}")


def _save_decoded(decoded_png: Path, output: Path) -> None:
    """Restaure dans le format d'origine indiqué par l'extension de sortie."""
    extension = output.suffix.lower()
    if extension == ".jxl":
        ffmpeg_tools.run(["cjxl", str(decoded_png), str(output), "-d", "0", "-e", "7"])
        return
    if extension == ".djvu":
        ppm = output.with_suffix(".ppm")
        with Image.open(decoded_png) as image:
            image.convert("RGB").save(ppm, format="PPM")
        ffmpeg_tools.run(["c44", str(ppm), str(output)])
        ppm.unlink(missing_ok=True)
        return
    with Image.open(decoded_png) as image:
        rgb = image.convert("RGB")
        if extension in {".jpg", ".jpeg", ".jpe", ".jfif"}:
            rgb.save(output, format="JPEG", quality=95, subsampling=0)
        else:
            rgb.save(output)


def compress_image(
    input_path,
    output_bin,
    codec: str,
    *,
    quality: Any | None = None,
    max_attempts: int = 4,
    progress: Progress | None = None,
) -> CompressionResult:
    """Compresse une image, mesure la qualité après décodage, écrit le .bin.

    Les paramètres sont ajustés automatiquement tant que PSNR >= 35 dB et
    SSIM >= 0,95 ne sont pas atteints (ou jusqu'à ``max_attempts`` essais).
    """
    _require(codec in _CODEC_EXTENSION, f"Codec image inconnu : {codec}")
    _require(
        any(method.id == codec for method in codecs.available_methods("image")),
        f"Codec indisponible : {codec}",
    )
    info = detect_media(input_path)
    _require(info.media_type == "image", "Le fichier sélectionné n'est pas une image.")

    ladder = [quality] if quality is not None else _QUALITY_LADDER[codec]
    ladder = ladder[:max_attempts]
    _require(bool(ladder), "Aucun niveau de qualité à tester.")

    container_path = Path(output_bin)
    start = time.perf_counter()
    best: tuple[Any, Any, Path] | None = None

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for index, parameter in enumerate(ladder):
            payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
            payload.unlink(missing_ok=True)
            decoded = directory / f"decoded_{index}.png"
            _encode(codec, info.path, payload, parameter)
            _decode(codec, payload, decoded)
            measured = compare_images(info.path, decoded)
            if best is None or (measured.ssim or 0.0) > (best[0].ssim or 0.0):
                best = (measured, parameter, payload)
            if progress is not None:
                progress((index + 1) / len(ladder), f"{codec} : essai {index + 1}/{len(ladder)}")
            if measured.conform:
                break

        measured, parameter, payload = best  # type: ignore[misc]
        elapsed = time.perf_counter() - start
        payload_size = payload.stat().st_size
        container = write_container(
            container_path,
            media_type="image",
            original_extension=info.extension,
            codec=codec,
            lossy=True,
            params={"quality": parameter},
            metadata=info.metadata,
            original_size=info.size,
            payload=payload,
        )
        reduction = (1.0 - payload_size / info.size) * 100.0 if info.size else 0.0
        return CompressionResult(
            container=container,
            codec=codec,
            params={"quality": parameter},
            original_size=info.size,
            compressed_size=payload_size,
            container_size=container.stat().st_size,
            reduction_percent=max(reduction, 0.0),
            elapsed_seconds=elapsed,
            quality=measured,
            conform=measured.conform,
            note="Seuils non atteints après ajustement." if not measured.conform else "",
        )


def decompress_image(bin_path, output_path) -> Path:
    """Vérifie le .bin puis restitue l'image dans son format d'origine."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        raw_payload = directory / "payload.bin"
        header = extract_container(bin_path, raw_payload)
        _require(header["media_type"] == "image", "Ce .bin ne contient pas une image.")
        codec = header["codec"]
        _require(codec in _CODEC_EXTENSION, f"Codec image inconnu : {codec}")

        payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
        shutil.copyfile(raw_payload, payload)
        decoded = directory / "decoded.png"
        _decode(codec, payload, decoded)

        output = Path(output_path)
        if output.is_dir():
            extension = header["original_extension"] or ".png"
            output = output / f"{Path(bin_path).stem}_restaure{extension}"
        _save_decoded(decoded, output)
        return output
