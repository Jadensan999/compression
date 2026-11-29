"""Sélection automatique du codec et vérification après compression/décompression."""

from __future__ import annotations

import filecmp
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable

from app import codecs
from app.bin_container import extract_container, read_header
from app.compress_audio import compress_audio, decompress_audio
from app.compress_image import compress_image, decompress_image
from app.compress_video import compress_video, decompress_video
from app.lossless import compress_lossless, decompress_lossless
from app.media import detect_media
from app.metrics import compare_audio, compare_images, compare_video
from app.results import CompressionResult

Progress = Callable[[float, str], None]
TARGET_REDUCTION = 70.0

_LOSSLESS = ("7z", "xz", "brotli", "bzip2", "lz4")
_IMAGE_LOSSY = ("avif", "jpegxl", "png8", "djvu")
_AUDIO_LOSSY = ("opus", "wma", "ac3", "dts")
_VIDEO_LOSSY = ("hevc", "vp8")  # VP9 volontairement écarté : beaucoup trop lent sur 1080p


def _available(ids: tuple[str, ...], media_type: str) -> list[str]:
    available = {method.id for method in codecs.available_methods(media_type)}
    return [codec for codec in ids if codec in available]


def _reduction(original: int, compressed: int) -> float:
    return (1.0 - compressed / original) * 100.0 if original else 0.0


def _with_target(result: CompressionResult, target: float, note: str = "") -> CompressionResult:
    reduction_ok = result.reduction_percent >= target
    extra = note.strip()
    if not reduction_ok:
        extra = (extra + " " if extra else "") + (
            f"Objectif {target:.0f} % non atteint ({result.reduction_percent:.1f} %)."
        )
    merged = (result.note + " " if result.note else "") + extra
    return CompressionResult(
        container=result.container,
        codec=result.codec,
        params=result.params,
        original_size=result.original_size,
        compressed_size=result.compressed_size,
        container_size=result.container_size,
        reduction_percent=result.reduction_percent,
        elapsed_seconds=result.elapsed_seconds,
        quality=result.quality,
        conform=result.conform and reduction_ok,
        reduction_ok=reduction_ok,
        target_reduction_percent=target,
        note=merged.strip(),
    )


def _quality_ok(result: CompressionResult) -> bool:
    """Qualité mesurée conforme, indépendamment de l'objectif de réduction."""
    quality = result.quality
    if quality is None:
        return result.conform
    if hasattr(quality, "conform"):
        return bool(quality.conform)
    if hasattr(quality, "measured"):
        return bool(quality.measured)
    return bool(result.conform)


def _quality_score(result: CompressionResult) -> float:
    quality = result.quality
    if quality is None:
        return result.reduction_percent
    if hasattr(quality, "ssim"):
        return float(quality.ssim or 0.0)
    if hasattr(quality, "asdr_db"):
        return float(quality.asdr_db or float("-inf"))
    return result.reduction_percent


def _pick_best(results: list[CompressionResult], target: float) -> CompressionResult:
    # Priorité : qualité conforme + objectif atteint, puis qualité conforme,
    # puis (si rien n'est conforme) la meilleure qualité mesurée.
    # Surtout : ne jamais choisir le fichier le plus petit quand il est non conforme.
    conforming = [r for r in results if _quality_ok(r) and r.reduction_percent >= target]
    if conforming:
        return min(conforming, key=lambda r: r.compressed_size)
    quality_ok = [r for r in results if _quality_ok(r)]
    if quality_ok:
        return min(quality_ok, key=lambda r: r.compressed_size)
    return max(results, key=_quality_score)


def _cleanup_losers(results: list[CompressionResult], winner: CompressionResult) -> None:
    for result in results:
        if result.container == winner.container:
            continue
        try:
            Path(result.container).unlink(missing_ok=True)
        except OSError:
            pass


def _verify_lossless(bin_path: Path, original: Path) -> tuple[bool, str]:
    header = read_header(bin_path)
    with tempfile.TemporaryDirectory() as temporary:
        restored = Path(temporary) / f"restored{header['original_extension']}"
        if header["media_type"] == "image":
            decompress_image(bin_path, restored)
        elif header["media_type"] == "audio":
            decompress_audio(bin_path, restored)
        elif header["media_type"] == "video":
            decompress_video(bin_path, restored)
        else:
            decompress_lossless(bin_path, restored)
        same = filecmp.cmp(original, restored, shallow=False)
    return same, "Octets identiques après décompression." if same else "Les octets restaurés diffèrent."


def _verify_lossy(bin_path: Path, original: Path) -> tuple[bool, str, object | None]:
    header = read_header(bin_path)
    with tempfile.TemporaryDirectory() as temporary:
        restored = Path(temporary) / f"restored{header['original_extension']}"
        if header["media_type"] == "image":
            decompress_image(bin_path, restored)
            quality = compare_images(original, restored)
            ok = quality.conform
        elif header["media_type"] == "audio":
            decompress_audio(bin_path, restored)
            ref = Path(temporary) / "ref.wav"
            dec = Path(temporary) / "dec.wav"
            from app.compress_audio import _decode_to_wav

            rate = header["metadata"].get("sample_rate") or 48000
            channels = header["metadata"].get("channels") or 1
            _decode_to_wav(original, ref, rate, channels)
            _decode_to_wav(restored, dec, rate, channels)
            quality = compare_audio(ref, dec)
            ok = quality.measured
        elif header["media_type"] == "video":
            decompress_video(bin_path, restored)
            quality = compare_video(
                original,
                restored,
                sample_rate=header["metadata"].get("sample_rate"),
                channels=header["metadata"].get("channels"),
            )
            ok = quality.conform
        else:
            decompress_lossless(bin_path, restored)
            same = filecmp.cmp(original, restored, shallow=False)
            return same, "Octets identiques." if same else "Octets différents.", None
    return ok, quality.summary(), quality


def verify_bin(bin_path: str | Path, original_path: str | Path | None = None) -> dict:
    """Décompresse un .bin et vérifie son intégrité/conformité."""
    bin_path = Path(bin_path)
    header = read_header(bin_path)
    result: dict[str, object] = {
        "header": header,
        "ok": False,
        "message": "",
        "quality": None,
        "restored_path": None,
    }
    original = Path(original_path) if original_path else None

    if original is None:
        # Sans original : on vérifie au moins que la décompression et le checksum passent.
        with tempfile.TemporaryDirectory() as temporary:
            restored = Path(temporary) / f"restored{header['original_extension']}"
            if header["media_type"] == "image":
                decompress_image(bin_path, restored)
            elif header["media_type"] == "audio":
                decompress_audio(bin_path, restored)
            elif header["media_type"] == "video":
                decompress_video(bin_path, restored)
            else:
                decompress_lossless(bin_path, restored)
            result["ok"] = restored.exists() and restored.stat().st_size > 0
            result["message"] = "Décompression réussie (checksum OK)." if result["ok"] else "Fichier restauré vide."
        return result

    if header["lossy"]:
        ok, message, quality = _verify_lossy(bin_path, original)
    else:
        ok, message = _verify_lossless(bin_path, original)
        quality = None
    result["ok"] = ok
    result["message"] = message
    result["quality"] = quality
    return result


def _auto_lossless(info, output_bin: Path, target: float, progress: Progress | None) -> CompressionResult:
    candidates = _available(_LOSSLESS, info.media_type)
    if not candidates:
        raise ValueError("Aucun algorithme sans perte disponible.")
    results: list[CompressionResult] = []
    for index, codec in enumerate(candidates):
        def report(fraction: float, message: str, i=index, c=codec) -> None:
            if progress:
                progress((i + fraction) / len(candidates), message)

        destination = output_bin.with_name(f"{output_bin.stem}_{codec}.bin")
        result = compress_lossless(info.path, destination, codec, progress=report)
        results.append(_with_target(result, target))
    if not results:
        raise ValueError("Aucun codec n'a pu compresser ce fichier.")
    winner = _pick_best(results, target)
    final_path = output_bin.with_suffix(".bin")
    if winner.container != final_path:
        shutil.move(str(winner.container), str(final_path))
        winner = CompressionResult(
            container=final_path,
            codec=winner.codec,
            params=winner.params,
            original_size=winner.original_size,
            compressed_size=winner.compressed_size,
            container_size=final_path.stat().st_size,
            reduction_percent=winner.reduction_percent,
            elapsed_seconds=winner.elapsed_seconds,
            quality=winner.quality,
            conform=winner.conform,
            reduction_ok=winner.reduction_ok,
            target_reduction_percent=winner.target_reduction_percent,
            note=winner.note,
        )
    _cleanup_losers(results, winner)
    return winner


def _auto_image(info, output_bin: Path, target: float, progress: Progress | None) -> CompressionResult:
    candidates = _available(_IMAGE_LOSSY, info.media_type)
    if not candidates:
        raise ValueError("Aucun codec image disponible.")
    ladders = {
        "avif": [80, 60, 45, 30, 20, 10],
        "jpegxl": [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0],
        "png8": [256, 128, 64, 32],
        "djvu": [85, 70, 55, 40, 30],
    }
    results: list[CompressionResult] = []
    for index, codec in enumerate(candidates):
        ladder = ladders.get(codec, [None])
        attempts: list[CompressionResult] = []
        for q_index, quality in enumerate(ladder):
            def report(fraction: float, message: str, i=index, qi=q_index, c=codec) -> None:
                if progress:
                    base = (i + qi / len(ladder)) / len(candidates)
                    progress(base + fraction / (len(candidates) * len(ladder)), message)

            destination = output_bin.with_name(f"{output_bin.stem}_{codec}_{q_index}.bin")
            try:
                result = compress_image(info.path, destination, codec, quality=quality, max_attempts=1, progress=report)
            except Exception as error:
                # Un codec qui échoue (format d'entrée non géré, outil absent…)
                # ne doit pas empêcher les autres d'être essayés.
                destination.unlink(missing_ok=True)
                if progress is not None:
                    progress(0.0, f"{codec} ignoré : {str(error)[:160]}")
                continue
            candidate = _with_target(result, target)
            attempts.append(candidate)
            if candidate.reduction_ok and candidate.quality and candidate.quality.conform:
                break
        if attempts:
            chosen = _pick_best(attempts, target)
            results.append(chosen)
            for attempt in attempts:
                if attempt.container != chosen.container:
                    attempt.container.unlink(missing_ok=True)
    if not results:
        raise ValueError("Aucun codec n'a pu compresser ce fichier.")
    winner = _pick_best(results, target)
    final_path = output_bin.with_suffix(".bin")
    if winner.container != final_path:
        shutil.move(str(winner.container), str(final_path))
        winner = CompressionResult(
            container=final_path, codec=winner.codec, params=winner.params,
            original_size=winner.original_size, compressed_size=winner.compressed_size,
            container_size=final_path.stat().st_size, reduction_percent=winner.reduction_percent,
            elapsed_seconds=winner.elapsed_seconds, quality=winner.quality,
            conform=winner.conform, reduction_ok=winner.reduction_ok,
            target_reduction_percent=winner.target_reduction_percent, note=winner.note,
        )
    _cleanup_losers(results, winner)
    return winner


def _auto_audio(info, output_bin: Path, target: float, progress: Progress | None) -> CompressionResult:
    candidates = _available(_AUDIO_LOSSY, info.media_type)
    if not candidates:
        raise ValueError("Aucun codec audio disponible.")
    ladders = {
        "opus": [64, 48, 32, 24, 16],
        "wma": [64, 48, 32, 24],
        "ac3": [128, 96, 64, 48],
        "dts": [256, 192, 128],
    }
    results: list[CompressionResult] = []
    for index, codec in enumerate(candidates):
        ladder = ladders.get(codec, [64])
        attempts: list[CompressionResult] = []
        for q_index, bitrate in enumerate(ladder):
            def report(fraction: float, message: str, i=index, qi=q_index) -> None:
                if progress:
                    base = (i + qi / len(ladder)) / len(candidates)
                    progress(base + fraction / (len(candidates) * len(ladder)), message)

            destination = output_bin.with_name(f"{output_bin.stem}_{codec}_{q_index}.bin")
            try:
                result = compress_audio(info.path, destination, codec, bitrate=bitrate, max_attempts=1, progress=report)
            except Exception as error:
                destination.unlink(missing_ok=True)
                if progress is not None:
                    progress(0.0, f"{codec} ignoré : {str(error)[:160]}")
                continue
            candidate = _with_target(result, target)
            attempts.append(candidate)
            if candidate.reduction_ok and candidate.conform:
                break
        if attempts:
            chosen = _pick_best(attempts, target)
            results.append(chosen)
            for attempt in attempts:
                if attempt.container != chosen.container:
                    attempt.container.unlink(missing_ok=True)
    if not results:
        raise ValueError("Aucun codec n'a pu compresser ce fichier.")
    winner = _pick_best(results, target)
    final_path = output_bin.with_suffix(".bin")
    if winner.container != final_path:
        shutil.move(str(winner.container), str(final_path))
        winner = CompressionResult(
            container=final_path, codec=winner.codec, params=winner.params,
            original_size=winner.original_size, compressed_size=winner.compressed_size,
            container_size=final_path.stat().st_size, reduction_percent=winner.reduction_percent,
            elapsed_seconds=winner.elapsed_seconds, quality=winner.quality,
            conform=winner.conform, reduction_ok=winner.reduction_ok,
            target_reduction_percent=winner.target_reduction_percent, note=winner.note,
        )
    _cleanup_losers(results, winner)
    return winner


def _auto_video(info, output_bin: Path, target: float, progress: Progress | None) -> CompressionResult:
    candidates = _available(_VIDEO_LOSSY, info.media_type)
    if not candidates:
        raise ValueError("Aucun codec vidéo disponible.")
    if "hevc" in candidates:
        # Un seul codec : tester VP8/VP9 en plus rendait le 1080p interminable.
        candidates = ["hevc"]
    # Deux essais maximum par codec : le premier conforme suffit. Des échelles
    # plus longues rendaient la compression de vidéos 1080p interminable.
    ladders = {
        "hevc": [26, 22],  # CRF 26 + preset faster : rapport qualité/temps mesuré le meilleur
        "vp9": [32, 28],
        "vp8": [32, 28],
    }
    results: list[CompressionResult] = []
    for index, codec in enumerate(candidates):
        ladder = ladders.get(codec, [32])
        attempts: list[CompressionResult] = []
        for q_index, crf in enumerate(ladder):
            def report(fraction: float, message: str, i=index, qi=q_index) -> None:
                if progress:
                    base = (i + qi / len(ladder)) / len(candidates)
                    progress(base + fraction / (len(candidates) * len(ladder)), message)

            destination = output_bin.with_name(f"{output_bin.stem}_{codec}_{q_index}.bin")
            try:
                result = compress_video(info.path, destination, codec, crf=crf, max_attempts=1, progress=report)
            except Exception as error:
                destination.unlink(missing_ok=True)
                if progress is not None:
                    progress(0.0, f"{codec} ignoré : {str(error)[:160]}")
                continue
            candidate = _with_target(result, target)
            attempts.append(candidate)
            # La qualité est prioritaire : si elle est conforme, inutile de
            # réessayer avec une qualité plus élevée (fichier plus gros).
            if candidate.quality is not None and getattr(candidate.quality, "conform", False):
                break
        if attempts:
            chosen = _pick_best(attempts, target)
            results.append(chosen)
            for attempt in attempts:
                if attempt.container != chosen.container:
                    attempt.container.unlink(missing_ok=True)
    if not results:
        raise ValueError("Aucun codec n'a pu compresser ce fichier.")
    winner = _pick_best(results, target)
    final_path = output_bin.with_suffix(".bin")
    if winner.container != final_path:
        shutil.move(str(winner.container), str(final_path))
        winner = CompressionResult(
            container=final_path, codec=winner.codec, params=winner.params,
            original_size=winner.original_size, compressed_size=winner.compressed_size,
            container_size=final_path.stat().st_size, reduction_percent=winner.reduction_percent,
            elapsed_seconds=winner.elapsed_seconds, quality=winner.quality,
            conform=winner.conform, reduction_ok=winner.reduction_ok,
            target_reduction_percent=winner.target_reduction_percent, note=winner.note,
        )
    _cleanup_losers(results, winner)
    return winner


def auto_compress(
    input_path: str | Path,
    output_bin: str | Path,
    *,
    target_reduction_percent: float = TARGET_REDUCTION,
    progress: Progress | None = None,
) -> CompressionResult:
    """Choisit automatiquement la méthode la plus adaptée.

    Règles :
    - texte/document : sans perte uniquement ;
    - image/vidéo : avec perte uniquement ;
    - audio : avec perte (par défaut) ;
    - objectif de réduction >= 70 % quand c'est atteignable, sinon meilleur résultat mesuré.
    """
    info = detect_media(input_path)
    destination = Path(output_bin)
    if destination.suffix.lower() != ".bin":
        destination = destination.with_suffix(".bin")
    destination.parent.mkdir(parents=True, exist_ok=True)

    if info.media_type == "document":
        result = _auto_lossless(info, destination, target_reduction_percent, progress)
    elif info.media_type == "image":
        result = _auto_image(info, destination, target_reduction_percent, progress)
    elif info.media_type == "audio":
        result = _auto_audio(info, destination, target_reduction_percent, progress)
    elif info.media_type == "video":
        result = _auto_video(info, destination, target_reduction_percent, progress)
    else:
        raise ValueError(f"Type non pris en charge : {info.media_type}")

    # Vérification automatique après écriture du .bin
    verification = verify_bin(result.container, info.path)
    note = result.note
    if verification["ok"]:
        note = (note + " " if note else "") + "Vérification après décompression : OK."
    else:
        note = (note + " " if note else "") + f"Vérification après décompression : ÉCHEC ({verification['message']})."
    return CompressionResult(
        container=result.container,
        codec=result.codec,
        params=result.params,
        original_size=result.original_size,
        compressed_size=result.compressed_size,
        container_size=result.container_size,
        reduction_percent=result.reduction_percent,
        elapsed_seconds=result.elapsed_seconds,
        quality=result.quality or verification["quality"],
        conform=result.conform and bool(verification["ok"]),
        reduction_ok=result.reduction_ok,
        target_reduction_percent=result.target_reduction_percent,
        note=note.strip(),
    )