"""Registre des méthodes : disponibilité réelle, type de média, perte/sans perte."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from app import ffmpeg_tools
from app.media import MediaInfo

_ALL_TYPES = ("image", "audio", "video", "document")


@dataclass(frozen=True)
class Method:
    id: str
    label: str
    media_types: tuple[str, ...]
    lossy: bool
    available: bool
    reason: str = ""


def _has_avif() -> tuple[bool, str]:
    try:
        import pillow_avif  # noqa: F401  # enregistre le format dans Pillow
    except ImportError:
        return False, "pillow-avif-plugin absent"
    from PIL import Image

    return (True, "") if "AVIF" in Image.SAVE else (False, "plugin AVIF non enregistré")


def _has_module(name: str) -> tuple[bool, str]:
    try:
        __import__(name)
        return True, ""
    except ImportError:
        return False, f"module {name} absent"


def _has_tools(*names: str) -> tuple[bool, str]:
    missing = [name for name in names if not ffmpeg_tools.tool_available(name)]
    return (not missing, f"outil(s) absent(s) : {', '.join(missing)}" if missing else "")


def _has_ffmpeg_codec(encoder: str, decoder: str | None = None) -> tuple[bool, str]:
    decoder = decoder or encoder
    if ffmpeg_tools.encoder_available(encoder) and ffmpeg_tools.decoder_available(decoder):
        return True, ""
    return False, f"codec FFmpeg absent ({encoder}/{decoder})"


@lru_cache(maxsize=1)
def registry() -> tuple[Method, ...]:
    """Construit le registre une seule fois ; les contrôles d'outils sont réels."""
    methods: list[Method] = []

    def add(id_, label, types, lossy, check):
        available, reason = check()
        methods.append(Method(id_, label, types, lossy, available, reason))

    # Algorithmes généraux sans perte : utilisables pour tout type de fichier.
    add("7z", "7-Zip (sans perte)", _ALL_TYPES, False, lambda: _has_tools("7z"))
    add("xz", "XZ / LZMA (sans perte)", _ALL_TYPES, False, lambda: _has_module("lzma"))
    add("bzip2", "Bzip2 (sans perte)", _ALL_TYPES, False, lambda: _has_module("bz2"))
    add("brotli", "Brotli (sans perte)", _ALL_TYPES, False, lambda: _has_module("brotli"))
    add("lz4", "LZ4 (sans perte)", _ALL_TYPES, False, lambda: _has_module("lz4.frame"))

    # Images avec perte (PNG-8 peut être sans perte si <= 256 couleurs, mais la
    # réduction de palette est traitée comme une méthode avec contrôle de qualité).
    add("avif", "AVIF (avec perte)", ("image",), True, _has_avif)
    add("jpegxl", "JPEG-XL (avec perte)", ("image",), True, lambda: _has_tools("cjxl", "djxl"))
    add("png8", "PNG-8 / palette 256 couleurs", ("image",), True, lambda: _has_module("PIL"))
    add("djvu", "DjVu (avec perte)", ("image",), True, lambda: _has_tools("c44", "ddjvu"))

    # Audio avec perte.
    add("opus", "Opus (avec perte)", ("audio",), True, lambda: _has_ffmpeg_codec("libopus"))
    add("wma", "WMA (avec perte)", ("audio",), True, lambda: _has_ffmpeg_codec("wmav2"))
    add("ac3", "AC-3 (avec perte)", ("audio",), True, lambda: _has_ffmpeg_codec("ac3"))
    add("dts", "DTS (avec perte)", ("audio",), True, lambda: _has_ffmpeg_codec("dca"))
    add("amr", "AMR (avec perte)", ("audio",), True, lambda: _has_ffmpeg_codec("amrnb"))

    # Vidéo avec perte.
    add("hevc", "H.265 / HEVC (avec perte)", ("video",), True, lambda: _has_ffmpeg_codec("libx265", "hevc"))
    add("vp9", "VP9 (avec perte)", ("video",), True, lambda: _has_ffmpeg_codec("libvpx-vp9", "vp9"))
    add("vp8", "VP8 (avec perte)", ("video",), True, lambda: _has_ffmpeg_codec("libvpx", "vp8"))

    return tuple(methods)


def available_methods(media_type: str) -> list[Method]:
    return [m for m in registry() if media_type in m.media_types and m.available]


def auto_select(media_type: str, info: MediaInfo | None = None) -> list[str]:
    """Sélection courte et pertinente, jamais la totalité des algorithmes."""
    available = {method.id for method in available_methods(media_type)}
    if media_type == "image" and info is not None:
        mode = str(info.metadata.get("mode", ""))
        if mode == "1" and "djvu" in available:
            return ["djvu"]
        if mode in {"P", "L"} and "png8" in available:
            return ["png8"]
    defaults = {
        "image": ("avif", "jpegxl"),
        "audio": ("opus",),
        "video": ("hevc", "vp9"),
        "document": ("xz", "brotli"),
    }
    return [method for method in defaults.get(media_type, ()) if method in available]
