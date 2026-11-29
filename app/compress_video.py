"""Compression et décompression vidéo avec perte dans un conteneur .bin."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from app import ffmpeg_tools
from app.bin_container import extract_container, write_container
from app.codecs import available_methods
from app.media import detect_media
from app.metrics import VideoQualityResult, compare_video
from app.results import CompressionResult

_CODEC_EXTENSION = {"hevc": ".mkv", "vp9": ".webm", "vp8": ".webm"}
_ENCODER = {"hevc": "libx265", "vp9": "libvpx-vp9", "vp8": "libvpx"}
_CRF_LADDER: dict[str, list[int]] = {
    "hevc": [28, 23, 18],
    "vp9": [32, 28, 23],
    "vp8": [32, 28, 23],
}
_FALLBACK_VIDEO = {
    ".mp4": ["-c:v", "libx264", "-preset", "fast", "-crf", "18"],
    ".m4v": ["-c:v", "libx264", "-preset", "fast", "-crf", "18"],
    ".mov": ["-c:v", "libx264", "-preset", "fast", "-crf", "18"],
    ".mkv": ["-c:v", "libx265", "-crf", "18", "-preset", "fast"],
    ".webm": ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "18", "-deadline", "good"],
    ".avi": ["-c:v", "mpeg4", "-q:v", "3"],
}
_FALLBACK_AUDIO = {
    ".mp4": ["-c:a", "aac", "-b:a", "128k"],
    ".m4v": ["-c:a", "aac", "-b:a", "128k"],
    ".mov": ["-c:a", "aac", "-b:a", "128k"],
    ".mkv": ["-c:a", "libopus", "-b:a", "96k"],
    ".webm": ["-c:a", "libopus", "-b:a", "96k"],
    ".avi": ["-c:a", "libmp3lame", "-b:a", "128k"],
}
Progress = Callable[[float, str], None]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _audio_info(path: Path) -> dict | None:
    streams = ffmpeg_tools.probe(path).get("streams", [])
    return next((stream for stream in streams if stream.get("codec_type") == "audio"), None)


def _has_audio(path: Path) -> bool:
    return _audio_info(path) is not None


def _encode(codec: str, source: Path, payload: Path, crf: int, with_audio: bool) -> None:
    command = [
        "ffmpeg", "-y", "-v", "error", "-i", str(source),
        "-c:v", _ENCODER[codec], "-crf", str(crf), "-pix_fmt", "yuv420p",
    ]
    if codec == "hevc":
        # 'medium' (défaut x265) est beaucoup trop lent sur du 1080p ;
        # 'faster' conserve une bonne qualité tout en divisant le temps par ~2.
        command.extend(["-preset", "faster"])
    if codec in {"vp9", "vp8"}:
        command.extend(["-b:v", "0", "-deadline", "good", "-cpu-used", "4"])
    if with_audio:
        command.extend(["-c:a", "libopus", "-b:a", "96k"])
    command.append(str(payload))
    ffmpeg_tools.run(command)


def compress_video(
    input_path,
    output_bin,
    codec: str,
    *,
    crf: int | None = None,
    max_attempts: int = 3,
    progress: Progress | None = None,
) -> CompressionResult:
    """Compresse une vidéo avec perte et mesure PSNR/SSIM après décodage.

    Les valeurs CRF sont augmentées en qualité tant que PSNR >= 35 dB et
    SSIM >= 0,95 ne sont pas atteints (ainsi que l'audio, s'il est mesurable).
    """
    _require(codec in _CODEC_EXTENSION, f"Codec vidéo inconnu : {codec}")
    _require(
        any(method.id == codec for method in available_methods("video")),
        f"Codec indisponible : {codec}",
    )
    info = detect_media(input_path)
    _require(info.media_type == "video", "Le fichier sélectionné n'est pas une vidéo.")

    ladder = [crf] if crf is not None else _CRF_LADDER[codec]
    ladder = ladder[:max_attempts]
    _require(bool(ladder), "Aucune valeur CRF à tester.")

    audio = _audio_info(info.path)
    with_audio = audio is not None
    metadata = dict(info.metadata)
    metadata["has_audio"] = with_audio
    sample_rate = (audio or {}).get("sample_rate") or 48000
    channels = (audio or {}).get("channels") or 2
    metadata["sample_rate"] = sample_rate
    metadata["channels"] = channels
    start = time.perf_counter()
    attempts: list[tuple[VideoQualityResult, int, Path, int]] = []

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for index, parameter in enumerate(ladder):
            payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
            payload.unlink(missing_ok=True)
            _encode(codec, info.path, payload, parameter, with_audio)
            measured = compare_video(
                info.path, payload, sample_rate=sample_rate, channels=channels
            )
            attempts.append((measured, parameter, payload, payload.stat().st_size))
            if progress is not None:
                progress((index + 1) / len(ladder), f"{codec} : CRF {parameter}")
            if measured.conform:
                break

        # On garde l'essai conforme le plus compact ; si aucun n'est conforme,
        # le plus compact est conservé mais explicitement marqué non conforme.
        conforming = [attempt for attempt in attempts if attempt[0].conform]
        measured, parameter, payload, payload_size = min(
            conforming or attempts, key=lambda attempt: attempt[3]
        )
        elapsed = time.perf_counter() - start
        container = write_container(
            Path(output_bin),
            media_type="video",
            original_extension=info.extension,
            codec=codec,
            lossy=True,
            params={"crf": parameter},
            metadata=metadata,
            original_size=info.size,
            payload=payload,
        )
        reduction = (1.0 - payload_size / info.size) * 100.0 if info.size else 0.0
        return CompressionResult(
            container=container,
            codec=codec,
            params={"crf": parameter},
            original_size=info.size,
            compressed_size=payload_size,
            container_size=container.stat().st_size,
            reduction_percent=reduction,
            elapsed_seconds=elapsed,
            quality=measured,
            conform=measured.conform,
            note="" if measured.conform else "Seuils non atteints après ajustement.",
        )


def decompress_video(bin_path, output_path) -> Path:
    """Vérifie le .bin puis restitue la vidéo dans son format d'origine."""
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        raw_payload = directory / "payload.bin"
        header = extract_container(bin_path, raw_payload)
        _require(header["media_type"] == "video", "Ce .bin ne contient pas une vidéo.")
        codec = header["codec"]
        _require(codec in _CODEC_EXTENSION, f"Codec vidéo inconnu : {codec}")

        payload = directory / f"payload{_CODEC_EXTENSION[codec]}"
        shutil.copyfile(raw_payload, payload)
        output = Path(output_path)
        if output.is_dir():
            output = output / f"{Path(bin_path).stem}_restaure{header['original_extension']}"

        # Copie des flux si le conteneur le permet ; sinon réencodage de dernier recours.
        try:
            ffmpeg_tools.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(payload), "-c", "copy", str(output)]
            )
        except ffmpeg_tools.FFmpegError:
            extension = output.suffix.lower()
            command = ["ffmpeg", "-y", "-v", "error", "-i", str(payload)]
            command.extend(_FALLBACK_VIDEO.get(extension, ["-c:v", "libx264", "-preset", "fast", "-crf", "18"]))
            if _has_audio(payload):
                command.extend(_FALLBACK_AUDIO.get(extension, ["-c:a", "aac", "-b:a", "128k"]))
            command.append(str(output))
            ffmpeg_tools.run(command)
        return output
