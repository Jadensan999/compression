"""Compression et décompression audio avec perte dans un conteneur .bin."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from app import codecs, ffmpeg_tools
from app.bin_container import extract_container, write_container
from app.media import detect_media
from app.metrics import AudioQualityResult, compare_audio
from app.results import CompressionResult

_CODEC_EXTENSION = {"opus": ".opus", "wma": ".wma", "ac3": ".ac3", "dts": ".dts"}
_BITRATE_LADDER: dict[str, list[int]] = {
    "opus": [64, 96, 128],
    "wma": [64, 96, 128],
    "ac3": [96, 128, 192],
    "dts": [384, 512, 640],
}
_RESTORE_CODEC = {
    ".wav": ["-c:a", "pcm_s16le"],
    ".aiff": ["-c:a", "pcm_s16be"],
    ".mp3": ["-c:a", "libmp3lame"],
    ".m4a": ["-c:a", "aac"],
    ".aac": ["-c:a", "aac", "-f", "adts"],
    ".ogg": ["-c:a", "libopus"],
    ".opus": ["-c:a", "libopus"],
    ".flac": ["-c:a", "flac"],
    ".wma": ["-c:a", "wmav2"],
    ".ac3": ["-c:a", "ac3"],
    ".dts": ["-c:a", "dca", "-strict", "-2"],
}
Progress = Callable[[float, str], None]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _encode(codec: str, source: Path, payload: Path, bitrate: int) -> None:
    command = [
        "ffmpeg", "-y", "-v", "error", "-i", str(source),
        "-ar", "48000", "-ac", "2", "-c:a",
    ]
    if codec == "opus":
        command.append("libopus")
    elif codec == "wma":
        command.append("wmav2")
    elif codec == "ac3":
        command.append("ac3")
    elif codec == "dts":
        command.extend(["dca", "-strict", "-2"])
    else:
        raise ValueError(f"Codec audio inconnu : {codec}")
    command.extend(["-b:a", f"{bitrate}k", str(payload)])
    ffmpeg_tools.run(command)


def _decode_to_wav(payload: Path, wav_path: Path, rate, channels) -> None:
    ffmpeg_tools.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(payload),
            "-ar", str(rate), "-ac", str(channels), str(wav_path),
        ]
    )


def _restore_audio(decoded_wav: Path, output: Path) -> None:
    extension = output.suffix.lower()
    _require(extension in _RESTORE_CODEC, f"Format audio de sortie non pris en charge : {extension}")
    ffmpeg_tools.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(decoded_wav), *_RESTORE_CODEC[extension], str(output)]
    )


def compress_audio(
    input_path,
    output_bin,
    codec: str,
    *,
    bitrate: int | None = None,
    max_attempts: int = 3,
    min_asdr_db: float | None = None,
    progress: Progress | None = None,
) -> CompressionResult:
    """Compresse un audio avec perte et mesure APSNR/ASDR après décodage.

    ``min_asdr_db`` est facultatif : aucun seuil arbitraire n'est appliqué par défaut.
    S'il est fourni, le débit est augmenté jusqu'à l'atteindre ou épuiser les essais.
    """
    _require(codec in _CODEC_EXTENSION, f"Codec audio inconnu : {codec}")
    _require(
        any(method.id == codec for method in codecs.available_methods("audio")),
        f"Codec indisponible : {codec}",
    )
    info = detect_media(input_path)
    _require(info.media_type == "audio", "Le fichier sélectionné n'est pas un fichier audio.")

    ladder = [bitrate] if bitrate is not None else _BITRATE_LADDER[codec]
    ladder = ladder[:max_attempts]
    _require(bool(ladder), "Aucun débit à tester.")

    start = time.perf_counter()
    best: tuple[AudioQualityResult, int, Path] | None = None

    sample_rate = info.metadata.get("sample_rate") or 48000
    channels = info.metadata.get("channels") or 1

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        reference = directory / "reference.wav"
        _decode_to_wav(info.path, reference, sample_rate, channels)
        for index, rate in enumerate(ladder):
            payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
            payload.unlink(missing_ok=True)
            decoded = directory / f"decoded_{index}.wav"
            _encode(codec, info.path, payload, rate)
            _decode_to_wav(payload, decoded, sample_rate, channels)
            measured = compare_audio(reference, decoded)
            if best is None or (measured.asdr_db or float("-inf")) > (best[0].asdr_db or float("-inf")):
                best = (measured, rate, payload)
            if progress is not None:
                progress((index + 1) / len(ladder), f"{codec} : débit {rate} kb/s")
            if measured.measured and (min_asdr_db is None or (measured.asdr_db or 0.0) >= min_asdr_db):
                break

        measured, rate, payload = best  # type: ignore[misc]
        elapsed = time.perf_counter() - start
        payload_size = payload.stat().st_size
        container = write_container(
            Path(output_bin),
            media_type="audio",
            original_extension=info.extension,
            codec=codec,
            lossy=True,
            params={"bitrate_kbps": rate},
            metadata=info.metadata,
            original_size=info.size,
            payload=payload,
        )
        reduction = (1.0 - payload_size / info.size) * 100.0 if info.size else 0.0
        conform = measured.measured and (
            min_asdr_db is None or (measured.asdr_db or float("-inf")) >= min_asdr_db
        )
        note = (
            "Métriques audio mesurées après décodage ; aucun seuil audio défini."
            if min_asdr_db is None and conform
            else "" if conform else "Qualité audio non mesurable ou seuil non atteint."
        )
        return CompressionResult(
            container=container,
            codec=codec,
            params={"bitrate_kbps": rate},
            original_size=info.size,
            compressed_size=payload_size,
            container_size=container.stat().st_size,
            reduction_percent=reduction,
            elapsed_seconds=elapsed,
            quality=measured,
            conform=conform,
            note=note,
        )


def decompress_audio(bin_path, output_path) -> Path:
    """Vérifie le .bin puis restitue l'audio dans son format d'origine."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        raw_payload = directory / "payload.bin"
        header = extract_container(bin_path, raw_payload)
        _require(header["media_type"] == "audio", "Ce .bin ne contient pas un fichier audio.")
        codec = header["codec"]
        _require(codec in _CODEC_EXTENSION, f"Codec audio inconnu : {codec}")

        payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
        shutil.copyfile(raw_payload, payload)
        wav = directory / "decoded.wav"
        rate = header["metadata"].get("sample_rate") or 48000
        channels = header["metadata"].get("channels") or 1
        _decode_to_wav(payload, wav, rate, channels)

        output = Path(output_path)
        if output.is_dir():
            output = output / f"{Path(bin_path).stem}_restaure{header['original_extension']}"
        _restore_audio(wav, output)
        return output
