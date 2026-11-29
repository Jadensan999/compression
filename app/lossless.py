"""Compression sans perte des fichiers (texte, HTML, JSON, et tout autre média)."""

from __future__ import annotations

import bz2
import filecmp
import lzma
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

from app import ffmpeg_tools
from app.bin_container import extract_container, write_container
from app.media import detect_media
from app.results import CompressionResult

try:
    import brotli
except ImportError:
    brotli = None  # type: ignore[assignment]
try:
    import lz4.frame as lz4_frame
except ImportError:
    lz4_frame = None  # type: ignore[assignment]

LEVEL = 9
_CHUNK_SIZE = 1024 * 1024
Progress = Callable[[float, str], None]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _compress_file(codec: str, source: Path, payload: Path) -> None:
    if codec == "7z":
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "data.7z"
            ffmpeg_tools.run(["7z", "a", "-t7z", f"-mx={LEVEL}", str(archive), str(source)])
            shutil.copyfile(archive, payload)
    elif codec == "xz":
        with lzma.open(payload, "wb", preset=LEVEL) as output:
            with source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, _CHUNK_SIZE)
    elif codec == "bzip2":
        with bz2.open(payload, "wb", compresslevel=LEVEL) as output:
            with source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, _CHUNK_SIZE)
    elif codec == "brotli":
        _require(brotli is not None, "Module brotli absent.")
        compressor = brotli.Compressor(quality=LEVEL)
        with payload.open("wb") as output:
            with source.open("rb") as input_file:
                while chunk := input_file.read(_CHUNK_SIZE):
                    output.write(compressor.process(chunk))
            output.write(compressor.finish())
    elif codec == "lz4":
        _require(lz4_frame is not None, "Module lz4 absent.")
        with lz4_frame.open(payload, "wb", compression_level=LEVEL) as output:
            with source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, _CHUNK_SIZE)
    else:
        raise ValueError(f"Algorithme sans perte inconnu : {codec}")


def _decompress_file(codec: str, payload: Path, output: Path) -> None:
    if codec == "7z":
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "data.7z"
            shutil.copyfile(payload, archive)
            output.write_bytes(ffmpeg_tools.run_raw(["7z", "x", "-so", str(archive)]))
    elif codec == "xz":
        with lzma.open(payload, "rb") as compressed, output.open("wb") as restored:
            shutil.copyfileobj(compressed, restored, _CHUNK_SIZE)
    elif codec == "bzip2":
        with bz2.open(payload, "rb") as compressed, output.open("wb") as restored:
            shutil.copyfileobj(compressed, restored, _CHUNK_SIZE)
    elif codec == "brotli":
        _require(brotli is not None, "Module brotli absent.")
        decompressor = brotli.Decompressor()
        with payload.open("rb") as compressed, output.open("wb") as restored:
            while chunk := compressed.read(_CHUNK_SIZE):
                restored.write(decompressor.process(chunk))
    elif codec == "lz4":
        _require(lz4_frame is not None, "Module lz4 absent.")
        with lz4_frame.open(payload, "rb") as compressed, output.open("wb") as restored:
            shutil.copyfileobj(compressed, restored, _CHUNK_SIZE)
    else:
        raise ValueError(f"Algorithme sans perte inconnu : {codec}")


def compress_lossless(
    input_path,
    output_bin,
    codec: str,
    *,
    progress: Progress | None = None,
) -> CompressionResult:
    """Compresse sans perte dans un .bin et vérifie l'égalité octet pour octet."""
    info = detect_media(input_path)
    start = time.perf_counter()

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        payload = directory / "payload.bin"
        _compress_file(codec, info.path, payload)
        if progress is not None:
            progress(0.5, f"{codec} : compression terminée")
        elapsed = time.perf_counter() - start
        payload_size = payload.stat().st_size
        container = write_container(
            Path(output_bin),
            media_type=info.media_type,
            original_extension=info.extension,
            codec=codec,
            lossy=False,
            params={"level": LEVEL},
            metadata=info.metadata,
            original_size=info.size,
            payload=payload,
        )
        # Aucune conformité sans mesure réelle : on redécompresse et on compare.
        compressed = directory / "payload_extraite.bin"
        restored = directory / "restored"
        extract_container(container, compressed)
        _decompress_file(codec, compressed, restored)
        conform = filecmp.cmp(info.path, restored, shallow=False)
        if progress is not None:
            progress(1.0, f"{codec} : intégrité {'vérifiée' if conform else 'échouée'}")

    reduction = (1.0 - payload_size / info.size) * 100.0 if info.size else 0.0
    return CompressionResult(
        container=container,
        codec=codec,
        params={"level": LEVEL},
        original_size=info.size,
        compressed_size=payload_size,
        container_size=container.stat().st_size,
        reduction_percent=reduction,
        elapsed_seconds=elapsed,
        quality=None,
        conform=conform,
        note="" if conform else "La décompression n'a pas redonné le fichier original.",
    )


def decompress_lossless(bin_path, output_path) -> Path:
    """Restitue les octets d'origine dans le format conservé par l'en-tête."""
    with tempfile.TemporaryDirectory() as temporary:
        payload = Path(temporary) / "payload.bin"
        header = extract_container(bin_path, payload)
        _require(not header["lossy"], "Ce .bin utilise un codec avec perte.")
        codec = header["codec"]
        output = Path(output_path)
        if output.is_dir():
            extension = header["original_extension"] or ".bin"
            output = output / f"{Path(bin_path).stem}_restaure{extension}"
        _decompress_file(codec, payload, output)
        return output
