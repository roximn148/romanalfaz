# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
import gzip
import hashlib
import json
import pickle
import struct
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import pytest

import romanalfaz
from romanalfaz._indexartifact import (
    DEFAULT_ARTIFACT_FILENAME,
    FORMAT_VERSION,
    MAGIC,
    defaultArtifactPath,
    loadArtifact,
    loadDefaultIndex,
    readHeader,
    serializeDefaultIndex,
)
from romanalfaz.engine import Vocabulary, _getDefaultWordsFilename

_FIXTURE_SYM = b"fixture-sym"


# ******************************************************************************
def _writePair(tmpPath: Path, symBytes: bytes = _FIXTURE_SYM) -> tuple[Path, Path]:
    """Writes the fixture sym file and returns ``(symPath, artifactPath)``.

    The sym file's content only matters as sha256 input: ``loadArtifact`` never
    parses it, so any bytes serve as a valid vocabulary stand-in.
    """
    sym = tmpPath / "fixture.sym"
    sym.write_bytes(symBytes)
    return sym, tmpPath / "fixture.raif"


def _fixturePayload() -> dict:
    """The payload dict fixtures serialize, hand-built independently of the
    serializer's internals."""
    return {
        "roman": pickle.dumps({"KTAB": 10}),
        "arabic": pickle.dumps({"کتاب": 10}),
        "reverse": defaultdict(set, {"KTAB": {("کتاب", 10)}}),
        "minRomanWordLength": 2,
        "maxRomanWordLength": 8,
    }


def _validContainer(symBytes: bytes = _FIXTURE_SYM) -> bytes:
    """A well-formed RAIF container built through the public serializer."""
    return serializeDefaultIndex(
        symBytes=symBytes,
        romanBlob=pickle.dumps({"KTAB": 10}),
        arabicBlob=pickle.dumps({"کتاب": 10}),
        reverseMapping=defaultdict(set, {"KTAB": {("کتاب", 10)}}),
        minRomanWordLength=2,
        maxRomanWordLength=8,
        wordCount=2,
    )


def _headerFor(symBytes: bytes, **overrides: object) -> dict:
    """A valid header dict for ``symBytes``, with test-specific overrides."""
    header: dict = {
        "format": FORMAT_VERSION,
        "symSha256": hashlib.sha256(symBytes).hexdigest(),
        "packageVersion": "0.0.0-test",
        "wordCount": 2,
    }
    header.update(overrides)
    return header


def _rawContainer(headerDict: dict, payloadObject: object) -> bytes:
    """Hand-crafts a container (magic + u32 BE header length + JSON +
    gzip(pickle)) for cases the serializer cannot express."""
    headerJson = json.dumps(headerDict).encode("utf-8")
    return (
        MAGIC
        + struct.pack(">I", len(headerJson))
        + headerJson
        + gzip.compress(pickle.dumps(payloadObject))
    )


def _badMagic(symBytes: bytes) -> bytes:
    data = _validContainer(symBytes)
    return b"XXXX" + data[4:]


def _formatBumped(symBytes: bytes) -> bytes:
    return _rawContainer(
        _headerFor(symBytes, format=FORMAT_VERSION + 1), _fixturePayload()
    )


def _corruptGzip(symBytes: bytes) -> bytes:
    data = _validContainer(symBytes)
    # Flip the trailing gzip CRC/size bytes so the body fails to decompress.
    return data[:-8] + bytes(b ^ 0xFF for b in data[-8:])


def _missingPayloadKey(symBytes: bytes) -> bytes:
    payload = _fixturePayload()
    del payload["roman"]
    return _rawContainer(_headerFor(symBytes), payload)


# ******************************************************************************
class TestIndexArtifactFormat:
    """Round-trip, validation, and determinism of the RAIF container format."""

    def testRoundTripPreservesPayload(self, tmp_path: Path) -> None:
        """Serialized state comes back value-for-value.

        Catches: the serializer or loader dropping, reordering, or altering
        any payload field (blobs, reverse mapping, length stats).
        """
        sym, artifact = _writePair(tmp_path)
        artifact.write_bytes(_validContainer())

        state = loadArtifact(artifact, sym)

        assert state is not None
        assert state.romanBlob == pickle.dumps({"KTAB": 10})
        assert state.arabicBlob == pickle.dumps({"کتاب": 10})
        assert state.reverseMapping == {"KTAB": {("کتاب", 10)}}
        assert state.minRomanWordLength == 2
        assert state.maxRomanWordLength == 8

    def testReadHeaderParsesWellFormedContainer(self) -> None:
        """readHeader exposes the four header fields of a well-formed
        container.

        Catches: header layout drift (length prefix, JSON keys, encoding).
        """
        header = readHeader(_validContainer())

        assert header is not None
        assert header["format"] == FORMAT_VERSION
        assert len(header["symSha256"]) == 64
        int(header["symSha256"], 16)  # must be valid hex, else ValueError
        assert isinstance(header["packageVersion"], str)
        assert header["wordCount"] == 2

    @pytest.mark.parametrize(
        ("buildContainer", "loadSymBytes", "headerExpectation"),
        [
            pytest.param(_badMagic, _FIXTURE_SYM, False, id="badMagic"),
            # The container hashes _FIXTURE_SYM but the sym file holds
            # different bytes: structure parses, validation must reject on
            # the hash mismatch.
            pytest.param(_validContainer, b"a-different-sym", None, id="tamperedHash"),
            pytest.param(_formatBumped, _FIXTURE_SYM, True, id="formatBumped"),
            pytest.param(
                lambda s: _validContainer(s)[:-10], _FIXTURE_SYM, True, id="truncated"
            ),
            pytest.param(
                lambda s: b"not an artifact at all", _FIXTURE_SYM, False, id="garbage"
            ),
            pytest.param(_corruptGzip, _FIXTURE_SYM, True, id="corruptGzip"),
            pytest.param(
                _missingPayloadKey, _FIXTURE_SYM, True, id="missingPayloadKey"
            ),
        ],
    )
    def testValidationMatrixRejects(
        self,
        tmp_path: Path,
        buildContainer: Callable[[bytes], bytes],
        loadSymBytes: bytes,
        headerExpectation: bool | None,
    ) -> None:
        """Every malformed or invalid container degrades to ``None``, never
        an exception.

        Catches: a validation gap letting bad magic, stale hashes, unknown
        format versions, truncation, corrupt gzip, or incomplete payloads
        through (or crashing) instead of returning ``None``.

        ``headerExpectation``: ``False`` = ``readHeader`` must also return
        ``None`` (structure unreadable); ``True`` = the header parses but
        ``loadArtifact`` must still reject; ``None`` = header shape is not
        the point (tampered-hash case).
        """
        sym, artifact = _writePair(tmp_path, loadSymBytes)
        container = buildContainer(_FIXTURE_SYM)
        artifact.write_bytes(container)

        assert loadArtifact(artifact, sym) is None
        if headerExpectation is False:
            assert readHeader(container) is None
        elif headerExpectation is True:
            assert readHeader(container) is not None

    def testDiagnosticHeaderFieldsDoNotGateLoading(self, tmp_path: Path) -> None:
        """packageVersion/wordCount mismatches do not invalidate an artifact
        whose hash and format are valid (spec section 6: diagnostic-only
        fields).

        Catches: validation accidentally gating on the diagnostic fields — a
        package-version bump would then needlessly force full rebuilds.
        """
        sym, artifact = _writePair(tmp_path)
        artifact.write_bytes(
            _rawContainer(
                _headerFor(_FIXTURE_SYM, packageVersion="0.0.0-test", wordCount=999),
                _fixturePayload(),
            )
        )

        state = loadArtifact(artifact, sym)

        assert state is not None
        assert state.romanBlob == pickle.dumps({"KTAB": 10})

    def testRepeatedLoadsAreDeterministic(self, tmp_path: Path) -> None:
        """Two consecutive loads of the same container produce equal state.

        Catches: shared mutable state leaking between loads (e.g. one call
        mutating the payload it just deserialized).
        """
        sym, artifact = _writePair(tmp_path)
        artifact.write_bytes(_validContainer())

        first = loadArtifact(artifact, sym)
        second = loadArtifact(artifact, sym)

        assert first is not None
        assert first == second


# ******************************************************************************
class TestDefaultArtifactAccess:
    """The module's bundled-path seams: where the artifact lives and how the
    engine-facing loader reaches it."""

    def testDefaultArtifactPathSitsInsideThePackage(self) -> None:
        """The default artifact resolves beside the package source.

        Catches: the artifact location drifting outside the package
        directory, which would keep it out of built wheels.
        """
        assert defaultArtifactPath() == (
            Path(romanalfaz.__file__).parent / DEFAULT_ARTIFACT_FILENAME
        )

    def testLoadDefaultIndexReadsFromDefaultArtifactPath(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """loadDefaultIndex delegates to the bundled artifact location.

        Catches: wiring mistakes in the delegation (wrong path, swapped
        arguments) that the format tests cannot see.
        """
        sym, artifact = _writePair(tmp_path)
        artifact.write_bytes(_validContainer())
        monkeypatch.setattr(
            "romanalfaz._indexartifact.defaultArtifactPath", lambda: artifact
        )

        state = loadDefaultIndex(sym)

        assert state is not None
        assert state.romanBlob == pickle.dumps({"KTAB": 10})


# ******************************************************************************
class TestBundledArtifact:
    """The bundled DefaultIndex.raif stays in sync with the bundled vocabulary."""

    def testBundledArtifactMatchesBundledSym(self) -> None:
        """The bundled artifact's header hashes the bundled .sym file.

        Catches: editing UrduWords5k.sym without regenerating the artifact —
        a stale index would then be rejected at runtime, silently losing the
        cold-start fast path. Header-only parse keeps this test fast.
        """
        symBytes = Path(_getDefaultWordsFilename()).read_bytes()
        header = readHeader(defaultArtifactPath().read_bytes())

        assert header is not None
        assert header["format"] == FORMAT_VERSION
        assert header["symSha256"] == hashlib.sha256(symBytes).hexdigest()

    def testBundledArtifactWordCountMatchesVocabulary(self) -> None:
        """The artifact's diagnostic word count matches the bundled vocabulary.

        Catches: regeneration from a truncated or partial vocabulary file.
        """
        vocab = Vocabulary.load(_getDefaultWordsFilename())
        header = readHeader(defaultArtifactPath().read_bytes())

        assert header is not None
        assert header["wordCount"] == len(vocab.counter)
