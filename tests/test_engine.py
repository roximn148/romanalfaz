# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
import hashlib
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest

from romanalfaz import DictionaryNotFoundError
from romanalfaz._indexartifact import MAGIC, _IndexArtifact, loadArtifact, readHeader
from romanalfaz.engine import (
    RomanAlfaz,
    Script,
    Suggestion,
    Vocabulary,
    _buildDefaultIndexArtifact,
    _getDefaultWordsFilename,
    _projectCounter,
    loadDefaultIndex,
)


def _suggestTier1UnderSeed(seed: str, forceFallback: bool = False) -> list[dict]:
    """Query the default engine for ``'aa'`` in a subprocess pinned to a hash seed.

    Returns the one-edit tier as a list of suggestion field dicts. The hash seed
    must vary across processes: the suggestion pipeline flattens candidates
    across encodings and expands homonyms through sets, whose iteration order
    follows ``PYTHONHASHSEED``, so an in-process run cannot observe
    seed-invariance. Each seed therefore gets its own interpreter.

    With ``forceFallback`` true, the subprocess first replaces
    ``loadDefaultIndex`` with a ``None``-returning stub, so the engine takes
    the full-rebuild path instead of installing the bundled artifact.

    Args:
        seed (str): Value for ``PYTHONHASHSEED`` in the child interpreter.
        forceFallback (bool): When true, stub out the artifact loader in the
            child process so the default engine rebuilds from scratch.

    Returns:
        list[dict]: The one-edit tier suggestions, each as a field dict.
    """
    fallbackStub = ""
    if forceFallback:
        fallbackStub = (
            "import romanalfaz.engine as _e\n"
            "_e.loadDefaultIndex = lambda _p: None\n"
        )
    script = (
        "import json\n"
        "from romanalfaz import RomanAlfaz\n"
        + fallbackStub
        + "engine = RomanAlfaz()\n"
        + "_, tier, _ = engine.suggest('aa', distance=1, maxPredictions=5)\n"
        + "print(json.dumps([item._asdict() for item in tier]))\n"
    )
    env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.returncode == 0, f"suggest failed under seed {seed}:\n{proc.stderr}"
    return json.loads(proc.stdout)


BACKBONE_SEEDS = (0, 12345)
"""Seeds for the equivalence backbone's operation RNG; sequences are reproducible."""

BACKBONE_WORD_POOL = ["کتاب", "دنیا", "کلام", "ضرورت", "كتاب", "دوسرا"]
"""Verified-mappable pool words; all five distinct roman keys collide with built-in keys."""

BACKBONE_QUERIES = ("kitab", "aa")

BACKBONE_SEGMENTATION_PHRASE = "میںنےکھایاکتابپڑھی"
"""Codepoints copied from test_benchmark.py:74."""

BACKBONE_OPS_WITH_BUILT_IN = 10
BACKBONE_OPS_CUSTOM_ONLY = 25


def _backboneQueryOutput(ra):
    """The user-visible query output for one backbone comparison.

    Exact by contract: suggestion tiers flatten to field dicts and are
    compared without normalization, because user-visible output must be
    bit-identical between the delta state and a fresh rebuild.
    """
    roman = [
        [[item._asdict() for item in tier] for tier in ra.suggest(word, distance=2)]
        for word in BACKBONE_QUERIES
    ]
    return (
        roman,
        ra.wordSegmentation(BACKBONE_SEGMENTATION_PHRASE),
        ra.hasWord("کتاب"),
        ra.hasWord("قلم"),
    )


def _mutationQueryUnderSeed(seed: str, forceFallback: bool = False) -> dict:
    """Runs a fixed mutation sequence in a subprocess pinned to a hash seed.

    Mirrors ``_suggestTier1UnderSeed``: the hash seed must vary across
    processes because set expansion order follows ``PYTHONHASHSEED``. The
    child engine is mutated through the delta path (attach, add, replace,
    remove) before the queries run, so seed-invariance covers mutation
    output, not just reads.

    Args:
        seed (str): Value for ``PYTHONHASHSEED`` in the child interpreter.
        forceFallback (bool): When true, stub out the artifact loader in the
            child process so the default engine seeds via fallback compile.

    Returns:
        dict: The query output (suggest tiers, segmentation, hasWord probes)
        as a JSON-decodable mapping.
    """
    fallbackStub = ""
    if forceFallback:
        fallbackStub = (
            "import romanalfaz.engine as _e\n"
            "_e.loadDefaultIndex = lambda _p: None\n"
        )
    script = (
        "import json\n"
        "from romanalfaz import RomanAlfaz\n"
        "from romanalfaz.engine import Vocabulary\n"
        + fallbackStub
        + "engine = RomanAlfaz()\n"
        + "vocab = Vocabulary({'کتاب': 10, 'دنیا': 5})\n"
        + "engine.addVocabulary(vocab)\n"
        + "vocab.add('کلام', 3)\n"
        + "vocab.replace('دنیا', 'ضرورت')\n"
        + "vocab.remove('کتاب')\n"
        + "exact, oneEdit, _ = engine.suggest('kitab', distance=1, maxPredictions=5)\n"
        + "seg = engine.wordSegmentation('میںنےکھایاکتاب')\n"
        + "print(json.dumps({'exact': [i._asdict() for i in exact],"
        + " 'oneEdit': [i._asdict() for i in oneEdit], 'seg': seg,"
        + " 'hasDunya': engine.hasWord('دنیا'), 'hasZrort': engine.hasWord('ضرورت')}))\n"
    )
    env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert (
        proc.returncode == 0
    ), f"mutation sequence failed under seed {seed}:\n{proc.stderr}"
    return json.loads(proc.stdout)


def _runBackboneSequence(seed: int, includeBuiltIn: bool, forceFallback: bool) -> None:
    """Runs one seeded operation sequence, asserting delta == oracle after every op.

    Args:
        seed (int): Seeds the operation RNG; the sequence is fully reproducible.
        includeBuiltIn (bool): Whether the engine seeds the built-in base.
        forceFallback (bool): When true, the artifact loader is stubbed to
            ``None`` so seeding takes the fallback compile path.
    """
    rng = random.Random(seed)
    with ExitStack() as stack:
        if forceFallback:
            stack.enter_context(
                patch("romanalfaz.engine.loadDefaultIndex", lambda symPath: None)
            )
        engine = RomanAlfaz(includeBuiltIn=includeBuiltIn)
        attached: list[tuple[Vocabulary, dict[str, int]]] = []
        opCount = (
            BACKBONE_OPS_WITH_BUILT_IN if includeBuiltIn else BACKBONE_OPS_CUSTOM_ONLY
        )
        for _ in range(opCount):
            if attached and rng.random() < 0.15:
                vocab, words = attached.pop(rng.randrange(len(attached)))
                engine.removeVocabulary(vocab)
            elif rng.random() < 0.25:
                fresh = Vocabulary(
                    {
                        word: rng.randint(1, 20)
                        for word in rng.sample(BACKBONE_WORD_POOL, rng.randint(1, 3))
                    }
                )
                engine.addVocabulary(fresh)
                attached.append((fresh, dict(fresh.counter)))
            elif attached:
                vocab, words = rng.choice(attached)
                action = rng.choice(("add", "remove", "replace", "complete"))
                if not words and action != "add":
                    action = "add"  # an emptied vocabulary can only grow
                if action == "add":
                    word = rng.choice(BACKBONE_WORD_POOL)
                    freq = rng.randint(1, 20)
                    vocab.add(word, freq)
                    words[word] = words.get(word, 0) + freq
                elif action == "remove":
                    word = rng.choice(list(words))
                    vocab.remove(word)
                    del words[word]
                elif action == "replace":
                    oldWord = rng.choice(list(words))
                    newWord = rng.choice(BACKBONE_WORD_POOL)
                    freq = words.pop(oldWord)
                    vocab.replace(oldWord, newWord)
                    words[newWord] = words.get(newWord, 0) + freq
                else:
                    vocab.setCompleted(
                        rng.choice(list(words)), rng.choice((True, False))
                    )
            # else: nothing attached and the attach roll missed — skip this op.

            deltaState = _deltaStructures(engine)
            deltaOutput = _backboneQueryOutput(engine)
            engine._recompileLookup()  # oracle: full rebuild over base + customs
            context = (seed, includeBuiltIn, forceFallback)
            assert _deltaStructures(engine) == deltaState, (*context, "structures")
            assert _backboneQueryOutput(engine) == deltaOutput, (*context, "output")


def _smallSymFixture(tmp_path) -> Path:
    """Writes the first three lines of the bundled list to a temp .sym file.

    The bundled entries are canonical and romanizable, so the slice is a
    guaranteed-valid vocabulary for build tests.
    """
    lines = Path(_getDefaultWordsFilename()).read_text(encoding="utf-8").splitlines()[:3]
    target = tmp_path / "small.sym"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def _firstBundledWord() -> str:
    """Returns the first word of the bundled vocabulary list.

    The entry is canonical Arabic-script data from the shipped list, so it
    indexes, removes, and re-adds cleanly through the engine's observer
    contract.
    """
    firstLine = Path(_getDefaultWordsFilename()).read_text(encoding="utf-8").splitlines()[0]
    return firstLine.rsplit("$", 1)[0]


def _deltaStructures(ra):
    """Structural snapshot of the five committed structures; empty delete lists dropped."""
    def spell(ss):
        return dict(ss.words), {k: sorted(v) for k, v in ss.deletes.items() if v}
    return (spell(ra.romanUrduSymSpell), spell(ra.arabicUrduSymSpell),
            {k: set(v) for k, v in ra._reverseMapping.items()},
            ra.minRomanWordLength, ra.maxRomanWordLength)


# ******************************************************************************
class TestVocabulary:
    @pytest.fixture
    def populatedVocabulary(self):
        """Custom fixture for generating a reusable Vocabulary instance
        with mixed characters (لاطینی and اردو)."""
        data = {"کتاب": 15, "library": 25, "مکس!data": 5}
        v = Vocabulary(data)
        v.setCompleted("کتاب", True)
        v.setCompleted("library", True)
        return v

    def testFixtureIntegrity(self, populatedVocabulary):
        """Validates the structure and metrics coverage of the custom
        populated vocabulary fixture."""
        assert populatedVocabulary.counter["library"] == 25
        assert "کتاب" in populatedVocabulary.completed
        assert "مکس!data" not in populatedVocabulary.completed

    @pytest.fixture
    def mockFileData(self):
        """Custom fixture providing raw file storage data mimicking a
        saved SymSpell configuration file."""
        return "ٹیسٹ$50\ntest_word$100\n"

    def testInitEmpty(self):
        """Initializes empty vocabulary using empty input."""
        v = Vocabulary()
        assert len(v.counter) == 0
        assert len(v.completed) == 0

    def testInitWithData(self):
        """Initializes vocabulary directly with a dictionary holding
        mixed characters (کتاب, data!)."""
        initData = {"کتاب": 5, "computer": 12, "punctuation!": 1}
        v = Vocabulary(initData)
        assert v.counter["کتاب"] == 5
        assert v.counter["computer"] == 12
        assert v.counter["punctuation!"] == 1

    def testAddValidWords(self):
        """Adds valid words to check standard frequency accumulation
        with mixed characters like 'اردو'."""
        v = Vocabulary()
        v.add("python")
        v.add("اردو", 3)
        v.add("python", 2)
        assert v.counter["python"] == 3
        assert v.counter["اردو"] == 3

    def testAddInvalidInputs(self):
        """Checks assertion errors for invalid inputs during
        initialization or adding (خالی str, negative integers)."""
        v = Vocabulary()
        with pytest.raises(AssertionError):
            v.add("")  # Empty str handle نہیں ہوتی
        with pytest.raises(AssertionError):
            v.add("urdu", 0)  # Count zero is invalid
        with pytest.raises(AssertionError):
            v.add("latin", -5)  # Negative entry handle نہیں ہوتی

    def testAddRejectsNormalizeToEmpty(self):
        """Rejects words whose normalized form is empty (tatweel-only, diacritic-only strings)."""
        v = Vocabulary()
        with pytest.raises(AssertionError):
            v.add("\u0640")  # ARABIC TATWEEL only
        with pytest.raises(AssertionError):
            v.add("\u064e")  # ARABIC FATHA only
        assert len(v.counter) == 0

    def testInitRejectsNonPositiveValues(self):
        """The data dict is fenced like add: values must be positive integers."""
        with pytest.raises(AssertionError):
            Vocabulary({"کتاب": 0})
        with pytest.raises(AssertionError):
            Vocabulary({"کتاب": -5})
        with pytest.raises(AssertionError):
            Vocabulary({"کتاب": 1.5})

    def testInitRejectsNormalizeToEmpty(self):
        """The data dict is fenced like add: keys that normalize to empty are rejected."""
        with pytest.raises(AssertionError):
            Vocabulary({"\u0640": 1})  # ARABIC TATWEEL only

    def testRemoveWord(self):
        """Removes a word from both counter tracking and the completion status set."""
        v = Vocabulary({"لفظ": 2, "word": 4})
        v.setCompleted("لفظ", True)

        v.remove("لفظ")
        assert "لفظ" not in v.counter
        assert "لفظ" not in v.completed

        # Removing missing values safely does nothing
        v.remove("missing_ورڈ")

    def testReplaceWord(self):
        """Swaps an old entry with a new terminology preserving
        frequency and completion setup ('غلطی' to 'درست')."""
        v = Vocabulary({"غلطی": 10, "correct": 5})
        v.setCompleted("غلطی", True)

        v.replace("غلطی", "درست")
        assert "غلطی" not in v.counter
        assert "غلطی" not in v.completed
        assert v.counter["درست"] == 10
        assert "درست" in v.completed

    def testSetCompletedToggle(self):
        """Toggles completion status flag using set status mechanism."""
        v = Vocabulary({"ٹیسٹ": 1})
        v.setCompleted("ٹیسٹ", True)
        assert "ٹیسٹ" in v.completed

        v.setCompleted("ٹیسٹ", False)
        assert "ٹیسٹ" not in v.completed

    def testSaveAndLoad(self, tmp_path):
        """Saves and loads data utilizing custom separator characters
        ($) to handle file operations safely."""
        filepath = tmp_path / "SaveAndLoadVocab.txt"
        v = Vocabulary()
        v.add("سلام", 5)
        v.add("hello", 10)
        v.add("mix!یا", 3)

        # Only completed markers are saved
        v.setCompleted("سلام", True)
        v.setCompleted("hello", True)

        v.save(str(filepath), sep="$")

        # Load again for parsing evaluation
        loadedV = Vocabulary.load(str(filepath), sep="$")
        assert loadedV.counter["hello"] == 10
        assert loadedV.counter["سلام"] == 5
        assert "mix!یا" not in loadedV.counter
        assert "hello" in loadedV.completed

    def testSaveSortingOrder(self, tmp_path):
        """Verifies that items saved to the storage file are ordered
        accurately from high to low counts."""
        filepath = tmp_path / "SaveSortingOrder.txt"
        v = Vocabulary()
        v.add("کم", 2)
        v.add("زیادہ", 20)
        v.setCompleted("کم", True)
        v.setCompleted("زیادہ", True)

        v.save(str(filepath), sep="#")

        with open(filepath, encoding="utf-8") as f:
            lines = f.readlines()

        assert "زیادہ#20" in lines[0]
        assert "کم#2" in lines[1]

    @patch("builtins.open", new_callable=mock_open)
    def testSaveFileIoError(self, mockFile, populatedVocabulary):
        """Mocks file open behavior to simulate OS write faults and
        exceptions during file export operations."""
        mockFile.side_effect = OSError("Disk Full Error")

        with pytest.raises(IOError) as excInfo:
            populatedVocabulary.save("dummy.txt")

        assert "Disk Full Error" in str(excInfo.value)
        mockFile.assert_called_once_with("dummy.txt", "w", encoding="utf-8")

    @patch("builtins.open")
    def testLoadMissingFileException(self, mockFile):
        """Mocks file reading to verify that FileNotFoundError
        behavior functions normally when loading records."""
        mockFile.side_effect = FileNotFoundError("File not found")

        with pytest.raises(FileNotFoundError):
            Vocabulary.load("unknown.txt")

    def testBoundarySeparatorsAndCoverage(self, populatedVocabulary, tmp_path):
        """Increases coverage metrics by evaluating multi-character
        words containing edge case punctuation markers."""
        filepath = tmp_path / "edgeCase.txt"

        # Edge cases: words containing structural delimiter components inside the string sequence
        populatedVocabulary.add("نام$غلط", 4)
        populatedVocabulary.setCompleted("نام$غلط", True)

        # Use a different visual anchor symbol to completely insulate the right split execution path
        populatedVocabulary.save(str(filepath), sep="|")
        loadedV = Vocabulary.load(str(filepath), sep="|")
        assert loadedV.counter["نام$غلط"] == 4
        assert "نام$غلط" in loadedV.completed

        # Use a same symbol to check the right split execution path
        populatedVocabulary.save(str(filepath), sep="$")
        loadedV = Vocabulary.load(str(filepath), sep="$")
        assert loadedV.counter["نام$غلط"] == 4
        assert "نام$غلط" in loadedV.completed

    def testIsModifiedInitialStates(self):
        """A freshly built vocabulary reports unmodified, with or without initial data."""
        assert Vocabulary().isModified() is False
        assert Vocabulary({"کتاب": 5}).isModified() is False

    def testAddMarksModified(self):
        """Adding a word marks the vocabulary as modified."""
        v = Vocabulary()
        v.add("python")
        assert v.isModified() is True

    def testRemoveMarksModifiedOnlyWhenWordPresent(self):
        """Removing a present word marks modified; removing an absent word does not."""
        v = Vocabulary({"لفظ": 2})
        v.remove("missing_ورڈ")
        assert v.isModified() is False
        v.remove("لفظ")
        assert v.isModified() is True

    def testReplaceMarksModifiedOnlyWhenReplacementOccurs(self):
        """Replacing a present word marks modified; replacing an absent word does not."""
        v = Vocabulary({"غلطی": 10})
        v.replace("absent_ورڈ", "درست")
        assert v.isModified() is False
        v.replace("غلطی", "درست")
        assert v.isModified() is True

    def testSetCompletedNoOpLeavesVocabularyUnmodified(self):
        """A no-op completion toggle neither marks modified nor fires callbacks."""
        v = Vocabulary({"ٹیسٹ": 1})
        calls = []
        v.onChangeCallbacks.append(lambda: calls.append(1))

        v.setCompleted("ٹیسٹ", False)  # No-op: not yet completed, un-completing
        assert v.isModified() is False
        assert len(calls) == 0

        v.setCompleted("ٹیسٹ", True)
        assert v.isModified() is True
        assert len(calls) == 1

        calls.clear()
        v.setCompleted("ٹیسٹ", True)  # No-op: already completed
        assert v.isModified() is True
        assert len(calls) == 0

    def testSaveClearsModifiedFlag(self, tmp_path):
        """Saving a modified vocabulary marks it as unmodified."""
        filepath = tmp_path / "SaveClearsModified.txt"
        v = Vocabulary()
        v.add("سلام", 5)
        v.setCompleted("سلام", True)
        assert v.isModified() is True
        v.save(str(filepath))
        assert v.isModified() is False

    def testLoadClearsModifiedFlag(self, tmp_path):
        """A loaded vocabulary reports unmodified with its data and status intact."""
        filepath = tmp_path / "LoadClearsModified.txt"
        v = Vocabulary()
        v.add("hello", 10)
        v.setCompleted("hello", True)
        v.save(str(filepath))

        loadedV = Vocabulary.load(str(filepath))
        assert loadedV.isModified() is False
        assert loadedV.counter["hello"] == 10
        assert "hello" in loadedV.completed

    def testAddIsCompletedTrueCompletesWord(self):
        """Adding a word with isCompleted=True marks it completed in the same mutation."""
        v = Vocabulary()
        v.add("اردو", 3, isCompleted=True)
        assert v.counter["اردو"] == 3
        assert "اردو" in v.completed

    def testAddIsCompletedDefaultFalseNeverTouchesCompleted(self):
        """Adding with the default isCompleted=False neither completes nor un-completes."""
        v = Vocabulary()
        v.add("اردو", 1, isCompleted=True)
        v.add("اردو", 2)  # Default: completion status is preserved
        assert v.counter["اردو"] == 3
        assert "اردو" in v.completed

        v.add("python", 1)  # Default: a fresh word stays uncompleted
        assert "python" not in v.completed

    def testAddIsCompletedFiresExactlyOneNotification(self):
        """Introducing a completed word is a single mutation with a single notification."""
        v = Vocabulary()
        calls = []
        v.onChangeCallbacks.append(lambda: calls.append(1))
        v.add("اردو", 3, isCompleted=True)
        assert len(calls) == 1
        assert "اردو" in v.completed

    def testReplaceFiresExactlyOneNotification(self):
        """Replacing a completed word fires exactly one notification."""
        v = Vocabulary({"غلطی": 10})
        v.setCompleted("غلطی", True)
        calls = []
        v.onChangeCallbacks.append(lambda: calls.append(1))
        v.replace("غلطی", "درست")
        assert len(calls) == 1
        assert v.counter["درست"] == 10
        assert "درست" in v.completed

    def testNotifyChangesPrivateAndSetsDirty(self):
        """notifyChanges is private, and _notifyChanges commits the modified flag."""
        v = Vocabulary()
        assert not hasattr(v, "notifyChanges")
        v._notifyChanges()
        assert v.isModified() is True

# ******************************************************************************
class TestSuggestion:

    def testBlankConstructionWithDefaults(self):
        """Verify that Suggestion() constructs the blank suggestion with default field values."""
        blank = Suggestion()
        assert blank.arabic == ""
        assert blank.encodedRoman == ""
        assert blank.frequency == 0
        assert blank.isUndefined()

    def testPartialConstructionFillsRemainingDefaults(self):
        """Verify that constructing with a single field leaves the
        remaining fields at their defaults."""
        s = Suggestion(arabic="کتاب")
        assert s.encodedRoman == ""
        assert s.frequency == 0

    def testIsUndefinedWhenArabicEmptyOrFrequencyZero(self):
        """Verify isUndefined is True when arabic is empty or
        frequency is zero, and False only when both are set."""
        assert Suggestion().isUndefined()
        assert Suggestion(arabic="کتاب").isUndefined()
        assert Suggestion(frequency=1).isUndefined()
        assert not Suggestion(arabic="کتاب", frequency=1).isUndefined()

    def testExplicitFullConstructionUnchanged(self):
        """Verify that the existing three-argument construction still works."""
        s = Suggestion("کتاب", "KTAB", 4643)
        assert s == Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=4643)
        assert not s.isUndefined()

# ******************************************************************************
class TestRomanAlfaz:

    def testDefaultConstructionSeedsBuiltInInternally(self):
        """Verify that RomanAlfaz seeds the built-in baseline when input is omitted."""
        ra = RomanAlfaz(vocabularies=None)
        assert len(ra.vocabularies) == 0  # built-in is seed state, never exposed
        assert "KY" in ra.romanUrduSymSpell.words
        assert ra.romanUrduSymSpell.words["KE"] == 743949

    def testDefaultConstructionNeverRecompiles(self):
        """The default wordlist path never routes through a full rebuild.

        The bundled-artifact path installs precompiled state with zero
        rebuilds; the fallback path (artifact loader stubbed to None)
        installs the base through the contribution-delta machinery — both
        branches commit state without any ``_recompileLookup`` call.
        """
        calls = []
        original = RomanAlfaz._recompileLookup

        def counting(self):
            calls.append(1)
            return original(self)

        with patch.object(RomanAlfaz, "_recompileLookup", counting):
            RomanAlfaz()
            assert calls == []

            with patch("romanalfaz.engine.loadDefaultIndex", lambda symPath: None):
                RomanAlfaz()
            assert calls == []

    def testFastDistanceComparerPinned(self):
        """RomanAlfaz keeps the fast editdistpy-backed Damerau-Osa comparer.

        symspellpy 6.10.x switched its default to the pure-Python DAMERAU_OSA,
        so the engine pins the fast algorithm explicitly at every SymSpell
        construction site, via a comparer that hoists the editdistpy import to
        module scope instead of re-importing it on every distance call.
        """
        from symspellpy.editdistance import EditDistance

        from romanalfaz.engine import _FastDamerauOsaComparer

        ra = RomanAlfaz()
        assert isinstance(ra.romanUrduSymSpell.distance_comparer, EditDistance)
        assert isinstance(
            ra.romanUrduSymSpell.distance_comparer._distance_comparer,
            _FastDamerauOsaComparer,
        )
        # Exercise a lookup so the fast comparer runs end to end.
        assert ra.getBestMatch("kitab").arabic == "کتاب"

    def testAddVocabularyUpdatesStateAndSumsCollisions(self):
        """Verify that adding new vocabularies triggers compilation and combines frequencies."""
        v1 = Vocabulary({"دنیا": 10, "وزیر": 5})
        v2 = Vocabulary({"دنیا": 5, "ضرورت": 2})

        ra = RomanAlfaz([v1], includeBuiltIn=False)

        # Assert initial states
        assert ra.romanUrduSymSpell.words["DNYA"] == 10
        assert "ZRORT" not in ra.romanUrduSymSpell.words

        # Dynamically inject second vocabulary
        ra.addVocabulary(v2)

        # Ensure dynamic compilation combined fields and solved word
        # collisions by summing frequencies
        assert len(ra.vocabularies) == 2
        assert ra.romanUrduSymSpell.words["DNYA"] == 15  # 10 + 5
        assert ra.romanUrduSymSpell.words["WZYR"] == 5
        assert ra.romanUrduSymSpell.words["ZRORT"] == 2

    def testRecompileAssertionNamesUnmappedWord(self):
        """The recompile unmapped-character assertion names the offending word."""
        v = Vocabulary({"abc": 1})  # Latin chars are outside the Arabic->Roman map
        with pytest.raises(AssertionError) as excinfo:
            RomanAlfaz([v])
        assert "abc" in str(excinfo.value)

    def testRecompileFailureLeavesEngineStateIntact(self):
        """A recompile that fails mid-build leaves the previously compiled engine intact."""
        v1 = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v1], includeBuiltIn=False)
        bad = Vocabulary({"abc": 1})  # Latin chars are outside the Arabic->Roman map
        with pytest.raises(AssertionError):
            ra.addVocabulary(bad)
        # The failed build must not clobber the previously consistent engine
        assert ra.hasWord("کتاب") is True
        assert ra.romanUrduSymSpell.words["KTAB"] == 10
        assert ra.getBestMatch("kitab") is not None

    def testRemoveVocabularyDetachesDuplicateCallbackEntries(self):
        """Detaching removes every occurrence of the registered delta callback."""
        v = Vocabulary({"کتاب": 5})
        ra = RomanAlfaz([v])
        # Simulate a manual double attach through the public seam
        callback = ra._vocabCallbacks[v]
        v.onChangeCallbacks.append(callback)
        ra.removeVocabulary(v)
        assert callback not in v.onChangeCallbacks

    def testRemoveVocabularyPurgesAndRecalculates(self):
        """Verify that removing a vocabulary drops its frequency weights immediately."""
        v1 = Vocabulary({"دنیا": 10, "وزیر": 5})
        v2 = Vocabulary({"دنیا": 5})

        ra = RomanAlfaz([v1, v2], includeBuiltIn=False)
        assert ra.romanUrduSymSpell.words["DNYA"] == 15

        # Remove the second vocabulary
        ra.removeVocabulary(v2)

        assert len(ra.vocabularies) == 1
        assert ra.romanUrduSymSpell.words["DNYA"] == 10  # Reduced back down to v1's total
        assert "v2" not in ra.vocabularies

    def testVocabularyMutationsTriggerObserverUpdates(self):
        """Verify that direct mutations on Vocabulary instances notify listeners dynamically."""
        v1 = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v1], includeBuiltIn=False)

        assert ra.romanUrduSymSpell.words["KTAB"] == 10

        # 1. Test Dynamic Addition
        v1.add("کتاب", count=5)  # Increase frequency
        assert ra.romanUrduSymSpell.words["KTAB"] == 15

        v1.add("دنیا", count=3)   # Fresh item insertion
        assert ra.romanUrduSymSpell.words["DNYA"] == 3

        # 2. Test Dynamic Replacement
        v1.replace("کتاب", "کلام")
        assert "KTAB" not in ra.romanUrduSymSpell.words
        assert ra.romanUrduSymSpell.words["KLAM"] == 15

        # 3. Test Dynamic Removal
        v1.remove("کلام")
        assert "KLAM" not in ra.romanUrduSymSpell.words


    def testHomonymCollisionMergingInReverseMapping(self):
        """Verify that multiple different Arabic words resolving
        to the same Roman key merge correctly."""
        # Imagine 'wordA' and 'wordB' map to identical Roman stems via simulated function overrides
        v1 = Vocabulary({"کرون": 10})
        v2 = Vocabulary({"کروں": 20, "کرون": 5})

        ra = RomanAlfaz([v1, v2], includeBuiltIn=False)

        # Core engine gets the global cumulative weight across both strings (10 + 20 + 5)
        assert ra.romanUrduSymSpell.words["KRON"] == 35

        # Reverse matrix splits them up into descriptive keys with summed internal counts
        reverseSet = ra._reverseMapping["KRON"]
        assert ("کرون", 15) in reverseSet
        assert ("کروں", 20) in reverseSet

    def testHasWordReturnsTrueForStoredWord(self):
        """Verify that hasWord reports True for a word stored in the dictionary."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        assert ra.hasWord("کتاب") is True

    def testHasWordReturnsFalseForAbsentWord(self):
        """Verify that hasWord reports False for a word that is not in the dictionary."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        assert ra.hasWord("قلم") is False

    def testHasWordMatchesPositionalVariantSpelling(self):
        """Verify that a stored word is still found when queried in positional variant forms."""
        # Stored in base KAF form; normalization folds it to the Urdu KEHEH base form.
        ra = RomanAlfaz([Vocabulary({"كتاب": 10})])

        # Base-form KEHEH query matches the normalized stored key
        assert ra.hasWord("کتاب") is True
        # KAF + final-form BEH (U+FE90) surface spelling still matches
        assert ra.hasWord("كتاﺐ") is True

    def testHasWordToleratesDiacriticsAndTatweel(self):
        """Verify that input differing from the stored word only in
        diacritics or tatweel is still present."""
        ra = RomanAlfaz([Vocabulary({"محمد": 10})])

        # Arabic vocalization marks are stripped during normalization
        assert ra.hasWord("مُحَمَّدٌ") is True
        # Tatweel (U+0640) is stripped during normalization
        assert ra.hasWord("مـحمد") is True

    def testHasWordReturnsFalseForEmptyInput(self):
        """Verify that an empty input string reports False without erroring."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        assert ra.hasWord("") is False

    def testHasWordFindsWordFromAnyAttachedVocabulary(self):
        """Verify that a word stored in any attached vocabulary is reported present."""
        v1 = Vocabulary({"کتاب": 10})
        v2 = Vocabulary({"دنیا": 5})

        ra = RomanAlfaz([v1, v2])

        assert ra.hasWord("کتاب") is True
        assert ra.hasWord("دنیا") is True

    def testHasWordFlipsFalseAfterRemoveVocabulary(self):
        """Verify that removing the vocabulary holding a word makes hasWord report False."""
        v1 = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v1], includeBuiltIn=False)

        assert ra.hasWord("کتاب") is True

        ra.removeVocabulary(v1)

        assert ra.hasWord("کتاب") is False

    def testWordSegmentationSplitsRunTogetherWords(self):
        """Verify run-together arabic-script text is split into dictionary words."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2, "کھایا": 1})])

        assert ra.wordSegmentation("میںنےکھایا") == "میں نے کھایا"

    def testWordSegmentationPreservesEveryInputCodepoint(self):
        """Verify the result is the input plus spaces only: diacritics, tatweel,
        punctuation, and digits survive untouched."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2})])

        assert ra.wordSegmentation("مِیںنے") == "مِیں نے"
        assert ra.wordSegmentation("مـیںنے") == "مـیں نے"
        assert ra.wordSegmentation("میں،نے") == "میں، نے"
        assert ra.wordSegmentation("میں1نے") == "میں1 نے"

    def testWordSegmentationResultIsInputPlusInsertedSpacesOnly(self):
        """Verify the invariant: stripping the spaces from the result yields the
        input exactly, so no codepoint is folded, dropped, or reordered."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2, "کھایا": 1})])

        phrase = "مِیں،نےکھایا1"

        assert ra.wordSegmentation(phrase).replace(" ", "") == phrase

    def testWordSegmentationNeverInsertsBesideExistingWhitespace(self):
        """Verify existing spaces are honored as boundaries, and a whitespace run
        is preserved rather than collapsed."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2})])

        assert ra.wordSegmentation("میں  نے") is None
        assert ra.wordSegmentation(" میں نے ") is None

    def testWordSegmentationNoneWhenNothingToInsert(self):
        """Verify None means there is nothing to insert, so callers do not have
        to compare the result against the input."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2})])

        assert ra.wordSegmentation("میں") is None
        assert ra.wordSegmentation("میں نے") is None

    def testWordSegmentationEmptyEngineReturnsNone(self):
        """Verify an engine with no vocabularies returns None instead of failing
        (upstream raises StopIteration on an empty dictionary)."""
        ra = RomanAlfaz(vocabularies=[], includeBuiltIn=False)

        assert ra.wordSegmentation("میںنے") is None

    def testWordSegmentationEmptyAndNormalizationEmptyPhrases(self):
        """Verify empty input and input that normalizes to empty both return None."""
        ra = RomanAlfaz([Vocabulary({"میں": 3})])

        assert ra.wordSegmentation("") is None
        assert ra.wordSegmentation("\u0640") is None  # ARABIC TATWEEL only

    def testWordSegmentationTracksVocabularyMutations(self):
        """Verify the segmentation index is rebuilt with every vocabulary mutation."""
        v = Vocabulary({"میں": 3})
        ra = RomanAlfaz([v], includeBuiltIn=False)

        # "کھایا" is unknown yet, so its tail is split at the longest known word
        before = ra.wordSegmentation("میںنےکھایا")
        v.add("کھایا", 1)

        after = ra.wordSegmentation("میںنےکھایا")

        assert before != after
        assert after == "میں نے کھایا"

    def testWordSegmentationMaxSegmentLengthNoneMatchesDefault(self):
        """Verify an explicit None ceiling behaves exactly like omitting it."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2, "کھایا": 1})])

        assert ra.wordSegmentation("میںنےکھایا", None) == ra.wordSegmentation("میںنےکھایا")

    def testWordSegmentationMaxSegmentLengthCanKeepUnknownRunWhole(self):
        """Verify a ceiling above the dictionary's longest word lets a long unknown
        run stand as one segment instead of being chopped at the window."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        # The longest dictionary word is 4 characters, so the default window
        # splits the 7-character run
        assert ra.wordSegmentation("اٹکجھڑپ") == "اٹک جھڑپ"
        assert ra.wordSegmentation("اٹکجھڑپ", maxSegmentLength=12) is None

    def testWordSegmentationMaxSegmentLengthForcesFinerSplits(self):
        """Verify a ceiling below the dictionary's longest word splits more finely,
        because longer parts are never considered."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2})])

        assert ra.wordSegmentation("میںنے") == "میں نے"
        assert ra.wordSegmentation("میںنے", maxSegmentLength=2) == "م یں نے"
        assert ra.wordSegmentation("میںنے", maxSegmentLength=1) == "م ی ں ن ے"

    def testWordSegmentationMaxSegmentLengthMustBePositive(self):
        """Verify a non-positive ceiling is rejected with an AssertionError instead
        of surfacing symspell's StopIteration."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2})])

        with pytest.raises(AssertionError):
            ra.wordSegmentation("میںنے", maxSegmentLength=0)

        with pytest.raises(AssertionError):
            ra.wordSegmentation("میںنے", maxSegmentLength=-1)

    def testWordSegmentationPreservesInputUnderMaxSegmentLength(self):
        """Verify the input-plus-spaces invariant holds at every ceiling."""
        ra = RomanAlfaz([Vocabulary({"میں": 3, "نے": 2, "کھایا": 1})])

        phrase = "مِیںنےکھایا"

        for ceiling in (1, 2, 3, 50):
            result = ra.wordSegmentation(phrase, maxSegmentLength=ceiling)
            assert result is None or result.replace(" ", "") == phrase

    def testRecompileFailureLeavesArabicSegmentationIndexIntact(self):
        """A recompile that fails mid-build leaves the previously committed
        segmentation index intact."""
        v1 = Vocabulary({"میں": 3, "نے": 2})
        ra = RomanAlfaz([v1])
        assert ra.wordSegmentation("میںنے") == "میں نے"

        bad = Vocabulary({"abc": 1})  # Latin chars are outside the Arabic->Roman map
        with pytest.raises(AssertionError):
            ra.addVocabulary(bad)

        assert ra.wordSegmentation("میںنے") == "میں نے"

    def testRomanWordLengthStatsForKnownVocabulary(self):
        """Verify min/max roman word length are computed correctly for a known vocabulary."""
        ra = RomanAlfaz(
            [Vocabulary({"کتاب": 10, "ضرورت": 2, "وزیر": 3, "دنیا": 5})],
            includeBuiltIn=False,
        )
        # roman encodings: کتاب->KTAB(4), ضرورت->ZRORT(5), وزیر->WZYR(4), دنیا->DNYA(4)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 5

    def testRomanWordLengthStatsEmptyEngine(self):
        """Verify min/max roman word length are None for an engine with no vocabularies."""
        ra = RomanAlfaz(vocabularies=[], includeBuiltIn=False)
        assert ra.minRomanWordLength is None
        assert ra.maxRomanWordLength is None

    def testRomanWordLengthStatsRefreshOnMutation(self):
        """Verify min/max roman word length update when an attached vocabulary is mutated."""
        v = Vocabulary({"کتاب": 10})  # KTAB(4)
        ra = RomanAlfaz([v], includeBuiltIn=False)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 4
        # Adding a longer roman word: ضرورت -> ZRORT(5)
        v.add("ضرورت", 2)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 5

    def testRomanWordLengthStatsRefreshOnRemoveVocabulary(self):
        """Verify min/max roman word length update when a vocabulary is removed."""
        v1 = Vocabulary({"کتاب": 10})  # KTAB(4)
        v2 = Vocabulary({"ضرورت": 2})  # ZRORT(5)
        ra = RomanAlfaz([v1, v2], includeBuiltIn=False)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 5
        ra.removeVocabulary(v2)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 4

    def testRomanWordLengthStatsHomonymSharingRomanKey(self):
        """Verify min/max roman word length are correct when arabic words share a roman key."""
        v1 = Vocabulary({"کرون": 10, "کتاب": 5})  # KRON(4), KTAB(4)
        v2 = Vocabulary({"کروں": 20, "ضرورت": 3})  # KRON(4), ZRORT(5)
        ra = RomanAlfaz([v1, v2], includeBuiltIn=False)
        # Aggregate roman keys: KRON(4) [کرون+کروں homonyms], KTAB(4), ZRORT(5)
        # min/max over the unique roman keys: min=4, max=5, unaffected by homonym count
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 5

    def testRecompileFailureLeavesRomanWordLengthStatsIntact(self):
        """A recompile that fails mid-build leaves the previously committed stats intact."""
        v1 = Vocabulary({"کتاب": 10})  # KTAB(4)
        ra = RomanAlfaz([v1], includeBuiltIn=False)
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 4
        bad = Vocabulary({"abc": 1})  # Latin chars are outside the Arabic->Roman map
        with pytest.raises(AssertionError):
            ra.addVocabulary(bad)
        # The failed build must not clobber the previously consistent statistics
        assert ra.minRomanWordLength == 4
        assert ra.maxRomanWordLength == 4

    def testSuggestOutputIsInvariantAcrossHashSeeds(self):
        """suggest() returns an identical one-edit tier under different hash seeds.

        Candidate selection must be ranked by dictionary frequency rather than
        left in arrival order: arrival order follows set iteration, which
        follows PYTHONHASHSEED, so an order-dependent cut changes the returned
        words between processes. Seed 12345 and seed 0 diverged under the old
        arrival-order truncation.
        """
        assert _suggestTier1UnderSeed("0") == _suggestTier1UnderSeed("12345")

    def testSuggestKeepsHighFrequencyMatchesWhenTruncating(self):
        """Truncation keeps the most frequent candidates and discards none.

        For 'aa' the two highest-frequency one-edit candidates are یک (AYK) and
        یہ (YH). The old arrival-order cut dropped them depending on the seed;
        frequency-ranked selection keeps both. Seed 12345 is used because the
        arrival-order cut dropped these two under it.
        """
        encodedRomans = {item["encodedRoman"] for item in _suggestTier1UnderSeed("12345")}
        assert "AYK" in encodedRomans
        assert "YH" in encodedRomans

    def testSuggestArabicScriptReturnsExactMatch(self):
        """suggest() with Script.ARABIC looks the word up in the arabic dictionary."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        exact, oneEdit, twoEdit = ra.suggest("کتاب", script=Script.ARABIC)

        assert exact == [
            Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=10)
        ]
        assert oneEdit == []
        assert twoEdit == []

    def testSuggestArabicScriptFoldsSurfaceVariants(self):
        """An arabic query in a different surface form still matches the stored word."""
        # Stored in base KAF form; normalization folds both spellings to one key.
        ra = RomanAlfaz([Vocabulary({"كتاب": 10})], includeBuiltIn=False)

        exact, _, _ = ra.suggest("كتاﺐ", script=Script.ARABIC)

        assert exact == [
            Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=10)
        ]

    def testSuggestArabicScriptSumsFrequenciesOfSurfaceForms(self):
        """Surface forms that normalize alike share one entry with summed frequency."""
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v], includeBuiltIn=False)
        v.add("كتاﺐ", 3)

        exact, _, _ = ra.suggest("كتاﺐ", script=Script.ARABIC)

        assert exact == [
            Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=13)
        ]

    def testSuggestArabicScriptOneEditTier(self):
        """A one-edit miss on the arabic side lands in the second tier."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        exact, oneEdit, _ = ra.suggest("تاب", script=Script.ARABIC)

        assert exact == []
        assert oneEdit == [
            Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=10)
        ]

    def testSuggestOrdersTiedArabicSuggestionsAlphabetically(self):
        """Tied-frequency arabic suggestions order by the Urdu alphabet.

        پا (PEH+ALEF) and ثا (THEH+ALEF) share frequency 5, and the query تا
        is one substitution from each, so both land in the one-edit tier tied
        on frequency. Code point puts ثا first (U+062B < U+067E), but Urdu
        alphabetical order puts پا first (PEH ranks 5, THEH ranks 9). The
        collation tiebreak must yield the Urdu order.
        """
        ra = RomanAlfaz([Vocabulary({"پا": 5, "ثا": 5})], includeBuiltIn=False)

        _, oneEdit, _ = ra.suggest("تا", script=Script.ARABIC)

        assert oneEdit == [
            Suggestion(arabic="پا", encodedRoman="PA", frequency=5),
            Suggestion(arabic="ثا", encodedRoman="SA", frequency=5),
        ]

    def testSuggestWrongScriptInputYieldsEmpty(self):
        """Input in the other script yields empty tiers instead of an error."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        assert ra.suggest("kitab", script=Script.ARABIC) == ([], [], [])
        assert ra.suggest("کتاب", script=Script.ROMAN) == ([], [], [])

    def testSuggestArabicScriptEmptyEngineYieldsEmpty(self):
        """An engine with no vocabularies returns empty tiers on the arabic pathway."""
        ra = RomanAlfaz(vocabularies=[], includeBuiltIn=False)

        assert ra.suggest("کتاب", script=Script.ARABIC) == ([], [], [])

    def testSuggestRejectsNonEnumScriptArgument(self):
        """A script argument that is not a Script member is rejected, not coerced."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        with pytest.raises(AssertionError):
            ra.suggest("کتاب", script="arabic")
        with pytest.raises(AssertionError):
            ra.suggest("کتاب", script=None)

    def testSuggestDefaultScriptIsRoman(self):
        """Omitting script keeps the roman pathway: results are identical."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        assert ra.suggest("kitab") == ra.suggest("kitab", script=Script.ROMAN)

    def testGetExactMatchesScriptArgument(self):
        """getExactMatches() forwards script to the arabic pathway."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        assert ra.getExactMatches("کتاب", script=Script.ARABIC) == [
            Suggestion(arabic="کتاب", encodedRoman="KTAB", frequency=10)
        ]

    def testGetBestMatchScriptArgument(self):
        """getBestMatch() returns the arabic pathway's best match, or None."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)

        assert ra.getBestMatch("کتاب", script=Script.ARABIC) == Suggestion(
            arabic="کتاب", encodedRoman="KTAB", frequency=10
        )
        assert ra.getBestMatch("قلم", script=Script.ARABIC) is None

    def testGetBestMatchDefaultScriptIsRoman(self):
        """getBestMatch() without script keeps the roman pathway."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])

        assert ra.getBestMatch("kitab") == ra.getBestMatch("kitab", script=Script.ROMAN)

    def testDefaultEngineInstallsBundledArtifact(self, monkeypatch):
        """The default cold start installs the bundled artifact, not a rebuild.

        Catches: the default path silently regressing to the rebuild path
        (canary), or the artifact installing state that diverges from a full
        rebuild (structural equality plus identical suggest output).
        """
        calls: list = []

        # The test module's ``loadDefaultIndex`` binding is the real loader:
        # the patch below rebinds only the attribute on romanalfaz.engine.
        def countingLoader(symPath):
            calls.append(symPath)
            return loadDefaultIndex(symPath)

        monkeypatch.setattr("romanalfaz.engine.loadDefaultIndex", countingLoader)
        ra = RomanAlfaz()
        assert len(calls) == 1

        monkeypatch.setattr("romanalfaz.engine.loadDefaultIndex", lambda symPath: None)
        rebuild = RomanAlfaz()

        assert ra.romanUrduSymSpell.words == rebuild.romanUrduSymSpell.words
        assert ra.romanUrduSymSpell.deletes == rebuild.romanUrduSymSpell.deletes
        assert ra.arabicUrduSymSpell.words == rebuild.arabicUrduSymSpell.words
        assert ra.arabicUrduSymSpell.deletes == rebuild.arabicUrduSymSpell.deletes
        assert ra._reverseMapping == rebuild._reverseMapping
        assert ra.minRomanWordLength == rebuild.minRomanWordLength
        assert ra.maxRomanWordLength == rebuild.maxRomanWordLength

        def suggestTriples(engine, word, **kwargs):
            return [
                [(item.arabic, item.encodedRoman, item.frequency) for item in tier]
                for tier in engine.suggest(word, **kwargs)
            ]

        for word in ["hai", "ulloo", "shukriya", "namaz", "kitab"]:
            assert suggestTriples(ra, word) == suggestTriples(rebuild, word)
        assert suggestTriples(ra, "کتاب", script=Script.ARABIC) == suggestTriples(
            rebuild, "کتاب", script=Script.ARABIC
        )

    def testArtifactPathPreservesObserverContract(self):
        """Mutation-driven deltas work on an artifact-installed engine.

        Catches: the artifact path breaking the observer contract, or an
        index that ignores mutations after install, or a detach that strips
        built-in words along with the custom vocabulary.
        """
        ra = RomanAlfaz()
        assert ra.vocabularies == ()  # built-in is seed state, never attached
        vocab = Vocabulary({"کتاب": 10})
        ra.addVocabulary(vocab)
        assert len(ra.vocabularies) == 1

        word = _firstBundledWord()
        assert ra.hasWord(word)  # built-in word indexed from the artifact
        # ATK (اٹک) is outside the built-in, so the flip is driven purely by
        # the custom vocabulary's contribution.
        vocab.add("اٹک", 3)
        assert ra.hasWord("اٹک")  # custom mutation lands through the delta
        vocab.remove("اٹک")
        assert not ra.hasWord("اٹک")

        ra.removeVocabulary(vocab)
        assert ra.vocabularies == ()
        assert ra.hasWord(word)  # base unaffected by the detach

    def testReAddingAttachedVocabularyDoesNotRebuild(self):
        """Re-adding an attached vocabulary is a no-op: no rebuild, no churn.

        Catches: the guard semantics regressing — a duplicate addVocabulary
        call must not attach a second callback or fire a second delta.
        """
        ra = RomanAlfaz()
        vocab = Vocabulary({"کتاب": 5})
        calls = []
        original = RomanAlfaz._recompileLookup

        def counting(self):
            calls.append(1)
            return original(self)

        with patch.object(RomanAlfaz, "_recompileLookup", counting):
            ra.addVocabulary(vocab)
            ra.addVocabulary(vocab)

        assert calls == []
        assert len(ra.vocabularies) == 1
        assert len(vocab.onChangeCallbacks) == 1

    def testInstallFailureFallsBackToRebuild(self, monkeypatch):
        """A corrupt artifact payload degrades to the full rebuild, never an error.

        Catches: install-time exceptions escaping to the caller instead of the
        designed silent fallback.
        """
        monkeypatch.setattr(
            "romanalfaz.engine.loadDefaultIndex",
            lambda symPath: _IndexArtifact(
                romanBlob=b"not-a-pickle",
                arabicBlob=b"not-a-pickle",
                reverseMapping=defaultdict(set),
                minRomanWordLength=None,
                maxRomanWordLength=None,
            ),
        )

        ra = RomanAlfaz()

        assert ra.hasWord("کتاب")
        exact, _, _ = ra.suggest("kitab")
        assert exact

    def testArtifactLoaderConsultedOnlyWhenBuiltInIncluded(self, monkeypatch):
        """The bundled artifact is consulted exactly when the built-in is included.

        Catches: the artifact path leaking into includeBuiltIn=False
        constructions, or a built-in seed that skips the artifact when
        included.
        """
        calls: list = []
        monkeypatch.setattr(
            "romanalfaz.engine.loadDefaultIndex",
            lambda symPath: calls.append(symPath),
        )

        RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})], includeBuiltIn=False)
        assert calls == []

        RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})])
        assert len(calls) == 1

    def testArtifactEnginesAreIndependentInOneProcess(self):
        """Two default engines share no mutable state.

        Catches: artifact state (dictionaries, reverse mapping) shared across
        instances; a mutation in one engine must not leak into another.
        """
        first = RomanAlfaz()
        second = RomanAlfaz()
        before = second.suggest("aa")

        # The artifact payload must not alias mutable state across engines:
        # each install builds fresh dictionaries and a fresh reverse mapping.
        assert first._reverseMapping is not second._reverseMapping
        assert first.romanUrduSymSpell.words is not second.romanUrduSymSpell.words
        assert first.arabicUrduSymSpell.words is not second.arabicUrduSymSpell.words

        # The built-in is frozen seed state with no mutation surface, so the
        # only mutation channel is a custom vocabulary attached to one engine.
        vocab = Vocabulary({"کتاب": 10})
        first.addVocabulary(vocab)
        vocab.add("دنیا", 3)

        assert second.suggest("aa") == before

    @pytest.mark.parametrize("seed", ["0", "12345"])
    def testSuggestOutputIsInvariantAcrossPathsUnderSeeds(self, seed):
        """The artifact path and the rebuild path agree under a fixed seed.

        Catches: path-dependent output (ordering, truncation) that would make
        the cold-start fast path observable. The existing cross-seed test
        stays untouched; this one pins artifact == fallback per seed.
        """
        assert _suggestTier1UnderSeed(seed) == _suggestTier1UnderSeed(
            seed, forceFallback=True
        )


# ******************************************************************************
class TestContributionProjection:
    def testProjectionMatchesPipelineValues(self):
        c = _projectCounter(Counter({"کتاب": 10, "ضرورت": 2}))
        assert c.romanFreq["KTAB"] == 10
        assert c.romanFreq["ZRORT"] == 2
        assert c.rm2ar["KTAB"]["کتاب"] == 10
        assert (c.minLen, c.maxLen) == (4, 5)
        assert sum(c.arabicFreq.values()) == 12

    def testProjectionSumsNormalizeCollisions(self):
        c = _projectCounter(Counter({"کتاب": 10, "كتاب": 5}))  # positional variants fold
        assert list(c.arabicFreq.values()) == [15]
        assert c.romanFreq["KTAB"] == 15
        assert c.rm2ar["KTAB"] == {"کتاب": 10, "كتاب": 5}  # raw forms stay distinct

    def testProjectionEmptyCounter(self):
        c = _projectCounter(Counter())
        assert not c.romanFreq and not c.arabicFreq
        assert c.minLen is None and c.maxLen is None

    def testProjectionAssertionNamesUnmappedWord(self):
        with pytest.raises(AssertionError, match="abc"):
            _projectCounter(Counter({"abc": 1}))

    def testProjectionIsDeterministic(self):
        counter = Counter({"کتاب": 10, "ضرورت": 2})
        assert _projectCounter(counter) == _projectCounter(counter)


# ******************************************************************************
class TestDeltaMutations:
    def testMutationDeltaMatchesFullRebuild(self):
        """A mutation's delta state equals a fresh full rebuild of the same counters."""
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v])
        v.add("دنیا", 3)                       # delta path applies automatically
        before = _deltaStructures(ra)
        ra._recompileLookup()                  # oracle: full rebuild from current counters
        assert _deltaStructures(ra) == before

    def testZeroAggregateDeletionRemovesWord(self):
        """Removing the last contributor deletes the word instead of leaving zero frequency."""
        v = Vocabulary({"کلام": 5})
        ra = RomanAlfaz([v], includeBuiltIn=False)
        assert ra.hasWord("کلام")
        v.remove("کلام")
        assert not ra.hasWord("کلام")
        assert "KLAM" not in ra.romanUrduSymSpell.words
        # the verified cosmetic divergence exists internally, queries unaffected
        assert any(not lst for lst in ra.romanUrduSymSpell.deletes.values())

    def testDecrementsPreserveSharedKeyAggregates(self):
        """A shared roman key survives a decrement while another contributor remains."""
        v1 = Vocabulary({"کتاب": 10})
        v2 = Vocabulary({"کتاب": 5})
        ra = RomanAlfaz([v1, v2], includeBuiltIn=False)
        assert ra.romanUrduSymSpell.words["KTAB"] == 15
        v2.remove("کتاب")
        assert ra.romanUrduSymSpell.words["KTAB"] == 10   # v1 still contributes; key survives
        v1.remove("کتاب")
        assert "KTAB" not in ra.romanUrduSymSpell.words   # last contributor gone; key deleted

    def testSetCompletedIsNoOpForIndex(self):
        """A completion toggle fires a notification but changes no index structure."""
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v])
        before = _deltaStructures(ra)
        v.setCompleted("کتاب", True)                      # real toggle; fires notification
        assert _deltaStructures(ra) == before             # empty delta

    def testUnmappedCharMutationLeavesStateIntact(self):
        """An unmapped word raises from the mutation with the prior engine state intact."""
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v], includeBuiltIn=False)
        with pytest.raises(AssertionError, match="abc"):
            v.add("abc", 1)                               # pre-pass raises; nothing applied
        assert ra.romanUrduSymSpell.words["KTAB"] == 10
        assert ra.hasWord("کتاب")
        # poisoned counter re-raises (today's semantics)
        with pytest.raises(AssertionError):
            v.add("دوسرا", 1)

    def testAddVocabularyInvalidLeavesVocabUnattached(self):
        """An invalid vocabulary raises before attachment: no tracking, no callback, no churn."""
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})], includeBuiltIn=False)
        bad = Vocabulary({"abc": 1})
        with pytest.raises(AssertionError, match="abc"):
            ra.addVocabulary(bad)
        assert bad not in ra.vocabularies
        assert bad.onChangeCallbacks == []
        assert ra.romanUrduSymSpell.words["KTAB"] == 10


# ******************************************************************************
class TestBuiltInSeeding:
    def testIncludeBuiltInFalseYieldsEmptyEngine(self):
        """includeBuiltIn=False with no customs yields a genuinely empty engine."""
        ra = RomanAlfaz(includeBuiltIn=False)
        assert ra.vocabularies == ()
        assert len(ra.romanUrduSymSpell.words) == 0
        assert ra.minRomanWordLength is None
        assert ra.hasWord("کتاب") is False
        assert ra.wordSegmentation("میںنے") is None

    def testEmptyListSeedsBuiltInInternally(self):
        """An empty custom list seeds the built-in, which never appears in vocabularies."""
        ra = RomanAlfaz([])
        assert ra.vocabularies == ()                     # built-in never exposed
        assert "KY" in ra.romanUrduSymSpell.words        # but its words are indexed
        exact, _, _ = ra.suggest("kya")
        assert exact

    def testListConstructionSeedsBuiltInAdditively(self):
        """Baseline content passed as a custom vocabulary composes additively with the base."""
        base = RomanAlfaz()
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])
        assert ra.romanUrduSymSpell.words["KTAB"] == base.romanUrduSymSpell.words["KTAB"] + 10

    def testBuiltInCounterRetainedForOracle(self):
        """The base word data is retained engine-internally for the full-rebuild oracle."""
        ra = RomanAlfaz()
        assert ra._builtInCounter is not None
        assert sum(ra._builtInCounter.values()) > 0

    def testSeedFailureRaisesDictionaryNotFoundError(self, monkeypatch):
        """A failing bundled-vocabulary load raises DictionaryNotFoundError; the flag skips it."""
        def boom(*args, **kwargs):
            raise OSError("missing")
        monkeypatch.setattr(Vocabulary, "load", boom)
        with pytest.raises(DictionaryNotFoundError):
            RomanAlfaz()
        RomanAlfaz(includeBuiltIn=False)                 # the flag skips the load entirely

    def testFallbackSeedMatchesArtifactSeed(self):
        """The fallback compile and the artifact install produce equal seed state."""
        # Scoped stub: only the fallback construction must skip the artifact;
        # a whole-test patch would build both engines via the fallback.
        with patch("romanalfaz.engine.loadDefaultIndex", lambda symPath: None):
            fallback = RomanAlfaz()
        artifact = RomanAlfaz()
        assert _deltaStructures(fallback) == _deltaStructures(artifact)


# ******************************************************************************
class TestDeltaEquivalence:
    """Equivalence hardening for the delta machinery (Tasks 2–3).

    Hardening tests against landed code: every test here pins behavior the
    delta path must preserve, and a failure is a defect in the machinery,
    not a test to adjust.
    """

    def testBackboneCollisionPoolIsNonEmpty(self):
        """The backbone pool must actually collide with built-in keys.

        Review Focus 1 (custom words sharing a roman key with the built-in)
        is only exercised when at least one pool word's roman key exists in
        the default engine's index.
        """
        default = RomanAlfaz()
        poolKeys = set(_projectCounter(Counter(BACKBONE_WORD_POOL)).romanFreq)
        assert poolKeys & set(default.romanUrduSymSpell.words)

    def testRandomizedSequencesMatchDeltaOracle(self):
        """Seeded mutation sequences stay equal to the full-rebuild oracle.

        Covers every construction configuration (built-in on/off × artifact/
        fallback seeding) and operation kind (add/remove/replace/
        setCompleted, attach/detach). After every operation the delta state
        must equal a fresh ``_recompileLookup`` rebuild — structurally (empty
        delete lists normalized away) and in exact user-visible output.
        Runtime budget: ~5–6 s (oracle rebuilds with the built-in cost
        ~125 ms each; custom-only sequences are cheap).
        """
        for seed in BACKBONE_SEEDS:
            for includeBuiltIn in (True, False):
                for forceFallback in (True, False):
                    _runBackboneSequence(seed, includeBuiltIn, forceFallback)

    def testMutationSequencesNeverRecompile(self):
        """No mutation of any kind routes through the full-rebuild oracle.

        Pins the cost guarantee: without this canary, a future edit could
        silently revert mutations to full rebuilds while every equivalence
        test still passes (they compare states, not call counts).
        """
        calls: list = []
        for includeBuiltIn in (True, False):
            calls.clear()
            with patch.object(
                RomanAlfaz, "_recompileLookup", lambda self: calls.append(1)
            ):
                vocab = Vocabulary({"کتاب": 10})
                engine = RomanAlfaz(includeBuiltIn=includeBuiltIn)
                engine.addVocabulary(vocab)
                vocab.add("دنیا", 3)
                vocab.setCompleted("کتاب", True)
                vocab.replace("کتاب", "كتاب")
                vocab.remove("دنیا")
                engine.removeVocabulary(vocab)
            assert calls == [], f"a mutation recompiled at includeBuiltIn={includeBuiltIn}"

    def testEmptyDeleteListsDoNotAffectQueries(self):
        """Deletion's leftover empty delete lists stay query-invisible.

        Verified symspellpy behavior: delete_dictionary_entry prunes the word
        from delete-variant lists but leaves empty lists behind. Queries must
        match a never-built engine exactly despite the cosmetic internal
        divergence (the backbone normalizes it away structurally; this guard
        pins that queries never see it).
        """
        empty = RomanAlfaz(includeBuiltIn=False)
        ra = RomanAlfaz([Vocabulary({"کلام": 5})], includeBuiltIn=False)
        ra.vocabularies[0].remove("کلام")
        # precondition: the cosmetic divergence actually exists
        assert any(not lst for lst in ra.romanUrduSymSpell.deletes.values())
        for query in ("klam", "kalam", "kitab", "aa"):
            assert ra.suggest(query, distance=2) == empty.suggest(query, distance=2)
        assert (
            ra.wordSegmentation(BACKBONE_SEGMENTATION_PHRASE)
            == empty.wordSegmentation(BACKBONE_SEGMENTATION_PHRASE)
        )

    @pytest.mark.parametrize("includeBuiltIn", [True, False])
    def testLengthStatsTrackOracleAcrossCombinations(self, includeBuiltIn):
        """min/max stats equal the oracle's across base+custom combinations.

        Covers the includeBuiltIn=False case where base stats are None: the
        stats must follow the custom snapshots alone, in both directions
        (longest word added, then removed; vocabulary detached).
        """
        engine = RomanAlfaz(includeBuiltIn=includeBuiltIn)
        vocab = Vocabulary({"کتاب": 10})
        engine.addVocabulary(vocab)

        def checkStatsAgainstOracle():
            stats = (engine.minRomanWordLength, engine.maxRomanWordLength)
            engine._recompileLookup()
            assert (engine.minRomanWordLength, engine.maxRomanWordLength) == stats

        checkStatsAgainstOracle()  # base + custom
        vocab.add("ضرورت", 4)      # ZRORT (5) — longer than KTAB (4)
        checkStatsAgainstOracle()
        vocab.remove("کتاب")
        checkStatsAgainstOracle()
        engine.removeVocabulary(vocab)
        checkStatsAgainstOracle()  # base alone — or None stats without it

    def testDeleteLongestWordKeepsLookupsCorrect(self):
        """Deleting the longest word rescans the length bound; lookups stay correct.

        Verified symspellpy behavior: delete_dictionary_entry rescans the
        maximum word length in O(N) only when the deleted word was the
        longest. A stale bound would silently prune lookups.
        """
        v = Vocabulary({"کتاب": 10, "ضرورت": 4})
        ra = RomanAlfaz([v], includeBuiltIn=False)
        v.remove("ضرورت")  # ZRORT (5) was the longest key
        exact, _, _ = ra.suggest("ktab", distance=1)
        assert any(item.arabic == "کتاب" for item in exact)
        assert ra.hasWord("کتاب")
        assert not ra.hasWord("ضرورت")

    def testMutationOutputIsInvariantAcrossHashSeeds(self):
        """Delta-mutation output is identical under different hash seeds.

        Extends the read-only seed-invariance pins to the mutation path: the
        child engine attaches a vocabulary and mutates it (add/replace/remove)
        before querying, so set-expansion order under PYTHONHASHSEED is
        exercised through the delta path, not just reads.
        """
        assert _mutationQueryUnderSeed("0") == _mutationQueryUnderSeed("12345")

    @pytest.mark.parametrize("seed", ["0", "12345"])
    def testMutationOutputIsPathInvariantUnderSeeds(self, seed):
        """Artifact-seeded and fallback-seeded engines agree after identical mutations."""
        assert _mutationQueryUnderSeed(seed) == _mutationQueryUnderSeed(
            seed, forceFallback=True
        )


# ******************************************************************************
class TestBuildDefaultIndexArtifact:
    """The engine-side builder that compiles a vocabulary file into RAIF
    container bytes for the build-index command."""

    def testBuildProducesValidContainer(self, tmp_path):
        """Built bytes carry the RAIF magic and a header matching the source.

        Catches: the builder hashing the wrong bytes (e.g. the path string
        instead of the file content) or miscounting the vocabulary.
        """
        symPath = _smallSymFixture(tmp_path)

        data = _buildDefaultIndexArtifact(symPath)

        assert data.startswith(MAGIC)
        header = readHeader(data)
        assert header is not None
        assert header["symSha256"] == hashlib.sha256(symPath.read_bytes()).hexdigest()
        assert header["wordCount"] == 3

    def testBuildRoundTripsThroughLoader(self, tmp_path):
        """A built container loads back with non-empty dictionaries and map.

        Catches: builder output that serializes but loadArtifact cannot
        consume (payload key drift, empty blobs).
        """
        symPath = _smallSymFixture(tmp_path)
        raifPath = tmp_path / "small.raif"

        raifPath.write_bytes(_buildDefaultIndexArtifact(symPath))
        state = loadArtifact(raifPath, symPath)

        assert state is not None
        assert state.romanBlob
        assert state.arabicBlob
        assert state.reverseMapping
