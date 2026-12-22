# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
"""
The :py:mod:`romanalfaz._indexartifact` module defines the RAIF container: the
on-disk format of the bundled precompiled default index.

A RAIF file bundles everything :py:class:`RomanAlfaz <romanalfaz.engine.RomanAlfaz>`
would otherwise rebuild from the default vocabulary on every cold start: the two
symspellpy dictionaries (encoded-roman and arabic) as ``save_pickle`` blobs, the
roman → arabic reverse mapping, and the min/max roman word lengths. The JSON
header carries the sha256 of the source ``.sym`` vocabulary plus diagnostic
fields, so a stale or tampered artifact is detected before its payload is ever
unpacked.

The module is private (see AGENTS.md): the engine consumes it through
``loadDefaultIndex`` and the build path through ``serializeDefaultIndex``; it
imports nothing from ``engine`` or ``cli``.
"""

# ******************************************************************************
import gzip
import hashlib
import json
import pickle
import struct
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path
from typing import Any, NamedTuple

# ******************************************************************************
MAGIC: bytes = b"RAIF"
FORMAT_VERSION: int = 1
DEFAULT_ARTIFACT_FILENAME: str = "DefaultIndex.raif"

_HEADER_LENGTH_STRUCT = struct.Struct(">I")


# ******************************************************************************
class _IndexArtifact(NamedTuple):
    """Precompiled default index state extracted from a RAIF container.

    Attributes:
        romanBlob (bytes): Pickled encoded-roman symspellpy dictionary.
        arabicBlob (bytes): Pickled arabic symspellpy dictionary.
        reverseMapping (defaultdict[str, set[tuple[str, int]]]): The roman →
            arabic homonym expansion map.
        minRomanWordLength (int | None): Shortest roman word length of the
            source vocabulary.
        maxRomanWordLength (int | None): Longest roman word length of the
            source vocabulary.
    """

    romanBlob: bytes
    arabicBlob: bytes
    reverseMapping: defaultdict[str, set[tuple[str, int]]]
    minRomanWordLength: int | None
    maxRomanWordLength: int | None


# ******************************************************************************
def defaultArtifactPath() -> Path:
    """Resolves the path of the bundled default index artifact.

    The artifact ships inside the package directory, beside
    ``UrduWords5k.sym``, so installed wheels carry it too.

    Returns:
        Path: Location of ``DefaultIndex.raif`` beside this module.
    """
    return Path(__file__).parent / DEFAULT_ARTIFACT_FILENAME


# ******************************************************************************
def readHeader(data: bytes) -> dict[str, Any] | None:
    """Parses the JSON header of a RAIF container.

    Never raises: any structural problem (short input, bad magic, unreadable
    or non-object JSON) yields ``None``, so callers can treat the data as
    "no usable header". Validation of the header's *values* (format version,
    source hash) is ``loadArtifact``'s job, not this function's.

    Args:
        data (bytes): Raw bytes of a RAIF container (or of anything else).

    Returns:
        dict[str, Any] | None: The parsed header dict, or ``None`` when the
        container structure cannot be read.
    """
    try:
        if not data.startswith(MAGIC):
            return None
        headerLength = _HEADER_LENGTH_STRUCT.unpack(
            data[len(MAGIC) : len(MAGIC) + _HEADER_LENGTH_STRUCT.size]
        )[0]
        headerStart = len(MAGIC) + _HEADER_LENGTH_STRUCT.size
        parsed = json.loads(data[headerStart : headerStart + headerLength])
        if not isinstance(parsed, dict):
            return None
        return parsed
    except Exception:
        return None


# ******************************************************************************
def serializeDefaultIndex(
    *,
    symBytes: bytes,
    romanBlob: bytes,
    arabicBlob: bytes,
    reverseMapping: defaultdict[str, set[tuple[str, int]]],
    minRomanWordLength: int | None,
    maxRomanWordLength: int | None,
    wordCount: int,
) -> bytes:
    """Builds the RAIF container bytes for a freshly built default index.

    Container layout: ``MAGIC`` + u32 BE header length + header JSON + the
    ``gzip(pickle(payload))`` body. The header records the sha256 of the
    source vocabulary and the package version; ``format``, ``symSha256`` and
    the hash gate loading, while ``packageVersion`` and ``wordCount`` are
    diagnostic only (spec section 6).

    Args:
        symBytes (bytes): Raw bytes of the source ``.sym`` vocabulary.
        romanBlob (bytes): Pickled encoded-roman symspellpy dictionary.
        arabicBlob (bytes): Pickled arabic symspellpy dictionary.
        reverseMapping (defaultdict[str, set[tuple[str, int]]]): The roman →
            arabic homonym expansion map.
        minRomanWordLength (int | None): Shortest roman word length.
        maxRomanWordLength (int | None): Longest roman word length.
        wordCount (int): Number of vocabulary entries (diagnostic).

    Returns:
        bytes: The complete container, ready to be written to a ``.raif`` file.
    """
    header: dict[str, Any] = {
        "format": FORMAT_VERSION,
        "symSha256": hashlib.sha256(symBytes).hexdigest(),
        "packageVersion": version("romanalfaz"),
        "wordCount": wordCount,
    }
    headerJson = json.dumps(header).encode("utf-8")
    payload: dict[str, Any] = {
        "roman": romanBlob,
        "arabic": arabicBlob,
        "reverse": reverseMapping,
        "minRomanWordLength": minRomanWordLength,
        "maxRomanWordLength": maxRomanWordLength,
    }
    body = gzip.compress(pickle.dumps(payload))
    return (
        MAGIC
        + _HEADER_LENGTH_STRUCT.pack(len(headerJson))
        + headerJson
        + body
    )


# ******************************************************************************
def loadArtifact(artifactPath: Path, symPath: Path) -> _IndexArtifact | None:
    """Loads and validates a RAIF container against the vocabulary it was
    built from.

    Validation order: container structure (via :func:`readHeader`), format
    version, then the source ``.sym`` sha256. Any failure — missing file, bad
    magic, stale hash, corrupt body — returns ``None``; this function never
    raises, because degrading to the rebuild path is the designed failure
    mode (spec section 9).

    Args:
        artifactPath (Path): Location of the ``.raif`` container.
        symPath (Path): The ``.sym`` vocabulary the container must match.

    Returns:
        _IndexArtifact | None: The unpacked index state, or ``None`` when no
        usable artifact exists for ``symPath``.
    """
    try:
        artifactBytes = artifactPath.read_bytes()
        header = readHeader(artifactBytes)
        if header is None or header.get("format") != FORMAT_VERSION:
            return None
        symBytes = symPath.read_bytes()
        if header.get("symSha256") != hashlib.sha256(symBytes).hexdigest():
            return None
        headerLength = _HEADER_LENGTH_STRUCT.unpack(
            artifactBytes[len(MAGIC) : len(MAGIC) + _HEADER_LENGTH_STRUCT.size]
        )[0]
        bodyStart = len(MAGIC) + _HEADER_LENGTH_STRUCT.size + headerLength
        payload = pickle.loads(gzip.decompress(artifactBytes[bodyStart:]))
        if not isinstance(payload, dict):
            return None
        return _IndexArtifact(
            romanBlob=payload["roman"],
            arabicBlob=payload["arabic"],
            reverseMapping=payload["reverse"],
            minRomanWordLength=payload["minRomanWordLength"],
            maxRomanWordLength=payload["maxRomanWordLength"],
        )
    except Exception:
        return None


# ******************************************************************************
def loadDefaultIndex(symPath: Path) -> _IndexArtifact | None:
    """Loads the bundled default artifact for ``symPath``.

    The engine-facing seam: resolves the bundled artifact location and
    delegates to :func:`loadArtifact`.

    Args:
        symPath (Path): The default vocabulary file the artifact must match.

    Returns:
        _IndexArtifact | None: The unpacked state, or ``None`` when no usable
        bundled artifact exists for ``symPath``.
    """
    return loadArtifact(defaultArtifactPath(), symPath)
