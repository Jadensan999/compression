"""Qualité réelle des images : PSNR et SSIM mesurés après décodage."""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image
from skimage.metrics import peak_signal_noise_ratio, structural_similarity

from app import ffmpeg_tools

PSNR_MIN = 35.0  # dB
SSIM_MIN = 0.95


@dataclass(frozen=True)
class QualityResult:
    psnr: float | None
    ssim: float | None
    psnr_ok: bool
    ssim_ok: bool
    conform: bool
    note: str = ""

    def summary(self) -> str:
        if self.psnr is None or self.ssim is None:
            return f"Qualité non mesurable ({self.note})"
        return (
            f"PSNR {self.psnr:.2f} dB ({'OK' if self.psnr_ok else 'insuffisant'}) ; "
            f"SSIM {self.ssim:.4f} ({'OK' if self.ssim_ok else 'insuffisant'}) ; "
            f"{'conforme' if self.conform else 'non conforme'}"
        )


def _pixels(path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB"), dtype=np.uint8)


def compare_images(original_path, decoded_path) -> QualityResult:
    """Compare deux images après décodage ; seuils : PSNR >= 35 dB et SSIM >= 0,95."""
    original = _pixels(original_path)
    decoded = _pixels(decoded_path)
    if original.shape != decoded.shape:
        return QualityResult(None, None, False, False, False, "dimensions différentes")
    if original.size == 0:
        return QualityResult(None, None, False, False, False, "image vide")

    with np.errstate(divide="ignore"):
        psnr = float(peak_signal_noise_ratio(original, decoded, data_range=255))
    ssim = float(structural_similarity(original, decoded, channel_axis=2, data_range=255))
    psnr_ok = psnr >= PSNR_MIN
    ssim_ok = ssim >= SSIM_MIN
    return QualityResult(psnr, ssim, psnr_ok, ssim_ok, psnr_ok and ssim_ok)


@dataclass(frozen=True)
class AudioQualityResult:
    """APSNR/ASDR mesurés sur les échantillons PCM décodés (pas de PSNR/SSIM image)."""

    apsnr_db: float | None
    asdr_db: float | None
    channels: int
    duration_seconds: float
    measured: bool
    note: str = ""

    def summary(self) -> str:
        if not self.measured or self.apsnr_db is None or self.asdr_db is None:
            return f"Qualité audio non mesurée ({self.note})"
        return f"APSNR {self.apsnr_db:.2f} dB ; ASDR {self.asdr_db:.2f} dB (mesurés après décodage)"


def _pcm(path) -> tuple[np.ndarray, int, float]:
    with wave.open(str(path), "rb") as sound:
        width = sound.getsampwidth()
        channels = sound.getnchannels()
        duration = sound.getnframes() / sound.getframerate()
        frames = sound.readframes(sound.getnframes())
    if width == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
    elif width == 2:
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 4:
        samples = np.frombuffer(frames, dtype="<i4").astype(np.float64) / 2147483648.0
    else:
        raise ValueError(f"Profondeur audio non prise en charge : {width} octets")
    return samples, channels, duration


def compare_audio(original_path, decoded_path) -> AudioQualityResult:
    """Compare deux fichiers WAV PCM après décodage du codec avec perte."""
    original, original_channels, duration = _pcm(original_path)
    decoded, decoded_channels, _ = _pcm(decoded_path)
    if original_channels != decoded_channels:
        return AudioQualityResult(
            None, None, original_channels, duration, False, "nombre de canaux différent"
        )
    count = min(original.size, decoded.size)
    if count == 0:
        return AudioQualityResult(None, None, original_channels, duration, False, "audio vide")

    original = original[:count]
    decoded = decoded[:count]
    error = original - decoded
    mse = float(np.mean(error * error))
    power = float(np.mean(original * original))
    with np.errstate(divide="ignore", invalid="ignore"):
        apsnr = float("inf") if mse == 0.0 else 10.0 * math.log10(1.0 / mse)
        asdr = float("inf") if mse == 0.0 else 10.0 * math.log10(power / mse)
    note = "signal original silencieux" if power == 0.0 else ""
    return AudioQualityResult(
        round(apsnr, 3), round(asdr, 3), original_channels, duration, True, note
    )


@dataclass(frozen=True)
class VideoQualityResult:
    """PSNR/SSIM vidéo + éventuellement APSNR/ASDR de la piste audio."""

    psnr: float | None
    ssim: float | None
    psnr_ok: bool
    ssim_ok: bool
    audio: AudioQualityResult | None
    conform: bool
    note: str = ""

    def summary(self) -> str:
        base = "Vidéo non mesurée" if self.psnr is None or self.ssim is None else (
            f"PSNR {self.psnr:.2f} dB ; SSIM {self.ssim:.4f}"
        )
        if self.audio is not None:
            base += f" ; {self.audio.summary()}"
        return f"{base} ; {'conforme' if self.conform else 'non conforme'}"


def _frame_rate(value: str | None) -> int:
    """Fréquence entière approximative, utilisée uniquement pour aligner les frames."""
    try:
        numerator, denominator = (int(part) for part in (value or "30/1").split("/"))
        fps = numerator / denominator if denominator else 0
    except (ValueError, ZeroDivisionError):
        fps = 0
    return int(min(max(round(fps), 1), 120)) or 30


def _video_metrics(original, encoded) -> tuple[float | None, float | None]:
    """PSNR et SSIM en un seul passage de décodage (beaucoup plus rapide).

    Les vidéos de téléphone sont souvent en cadence variable (par ex.
    44235000/1476511 fps) avec des timebases différentes entre l'original et
    l'encodage. Aligner par horodatage décale les images et donne un PSNR
    très inférieur à la réalité. On aligne donc les frames par index : les
    deux flux sont réécrits en cadence fixe avec setpts=N/(fps*TB).
    """
    streams = ffmpeg_tools.probe(original).get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    fps = _frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate"))
    normalize = f"setpts=N/({fps}*TB),fps={fps},format=yuv420p"
    graph = (
        f"[0:v]{normalize},split=2[a1][a2];"
        f"[1:v]{normalize},split=2[b1][b2];"
        f"[a1][b1]psnr[p];[a2][b2]ssim[s]"
    )
    stderr = ffmpeg_tools.run_stderr(
        [
            "ffmpeg", "-hide_banner", "-v", "info",
            "-i", str(original), "-i", str(encoded),
            "-filter_complex", graph,
            "-map", "[p]", "-f", "null", "-",
            "-map", "[s]", "-f", "null", "-",
        ]
    )
    values: dict[str, float | None] = {"psnr": None, "ssim": None}
    keys = {"psnr": "average", "ssim": "All"}
    for line in stderr.splitlines():
        for name, key in keys.items():
            if f"Parsed_{name}_" not in line or values[name] is not None:
                continue
            match = re.search(rf"\b{key}:\s*([^\s]+)", line)
            if match:
                try:
                    values[name] = float(match.group(1).rstrip(")"))
                except ValueError:
                    pass
    return values["psnr"], values["ssim"]


def _has_audio(path) -> bool:
    data = ffmpeg_tools.probe(path)
    return any(stream.get("codec_type") == "audio" for stream in data.get("streams", []))


def compare_video(original_path, encoded_path, *, sample_rate=None, channels=None) -> VideoQualityResult:
    """Mesure PSNR/SSIM après décodage, ainsi que l'audio si la vidéo en contient."""
    try:
        psnr, ssim = _video_metrics(original_path, encoded_path)
    except ffmpeg_tools.FFmpegError as error:
        return VideoQualityResult(None, None, False, False, None, False, f"comparaison impossible : {error}")

    psnr_ok = psnr is not None and psnr >= PSNR_MIN
    ssim_ok = ssim is not None and ssim >= SSIM_MIN
    if not _has_audio(original_path):
        return VideoQualityResult(psnr, ssim, psnr_ok, ssim_ok, None, psnr_ok and ssim_ok)

    try:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            reference_wav = directory / "reference.wav"
            encoded_wav = directory / "encoded.wav"
            for source, destination in (
                (original_path, reference_wav),
                (encoded_path, encoded_wav),
            ):
                ffmpeg_tools.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-i", str(source), "-vn",
                        "-ar", str(sample_rate or 48000), "-ac", str(channels or 2),
                        str(destination),
                    ]
                )
            audio = compare_audio(reference_wav, encoded_wav)
    except (ffmpeg_tools.FFmpegError, ValueError, wave.Error) as error:
        return VideoQualityResult(psnr, ssim, psnr_ok, ssim_ok, None, False, f"audio non mesuré : {error}")

    return VideoQualityResult(
        psnr, ssim, psnr_ok, ssim_ok, audio, psnr_ok and ssim_ok and audio.measured
    )
