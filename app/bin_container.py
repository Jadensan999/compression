"""Conteneur binaire propriétaire ``.bin`` pour les médias compressés.

Format (version 1) :
    [ MAGIC (6 octets) | VERSION (1 octet) | TAILLE_EN-TETE (uint32 little-endian) ]
    [ EN-TETE JSON UTF-8 (TAILLE_EN-TETE octets) ]
    [ DONNEES COMPRESSEES (payload_size octets) ]
    [ SHA-256 (32 octets) de (EN-TETE JSON + DONNEES COMPRESSEES) ]

L'en-tête JSON conserve le type de média, l'extension d'origine, le codec,
le caractère avec/sans perte, les paramètres, les métadonnées, la taille
originale et la taille de la charge utile. Aucune information de session
n'est nécessaire pour relire un conteneur.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import struct
from pathlib import Path
from typing import Any, Mapping

MAGIC = b"MEDBIN"
VERSION = 1

_CHECKSUM_SIZE = hashlib.sha256().digest_size
_CHUNK_SIZE = 1024 * 1024
_HEADER_PREFIX = struct.Struct("<6sBI")  # magic, version, longueur de l'en-tête
_REQUIRED_FIELDS = (
    "media_type",
    "original_extension",
    "codec",
    "lossy",
    "params",
    "metadata",
    "original_size",
    "payload_size",
)
_MEDIA_TYPES = ("image", "audio", "video", "document")


class BinContainerError(ValueError):
    """Conteneur invalide, corrompu ou incomplet."""


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise BinContainerError(message)


def _validate_header(header: Any) -> None:
    _check(isinstance(header, dict), "En-tête JSON invalide.")
    for field in _REQUIRED_FIELDS:
        _check(field in header, f"Champ d'en-tête manquant : {field}")
    _check(header["media_type"] in _MEDIA_TYPES, "Type de média inconnu.")
    _check(
        isinstance(header["original_extension"], str)
        and header["original_extension"].startswith(".")
        and "\x00" not in header["original_extension"],
        "Extension d'origine invalide.",
    )
    _check(isinstance(header["codec"], str) and bool(header["codec"]), "Codec invalide.")
    _check(type(header["lossy"]) is bool, "Indicateur 'lossy' invalide.")
    _check(isinstance(header["params"], dict), "Paramètres invalides.")
    _check(isinstance(header["metadata"], dict), "Métadonnées invalides.")
    for field in ("original_size", "payload_size"):
        _check(type(header[field]) is int and header[field] >= 0, f"{field} invalide.")


def _encode_header(header: Mapping[str, Any]) -> bytes:
    return json.dumps(
        dict(header), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def write_container(
    container_path: str | os.PathLike[str],
    *,
    media_type: str,
    original_extension: str,
    codec: str,
    lossy: bool,
    params: Mapping[str, Any],
    metadata: Mapping[str, Any],
    original_size: int,
    payload: bytes | bytearray | str | os.PathLike[str],
) -> Path:
    """Écrit un conteneur .bin. ``payload`` peut être des octets ou un chemin."""
    if isinstance(payload, (bytes, bytearray)):
        payload_source = None
        payload_size = len(payload)
        payload_bytes = bytes(payload)
    elif isinstance(payload, (str, os.PathLike)):
        payload_source = Path(payload)
        payload_size = payload_source.stat().st_size
        payload_bytes = None
    else:
        raise TypeError("payload doit être des octets ou un chemin de fichier.")

    header = {
        "media_type": media_type,
        "original_extension": original_extension,
        "codec": codec,
        "lossy": lossy,
        "params": dict(params),
        "metadata": dict(metadata),
        "original_size": original_size,
        "payload_size": payload_size,
    }
    _validate_header(header)
    header_json = _encode_header(header)

    digest = hashlib.sha256()
    digest.update(header_json)
    destination = Path(container_path)

    with destination.open("wb") as out:
        out.write(_HEADER_PREFIX.pack(MAGIC, VERSION, len(header_json)))
        out.write(header_json)
        if payload_bytes is not None:
            out.write(payload_bytes)
            digest.update(payload_bytes)
        else:
            with payload_source.open("rb") as source:
                copied = 0
                while chunk := source.read(_CHUNK_SIZE):
                    out.write(chunk)
                    digest.update(chunk)
                    copied += len(chunk)
            _check(copied == payload_size, "La taille de la charge utile a changé pendant l'écriture.")
        out.write(digest.digest())
    return destination


def _open_and_parse(
    container_path: str | os.PathLike[str],
) -> tuple[Any, dict[str, Any], bytes]:
    source = Path(container_path).open("rb")
    try:
        prefix = source.read(_HEADER_PREFIX.size)
        _check(len(prefix) == _HEADER_PREFIX.size, "Conteneur trop court.")
        magic, version, header_size = _HEADER_PREFIX.unpack(prefix)
        _check(magic == MAGIC, "Signature du conteneur invalide.")
        _check(version == VERSION, f"Version du conteneur non prise en charge : {version}.")

        header_json = source.read(header_size)
        _check(len(header_json) == header_size, "En-tête tronqué.")
        try:
            header = json.loads(header_json.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise BinContainerError("En-tête JSON illisible.") from error
        _validate_header(header)
        return source, header, header_json
    except Exception:
        source.close()
        raise


def read_header(container_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Lit l'en-tête sans vérifier l'intégrité des données compressées."""
    source, header, _ = _open_and_parse(container_path)
    with source:
        return header


def extract_container(
    container_path: str | os.PathLike[str], output_path: str | os.PathLike[str]
) -> dict[str, Any]:
    """Vérifie le conteneur et écrit la charge utile dans ``output_path``.

    Lève ``BinContainerError`` si l'en-tête ou les données sont corrompus.
    En cas d'échec, le fichier de sortie partiel est supprimé.
    """
    source, header, header_json = _open_and_parse(container_path)
    with source:
        total_size = os.fstat(source.fileno()).st_size
        remaining = total_size - source.tell()
        _check(remaining >= _CHECKSUM_SIZE, "Checksum absent ou tronqué.")
        payload_size = header["payload_size"]
        _check(
            remaining - _CHECKSUM_SIZE == payload_size,
            "Taille de la charge utile incohérente avec l'en-tête.",
        )

        digest = hashlib.sha256()
        digest.update(header_json)
        output = Path(output_path)
        try:
            with output.open("wb") as destination:
                left = payload_size
                while left:
                    chunk = source.read(min(_CHUNK_SIZE, left))
                    _check(bool(chunk), "Données compressées tronquées.")
                    destination.write(chunk)
                    digest.update(chunk)
                    left -= len(chunk)
            stored_checksum = source.read(_CHECKSUM_SIZE)
            _check(len(stored_checksum) == _CHECKSUM_SIZE, "Checksum tronqué.")
            _check(
                hmac.compare_digest(digest.digest(), stored_checksum),
                "Checksum invalide : conteneur corrompu.",
            )
        except Exception:
            output.unlink(missing_ok=True)
            raise
    return header
