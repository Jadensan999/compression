"""Appels FFmpeg/ffprobe et vérification de la disponibilité des outils."""

from __future__ import annotations

import json
import shutil
import subprocess
from functools import lru_cache


class FFmpegError(RuntimeError):
    """Un outil externe est absent ou a terminé avec une erreur."""


def tool_available(name: str) -> bool:
    return shutil.which(name) is not None


def run(cmd: list[str]) -> str:
    """Exécute une commande et renvoie sa sortie texte."""
    try:
        process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError as error:
        raise FFmpegError(f"Outil introuvable : {cmd[0]}") from error
    if process.returncode != 0:
        raise FFmpegError(f"{cmd[0]} a échoué : {process.stderr.strip()[-800:]}")
    return process.stdout


def run_stderr(cmd: list[str]) -> str:
    """Exécute une commande et renvoie sa sortie d'erreur (statistiques des filtres)."""
    try:
        process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError as error:
        raise FFmpegError(f"Outil introuvable : {cmd[0]}") from error
    if process.returncode != 0:
        raise FFmpegError(f"{cmd[0]} a échoué : {process.stderr.strip()[-800:]}")
    return process.stderr


def run_raw(cmd: list[str]) -> bytes:
    """Exécute une commande et renvoie sa sortie binaire (flux compressés)."""
    try:
        process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as error:
        raise FFmpegError(f"Outil introuvable : {cmd[0]}") from error
    if process.returncode != 0:
        raise FFmpegError(f"{cmd[0]} a échoué : {process.stderr.decode(errors='replace').strip()[-800:]}")
    return process.stdout


def probe(path) -> dict:
    """Informations techniques d'un média via ffprobe."""
    output = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    return json.loads(output)


@lru_cache(maxsize=None)
def _names(option: str) -> frozenset[str]:
    output = run(["ffmpeg", "-hide_banner", option])
    names = set()
    for line in output.splitlines():
        if not line.startswith(" "):
            continue
        parts = line.split(None, 2)
        if len(parts) >= 2:
            names.add(parts[1])
    return frozenset(names)


def encoder_available(name: str) -> bool:
    return name in _names("-encoders")


def decoder_available(name: str) -> bool:
    return name in _names("-decoders")


def codec_available(name: str) -> bool:
    return encoder_available(name) and decoder_available(name)
