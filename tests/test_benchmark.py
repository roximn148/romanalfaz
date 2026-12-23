# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
import json
import os
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import resources as importlibResources
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from romanalfaz.algorithm import tafseerUrduAr2Rm, tafseerUrduRm2Rm
from romanalfaz.engine import RomanAlfaz, Vocabulary
from romanalfaz.urduspell import normalize

# ******************************************************************************
BENCHMARKS_ENABLED = (
    os.environ.get("ROMANALFAZ_BENCHMARK", "").strip().lower() in {"1", "true", "yes"}
)
"""Whether the benchmark suite is enabled through the ``ROMANALFAZ_BENCHMARK``
environment variable (``1``, ``true``, or ``yes``)."""

pytestmark = pytest.mark.skipif(
    not BENCHMARKS_ENABLED,
    reason="set ROMANALFAZ_BENCHMARK=1 to run the benchmarks (pass -s for timings)",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
"""The repository root, resolved from this test file's location."""

BENCHMARK_RECORD_PATH = Path(__file__).resolve().parent / "benchmark_history.json"
"""The committed record file holding the per-commit runtime numbers, kept next
to this test file."""

SYM_FILE_PATH = importlibResources.files("romanalfaz") / "UrduWords5k.sym"
"""The bundled vocabulary file, resolved through the package resources."""

SAMPLE_WORD_COUNT = 500
"""How many bundled arabic dictionary words feed the kernel throughput tests."""

SUGGEST_CORPUS: list[str] = [
    "kitab",
    "kya",
    "haal",
    "he",
    "shukriya",
    "python",
    "mehnat",
    "zindagi",
    "dil",
    "roshni",
    "salām",
    "ulloo",
    "bhai",
    "hai",
    "bukhar",
    "alag",
    "khalq",
    "shohrat",
    "bad",
    "accha",
    "namaste",
]
"""The fixed roman-script query corpus for the suggest benchmarks: short common
words, longer words, and inputs the dictionary may not cover. Fixed so runs are
comparable across machines and revisions."""

SEGMENTATION_PHRASE = "میںنےکھایاکتابپڑھی"
"""A run-together arabic-script phrase for the short segmentation benchmark."""

LONG_SEGMENTATION_PHRASE = (SEGMENTATION_PHRASE + " ") * 20
"""The short phrase repeated with separators, for the long-text case."""

LOAD_REPEATS = 3
"""Timed runs of the vocabulary load benchmark."""

KERNEL_REPEATS = 5
"""Timed passes of the per-word kernel benchmarks (normalize, romanization)."""

PERMUTATION_REPEATS = 50
"""Timed runs per corpus word in the rm2rm permutation benchmark."""

SUGGEST_REPEATS = 100
"""Timed runs per corpus word in the suggest benchmarks, per distance."""

STAGE_REPEATS = 100
"""Timed runs of the suggest stage-breakdown benchmark."""

SEGMENTATION_REPEATS = 20
"""Timed runs of the short segmentation benchmark."""

LONG_SEGMENTATION_REPEATS = 5
"""Timed runs of the long segmentation benchmark."""

HASWORD_SAMPLE_COUNT = 200
"""How many dictionary words feed the hasWord benchmark."""

HASWORD_REPEATS = 20
"""Timed runs per word in the hasWord benchmark."""

SYNTHETIC_BASE_WORD_COUNT = 100_000
"""Words in the synthetic 100k base for the mutation-cost benchmark."""

CUSTOM_VOCAB_WORD_COUNT = 100
"""Words in the small custom vocabulary whose mutations are timed."""

CUSTOM_MUTATION_OPS = 50
"""Timed add+remove cycles in the mutation benchmark."""

VARIANT_REPEATS = range(1, 21)
"""Suffix-repeat lengths of the verified synthetic-base variant generator."""


# ******************************************************************************
class Measurement(NamedTuple):
    """Repeated-run timing statistics for one timed operation, in seconds."""

    mean: float
    """(float): Arithmetic mean of the per-run durations."""
    best: float
    """(float): Shortest per-run duration."""
    worst: float
    """(float): Longest per-run duration."""
    repeats: int
    """(int): Number of timed runs behind the statistics."""


class BenchmarkSnapshot(NamedTuple):
    """The default engine, its cold-init timing, and the kernel sample words."""

    engine: RomanAlfaz
    """(RomanAlfaz): The engine built by the timed cold init."""
    initDuration: float
    """(float): Seconds the cold init took."""
    sampleWords: list[str]
    """(list[str]): Bundled arabic dictionary words used as kernel inputs."""


def _formatDuration(seconds: float) -> str:
    """Formats a duration with the unit that keeps the number readable.

    Args:
        seconds (float): The duration in seconds.

    Returns:
        str: The duration in ``s``, ``ms``, or ``µs`` — the largest unit whose
        0.1 threshold the value reaches, so printed numbers stay informative.
    """
    if seconds >= 0.1:
        return f"{seconds:.3f} s"
    if seconds >= 1e-4:
        return f"{seconds * 1e3:.3f} ms"
    return f"{seconds * 1e6:.2f} µs"


def _measure(fn: Callable[[], object], repeats: int) -> Measurement:
    """Runs ``fn`` repeatedly and summarizes the per-run durations.

    Args:
        fn (Callable[[], object]): The operation to time.
        repeats (int): How many timed runs to perform.

    Returns:
        Measurement: Mean, best, and worst per-run duration.
    """
    durations: list[float] = []
    for _ in range(repeats):
        startedAt = time.perf_counter()
        fn()
        durations.append(time.perf_counter() - startedAt)
    return Measurement(
        sum(durations) / len(durations), min(durations), max(durations), repeats
    )


def _generateSyntheticBaseWords(count: int) -> list[str]:
    """Generates distinct arabic-script base words for the mutation benchmark.

    Reads the bundled vocabulary and emits, for every word and every repeat
    length ``k`` in :data:`VARIANT_REPEATS`, the word with its first character
    and its last character repeated ``k`` times appended. Each variant is
    normalized and kept in first-seen order, so the result holds distinct
    normalized forms — no normalization collisions to resolve — and is
    truncated to ``count``.

    Verified 2026-12-23: the generator over the bundled 4,994-word list yields
    196,962 distinct normalized keys with zero unmappable variants — enough
    for a 100k base.

    Args:
        count (int): How many words to keep; the generator stops as soon as it
        has them.

    Returns:
        list[str]: Up to ``count`` distinct normalized arabic-script words.

    Example:
        >>> len(_generateSyntheticBaseWords(3))
        3
    """
    bundledWords = [
        line.rsplit("$", 1)[0]
        for line in SYM_FILE_PATH.read_text(encoding="utf-8").splitlines()
    ]
    seen: dict[str, None] = {}
    for word in bundledWords:
        for repeats in VARIANT_REPEATS:
            for variant in (word + word[0] * repeats, word + word[-1] * repeats):
                normalized = normalize(variant)
                if normalized not in seen:
                    seen[normalized] = None
                    if len(seen) >= count:
                        return list(seen)
    return list(seen)


def _currentCommitId() -> str | None:
    """Returns the full commit SHA of HEAD, or ``None`` when git is unavailable.

    Returns:
        str | None: The full SHA of the current HEAD commit, or ``None`` if the
        git command fails or git is not installed.
    """
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    commitId = completed.stdout.strip()
    return commitId or None


def _isWorkingTreeDirty() -> bool | None:
    """Reports whether the working tree has uncommitted changes.

    Returns:
        bool | None: ``True`` when ``git status --porcelain`` is non-empty,
        ``False`` when it is clean, ``None`` when the check could not run.
    """
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return bool(completed.stdout.strip())


def _writeBenchmarkRecord(results: dict[str, float | int]) -> None:
    """Records ``results`` against the current commit in the committed record.

    The record accumulates one entry per commit SHA; re-running on the same
    commit overwrites that commit's entry. The write is skipped entirely when
    the benchmark suite is disabled, so a normal test session never touches the
    record file.

    Args:
        results (dict[str, float | int]): The metric name-to-value mapping the
            benchmark tests collected, in the units encoded by each key suffix.
    """
    if not BENCHMARKS_ENABLED or not results:
        return
    commitId = _currentCommitId()
    if commitId is None:
        print("\nbenchmark record: git unavailable; skipping record write")
        return

    record: dict[str, Any] = {"schemaVersion": 1, "runs": {}}
    if BENCHMARK_RECORD_PATH.exists():
        loaded = json.loads(BENCHMARK_RECORD_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            record = loaded
    runs = record.setdefault("runs", {})
    runs[commitId] = {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "dirty": _isWorkingTreeDirty(),
        "metrics": {
            name: (round(value, 4) if isinstance(value, float) else value)
            for name, value in sorted(results.items())
        },
    }
    BENCHMARK_RECORD_PATH.write_text(
        json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"\nbenchmark record: wrote {commitId[:7]} metrics to {BENCHMARK_RECORD_PATH.name}")


@pytest.fixture(scope="class")
def results() -> dict[str, float | int]:
    """Shared metric accumulator for the benchmark class.

    Returns:
        dict[str, float | int]: An empty mapping that each benchmark test
        populates with its measured metric; the ``recordBenchmarkResults``
        teardown writes it against the current commit.
    """
    return {}


@pytest.fixture(scope="class", autouse=True)
def recordBenchmarkResults(results: dict[str, float | int]):
    """Writes the collected benchmark metrics after the class finishes.

    Args:
        results (dict[str, float | int]): The accumulator the tests populate;
            consumed once every test in the benchmark class has run.
    """
    yield
    _writeBenchmarkRecord(results)


# ******************************************************************************
class TestRuntimeBenchmarks:
    """Benchmarks recording the runtime speeds of the public API and kernels.

    This suite is the fixed reference point for current and future performance
    work: every measurement uses a fixed corpus and fixed repeat counts, so two
    runs on the same machine are directly comparable, and the printed numbers
    document where the time goes today (engine cold start, kernel throughput,
    per-word suggest, stage breakdown, segmentation, membership, and
    custom-mutation cost against base scale).

    The suite is opt-in and never runs by default: set ``ROMANALFAZ_BENCHMARK``
    to ``1`` and pass ``-s`` so the printed timings reach the terminal::

        ROMANALFAZ_BENCHMARK=1 uv run pytest tests/test_benchmark.py -s -q

    Following the stance of ``TestVocabularyStability`` in ``test_urduspell.py``,
    the timings are recorded, not asserted against thresholds: wall-clock speed
    is machine-dependent, and a threshold would either flake or rot. The
    assertions here are sanity guards instead — every timed operation must
    actually do its work (candidates generated, suggestions returned, a
    segmentation produced, the guard word present), so the suite cannot report
    impressive numbers for a broken engine.

    Running the suite also records the measured numbers against the current
    commit SHA in ``benchmark_history.json`` (next to this file, committed to
    the repo), so each commit carries its own runtime baseline. The record is
    only written when the suite is enabled, never during a normal session.
    """

    @pytest.fixture(scope="class", autouse=True)
    @classmethod
    def snapshot(cls) -> BenchmarkSnapshot:
        """Builds the default engine once, timing the cold init.

        Returns:
            BenchmarkSnapshot: The engine, the cold-init duration, and the
            bundled arabic dictionary words used as kernel inputs.
        """
        startedAt = time.perf_counter()
        engine = RomanAlfaz()
        initDuration = time.perf_counter() - startedAt
        sampleWords = list(engine.arabicUrduSymSpell.words)[:SAMPLE_WORD_COUNT]
        return BenchmarkSnapshot(engine, initDuration, sampleWords)

    def testColdInitDurationIsRecorded(self, snapshot, results):
        """Test that the engine cold-init duration is recorded."""
        assert snapshot.initDuration >= 0.0
        results["coldInitMs"] = snapshot.initDuration * 1e3
        results["romanTerms"] = snapshot.engine.romanUrduSymSpell.word_count
        results["arabicTerms"] = snapshot.engine.arabicUrduSymSpell.word_count
        results["deleteIndexEntries"] = snapshot.engine.romanUrduSymSpell.entry_count
        print(
            f"\ncold init RomanAlfaz(): {_formatDuration(snapshot.initDuration)}"
            f" ({snapshot.engine.romanUrduSymSpell.word_count} roman /"
            f" {snapshot.engine.arabicUrduSymSpell.word_count} arabic terms,"
            f" {snapshot.engine.romanUrduSymSpell.entry_count} delete-index"
            f" entries)"
        )

    def testColdInitRebuildDurationIsRecorded(self, monkeypatch, results):
        """Test that the fallback rebuild duration is recorded; default loads the artifact."""
        # The default cold start now loads the bundled artifact; this times the
        # rebuild path the engine falls back to when the artifact is unusable.
        # Note the condition asymmetry with coldInitMs: this construction runs
        # second in the process (warm), coldInitMs runs first (cold). The pair
        # is not condition-matched; each metric's cross-record comparison is.
        loaderCalls = 0

        def stubLoader(symPath):
            nonlocal loaderCalls
            loaderCalls += 1
            return None

        monkeypatch.setattr("romanalfaz.engine.loadDefaultIndex", stubLoader)
        startedAt = time.perf_counter()
        engine = RomanAlfaz()
        rebuildDuration = time.perf_counter() - startedAt

        assert rebuildDuration >= 0.0
        assert loaderCalls == 1, "the metric must exercise the fallback rebuild path"
        assert engine.romanUrduSymSpell.word_count > 0, "the fallback must rebuild the index"
        results["coldInitRebuildMs"] = rebuildDuration * 1e3
        print(
            f"\ncold init fallback rebuild: {_formatDuration(rebuildDuration)}"
            f" ({engine.romanUrduSymSpell.word_count} roman /"
            f" {engine.arabicUrduSymSpell.word_count} arabic terms)"
        )

    def testVocabularyLoadDurationIsRecorded(self, results):
        """Test that the bundled vocabulary load duration is recorded."""
        measurement = _measure(lambda: Vocabulary.load(str(SYM_FILE_PATH)), LOAD_REPEATS)
        assert measurement.mean >= 0.0
        results["vocabLoadMs"] = measurement.mean * 1e3
        print(
            f"\nVocabulary.load(bundled sym): mean {_formatDuration(measurement.mean)},"
            f" best {_formatDuration(measurement.best)},"
            f" worst {_formatDuration(measurement.worst)}"
            f" ({measurement.repeats} runs)"
        )

    def testNormalizeThroughputIsRecorded(self, snapshot, results):
        """Test that normalize throughput is recorded per word and per blob."""
        sampleWords = snapshot.sampleWords
        assert sampleWords, "the kernel sample must not be empty"

        startedAt = time.perf_counter()
        for _ in range(KERNEL_REPEATS):
            for word in sampleWords:
                normalize(word)
        perWord = (time.perf_counter() - startedAt) / (len(sampleWords) * KERNEL_REPEATS)

        blob = " ".join(sampleWords)
        blobMeasurement = _measure(lambda: normalize(blob), KERNEL_REPEATS)

        assert perWord >= 0.0
        results["normalizeUsPerWord"] = perWord * 1e6
        results["normalizeBlobMs"] = blobMeasurement.mean * 1e3
        print(
            f"\nnormalize: {_formatDuration(perWord)}/word over {len(sampleWords)}"
            f" dictionary words x {KERNEL_REPEATS} passes;"
            f" blob {_formatDuration(blobMeasurement.mean)}"
            f" for {len(blob)} chars"
        )

    def testRomanizationThroughputIsRecorded(self, snapshot, results):
        """Test that arabic-to-roman encoding throughput is recorded."""
        sampleWords = snapshot.sampleWords
        assert sampleWords, "the kernel sample must not be empty"

        startedAt = time.perf_counter()
        for _ in range(KERNEL_REPEATS):
            for word in sampleWords:
                tafseerUrduAr2Rm(word)
        perWord = (time.perf_counter() - startedAt) / (len(sampleWords) * KERNEL_REPEATS)

        assert perWord >= 0.0
        results["ar2RmUsPerWord"] = perWord * 1e6
        print(
            f"\ntafseerUrduAr2Rm: {_formatDuration(perWord)}/word"
            f" over {len(sampleWords)} dictionary words x {KERNEL_REPEATS} passes"
        )

    def testPermutationThroughputIsRecorded(self, results):
        """Test that rm2rm permutation throughput and expansion are recorded."""
        assert tafseerUrduRm2Rm("kitab"), "the corpus must produce candidates"

        candidateCounts = {word: len(tafseerUrduRm2Rm(word)) for word in SUGGEST_CORPUS}
        totalCandidates = sum(candidateCounts.values())

        durations: list[float] = []
        for word in SUGGEST_CORPUS:
            startedAt = time.perf_counter()
            for _ in range(PERMUTATION_REPEATS):
                tafseerUrduRm2Rm(word)
            durations.append((time.perf_counter() - startedAt) / PERMUTATION_REPEATS)

        meanPerWord = sum(durations) / len(durations)
        results["rm2RmUsPerWord"] = meanPerWord * 1e6
        results["rm2RmCandidatesMean"] = totalCandidates / len(SUGGEST_CORPUS)
        results["rm2RmCandidatesMax"] = max(candidateCounts.values())
        print(
            f"\ntafseerUrduRm2Rm: {_formatDuration(meanPerWord)}/word over"
            f" {len(SUGGEST_CORPUS)} corpus words x {PERMUTATION_REPEATS} repeats;"
            f" candidates mean {totalCandidates / len(SUGGEST_CORPUS):.1f},"
            f" max {max(candidateCounts.values())}"
        )

    def testSuggestDurationsAreRecorded(self, snapshot, results):
        """Test that suggest durations are recorded per corpus word."""
        engine = snapshot.engine
        exactMatches, _, _ = engine.suggest("kitab", distance=1)
        assert exactMatches, "the corpus must produce exact matches"

        for distance in (1, 2):
            perWord: list[tuple[str, float]] = []
            for word in SUGGEST_CORPUS:
                startedAt = time.perf_counter()
                for _ in range(SUGGEST_REPEATS):
                    engine.suggest(word, distance=distance)
                perWord.append(
                    (word, (time.perf_counter() - startedAt) / SUGGEST_REPEATS)
                )

            meanDuration = sum(duration for _, duration in perWord) / len(perWord)
            worstWord, worstDuration = max(perWord, key=lambda item: item[1])
            results[f"suggestD{distance}MeanMs"] = meanDuration * 1e3
            results[f"suggestD{distance}WorstMs"] = worstDuration * 1e3
            print(
                f"\nsuggest(distance={distance}): mean {_formatDuration(meanDuration)}"
                f"/word over {len(SUGGEST_CORPUS)} words x {SUGGEST_REPEATS} repeats;"
                f" worst {worstWord!r} {_formatDuration(worstDuration)}"
            )

    def testSuggestStageBreakdownIsRecorded(self, snapshot, results):
        """Test that the prepare/lookup/total stage split of suggest is recorded."""
        engine = snapshot.engine
        stageWord = "shukriya"

        prepare = _measure(lambda: list(tafseerUrduRm2Rm(stageWord)), STAGE_REPEATS)
        # _dictLookup is the per-key cascade suggest() runs once per candidate
        # key. The suite already pins engine internals (test_engine.py reads
        # _reverseMapping), and the per-stage split is what this benchmark is
        # for: it shows which stage an improvement has to attack.
        lookups = _measure(
            lambda: [
                engine._dictLookup(key, distance=2, symSpell=engine.romanUrduSymSpell)
                for key in tafseerUrduRm2Rm(stageWord)
            ],
            STAGE_REPEATS,
        )
        total = _measure(lambda: engine.suggest(stageWord, distance=2), STAGE_REPEATS)

        assert prepare.mean >= 0.0 and lookups.mean >= 0.0 and total.mean >= 0.0
        results["stagePrepareUs"] = prepare.mean * 1e6
        results["stageLookupsMs"] = lookups.mean * 1e3
        results["stageTotalMs"] = total.mean * 1e3
        print(
            f"\nstage breakdown {stageWord!r} (distance=2, {STAGE_REPEATS} repeats):"
            f" prepare {_formatDuration(prepare.mean)},"
            f" lookups {_formatDuration(lookups.mean)},"
            f" total {_formatDuration(total.mean)}"
        )

    def testWordSegmentationDurationsAreRecorded(self, snapshot, results):
        """Test that short and long segmentation durations are recorded."""
        engine = snapshot.engine

        shortResult = engine.wordSegmentation(SEGMENTATION_PHRASE)
        assert shortResult is not None, "the run-together phrase must segment"
        assert " " in shortResult, "segmentation must insert boundaries"

        shortDuration = _measure(
            lambda: engine.wordSegmentation(SEGMENTATION_PHRASE), SEGMENTATION_REPEATS
        )
        longDuration = _measure(
            lambda: engine.wordSegmentation(LONG_SEGMENTATION_PHRASE),
            LONG_SEGMENTATION_REPEATS,
        )

        assert shortDuration.mean >= 0.0 and longDuration.mean >= 0.0
        results["segmentationShortMs"] = shortDuration.mean * 1e3
        results["segmentationLongMs"] = longDuration.mean * 1e3
        print(
            f"\nwordSegmentation: short ({len(SEGMENTATION_PHRASE)} chars)"
            f" {_formatDuration(shortDuration.mean)};"
            f" long ({len(LONG_SEGMENTATION_PHRASE)} chars)"
            f" {_formatDuration(longDuration.mean)}"
        )

    def testHasWordDurationIsRecorded(self, snapshot, results):
        """Test that hasWord throughput is recorded per dictionary word."""
        engine = snapshot.engine
        assert engine.hasWord("کتاب"), "the guard word must be present"

        sampleWords = snapshot.sampleWords[:HASWORD_SAMPLE_COUNT]
        startedAt = time.perf_counter()
        for _ in range(HASWORD_REPEATS):
            for word in sampleWords:
                engine.hasWord(word)
        perWord = (time.perf_counter() - startedAt) / (len(sampleWords) * HASWORD_REPEATS)

        assert perWord >= 0.0
        results["hasWordUsPerWord"] = perWord * 1e6
        print(
            f"\nhasWord: {_formatDuration(perWord)}/word over {len(sampleWords)}"
            f" dictionary words x {HASWORD_REPEATS} repeats"
        )

    def testCustomMutationDurationIsRecorded(self, tmp_path, results, monkeypatch):
        """Test that custom-mutation cost is recorded against a 5k and a 100k base.

        Demonstrates base-independence of the delta path: one timed op is an
        add+remove cycle over rotating words outside a 100-word custom
        vocabulary, so every mutation re-projects that vocabulary regardless
        of the base size behind it. The independence claim is structural
        (O(vocabulary)); the numbers are recorded per commit, not asserted
        against thresholds (the suite's recorded-not-asserted stance).
        """
        # Prepare both word sets before patching anything.
        bundledLines = SYM_FILE_PATH.read_text(encoding="utf-8").splitlines()
        customWords = [
            line.rsplit("$", 1)[0] for line in bundledLines[:CUSTOM_VOCAB_WORD_COUNT]
        ]
        # The rotation words sit outside the custom vocabulary: the add of an
        # op creates the word and the remove deletes it again, so the
        # vocabulary stays at CUSTOM_VOCAB_WORD_COUNT words throughout and
        # every mutation re-projects that many words.
        rotationWords = [
            line.rsplit("$", 1)[0]
            for line in bundledLines[
                CUSTOM_VOCAB_WORD_COUNT:CUSTOM_VOCAB_WORD_COUNT + CUSTOM_MUTATION_OPS
            ]
        ]
        probeWord = bundledLines[CUSTOM_VOCAB_WORD_COUNT + CUSTOM_MUTATION_OPS].rsplit("$", 1)[0]
        baseWords = _generateSyntheticBaseWords(SYNTHETIC_BASE_WORD_COUNT)
        assert len(baseWords) == SYNTHETIC_BASE_WORD_COUNT

        symPath = tmp_path / "synthetic.sym"
        symPath.write_text(
            "\n".join(f"{word}$1" for word in baseWords) + "\n", encoding="utf-8"
        )
        # The bundled artifact's header hash cannot match the synthetic file,
        # so seeding silently falls back to compiling it — the path this
        # benchmark measures.
        monkeypatch.setattr(
            "romanalfaz.engine._getDefaultWordsFilename", lambda: str(symPath)
        )

        startedAt = time.perf_counter()
        engine = RomanAlfaz()
        seedDuration = time.perf_counter() - startedAt
        assert seedDuration >= 0.0
        results["seedSyntheticBaseMs"] = seedDuration * 1e3

        vocab = Vocabulary({word: 1 for word in customWords})
        engine.addVocabulary(vocab)

        # Sanity probe: the timed phase measures real work.
        assert not engine.hasWord(probeWord)
        vocab.add(probeWord, 1)
        assert engine.hasWord(probeWord)
        vocab.remove(probeWord)
        assert not engine.hasWord(probeWord)

        def timedCycle(target: Vocabulary) -> Measurement:
            """Times add+remove cycles over the rotating words on ``target``."""
            rotationIndex = 0

            def cycle() -> None:
                nonlocal rotationIndex
                word = rotationWords[rotationIndex % len(rotationWords)]
                rotationIndex += 1
                target.add(word, 1)
                target.remove(word)

            return _measure(cycle, CUSTOM_MUTATION_OPS)

        measurement100k = timedCycle(vocab)

        # The identical workload against the 5k built-in base (artifact-seeded).
        # Undo the synthetic-path patch first: the second engine must seed from
        # the real bundled file, artifact and all.
        monkeypatch.undo()
        engine5k = RomanAlfaz()
        vocab5k = Vocabulary({word: 1 for word in customWords})
        engine5k.addVocabulary(vocab5k)
        assert (
            engine.romanUrduSymSpell.word_count > engine5k.romanUrduSymSpell.word_count
        ), "the synthetic base must be larger than the built-in one"
        measurement5k = timedCycle(vocab5k)

        assert measurement100k.mean >= 0.0 and measurement5k.mean >= 0.0
        results["customMutationUsPerOp100k"] = measurement100k.mean * 1e6
        results["customMutationUsPerOp5k"] = measurement5k.mean * 1e6
        print(
            f"\nsynthetic base seed: {_formatDuration(seedDuration)}"
            f" ({engine.romanUrduSymSpell.word_count} roman terms);"
            f" custom mutation per op ({len(customWords)}-word vocabulary,"
            f" {CUSTOM_MUTATION_OPS} ops): 100k base {_formatDuration(measurement100k.mean)},"
            f" 5k base {_formatDuration(measurement5k.mean)}"
            f" — base-independence at ×{SYNTHETIC_BASE_WORD_COUNT // 5000} scale"
        )
