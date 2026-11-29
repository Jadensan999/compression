"""Résultats de compression partagés entre les modules image/audio/vidéo/texte."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CompressionResult:
    container: Path
    codec: str
    params: dict[str, Any]
    original_size: int
    compressed_size: int  # taille de la charge utile, avant ajout de l'en-tête
    container_size: int
    reduction_percent: float
    elapsed_seconds: float
    quality: Any | None = None
    conform: bool = True
    reduction_ok: bool | None = None
    target_reduction_percent: float | None = None
    note: str = ""
