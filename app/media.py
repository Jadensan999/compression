"""Détection du type et du format d'un fichier, au-delà de la seule extension."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.ffmpeg_tools import FFmpegError, probe

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".webp", ".bmp", ".gif", ".tif",
    ".tiff", ".avif", ".jxl", ".djvu", ".djv", ".ppm", ".pgm", ".ico",
}
AUDIO_EXTENSIONS = {
    ".wav", ".mp3", ".mp2", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac",
    ".wma", ".ac3", ".dts", ".amr", ".aiff", ".aif", ".wv",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".ts", ".mts", ".flv",
    ".wmv", ".mpg", ".mpeg", ".3gp", ".ogv",
}
TEXT_EXTENSIONS = {
    ".txt", ".html", ".htm", ".json", ".csv", ".xml", ".md", ".markdown",
    ".yaml", ".yml", ".log", ".ini", ".cfg", ".conf", ".toml", ".py", ".js",
    ".css", ".tex", ".rst", ".svg",
}
IMAGE_CODECS = {
    "png", "mjpeg", "webp", "bmp", "gif", "tiff", "avif", "jpegxl", "ppm", "pgm",
}
# Formats Pillow fiables même quand l'extension est inconnue. Les formats "bruts"
# comme TGA peuvent être devinés à tort sur des données aléatoires.
TRUSTED_PIL_FORMATS = {
    "PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF", "AVIF", "JXL", "ICO", "PPM", "PGM",
}


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    media_type: str  # image | audio | video | document
    extension: str  # extension d'origine, casse conservée
    size: int
    metadata: dict[str, Any]
    detected_by: str


class UnsupportedMediaError(ValueError):
    """Le type du fichier n'a pas pu être identifié."""


def _looks_like_text(path: Path) -> bool:
    with path.open("rb") as source:
        head = source.read(8192)
    if not head or b"\x00" in head:
        return False
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError:
        return False
    printable = sum(character.isprintable() or character in "\n\r\t" for character in text)
    return printable / len(text) > 0.9


def _stream_metadata(stream: dict) -> dict[str, Any]:
    return {
        "codec": stream.get("codec_name", ""),
        "width": stream.get("width"),
        "height": stream.get("height"),
        "sample_rate": stream.get("sample_rate"),
        "channels": stream.get("channels"),
        "duration": stream.get("duration"),
    }


def detect_media(path) -> MediaInfo:
    """Identifie image, audio, vidéo ou document texte."""
    source = Path(path)
    if not source.is_file():
        raise UnsupportedMediaError(f"Fichier introuvable : {source}")
    extension = source.suffix
    key = extension.lower()
    size = source.stat().st_size

    if key in TEXT_EXTENSIONS:
        return MediaInfo(source, "document", extension, size, {}, "extension")

    # DjVu : ni Pillow ni FFmpeg ne le lisent dans cet environnement.
    with source.open("rb") as source_file:
        head = source_file.read(12)
    if key in {".djvu", ".djv"} or head.startswith((b"AT&T", b"DJVU")):
        return MediaInfo(source, "image", extension, size, {"format": "djvu"}, "signature")

    try:
        from PIL import Image

        with Image.open(source) as image:
            image.verify()
            detected_format = image.format
        if key in IMAGE_EXTENSIONS or detected_format in TRUSTED_PIL_FORMATS:
            with Image.open(source) as image:
                metadata = {
                    "format": image.format,
                    "width": image.width,
                    "height": image.height,
                    "mode": image.mode,
                }
            return MediaInfo(source, "image", extension, size, metadata, "pillow")
    except Exception:
        pass

    try:
        data = probe(source)
    except FFmpegError:
        data = {}

    streams = data.get("streams", [])
    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video = [stream for stream in streams if stream.get("codec_type") == "video"]
    if audio and not video:
        return MediaInfo(source, "audio", extension, size, _stream_metadata(audio[0]), "ffprobe")
    if video:
        metadata = _stream_metadata(video[0])
        single_image = (
            key in IMAGE_EXTENSIONS
            or (metadata["codec"] in IMAGE_CODECS and not metadata["duration"])
        )
        media_type = "image" if single_image else "video"
        return MediaInfo(source, media_type, extension, size, metadata, "ffprobe")

    if key in IMAGE_EXTENSIONS:
        return MediaInfo(source, "image", extension, size, {}, "extension")
    if key in AUDIO_EXTENSIONS:
        return MediaInfo(source, "audio", extension, size, {}, "extension")
    if key in VIDEO_EXTENSIONS:
        return MediaInfo(source, "video", extension, size, {}, "extension")
    if _looks_like_text(source):
        return MediaInfo(source, "document", extension or ".txt", size, {}, "contenu")

    raise UnsupportedMediaError(f"Type de média non reconnu : {source.name}")
