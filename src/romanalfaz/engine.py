# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
"""
The :py:mod:`romanalfaz.engine` module contains the transliteration implementation logic
for the romanalfaz package.
"""

# ******************************************************************************
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from enum import Enum
from functools import partial
from itertools import chain
from pathlib import Path
from typing import NamedTuple

from editdistpy import damerau_osa
from symspellpy import SymSpell, Verbosity
from symspellpy.abstract_distance_comparer import AbstractDistanceComparer
from symspellpy.editdistance import DistanceAlgorithm, EditDistance
from symspellpy.suggest_item import SuggestItem

from ._indexartifact import loadDefaultIndex, serializeDefaultIndex
from .algorithm import tafseerUrduAr2Rm, tafseerUrduRm2Rm
from .collation import urduSpellCollationKey
from .exceptions import DictionaryNotFoundError
from .urduspell import normalize


# ******************************************************************************
class Script(Enum):
    """Selects the script a suggestion lookup runs against.

    Each member routes :py:meth:`RomanAlfaz.suggest` (and its helpers
    :py:meth:`RomanAlfaz.getExactMatches` and :py:meth:`RomanAlfaz.getBestMatch`)
    to the dictionary keyed on that script:

    * ``ROMAN``: roman-script input, looked up in the encoded-roman dictionary.
    * ``ARABIC``: arabic-script input, looked up in the normalized arabic
      dictionary.
    """

    ROMAN = "roman"
    ARABIC = "arabic"


# ******************************************************************************
def _getDefaultWordsFilename() -> str:
    """Resolves the absolute path to the bundled 'UrduWords5k.sym' file."""

    # Construct the relative path to the words file, assuming it resides
    # in the same directory as this module.
    wordsFilePath = Path(__file__).parent / "UrduWords5k.sym"

    # Resolve any symbolic links or relative components and convert back to a string.
    return str(wordsFilePath.resolve())


# ******************************************************************************
class _Contribution(NamedTuple):
    """One vocabulary's projection through the index-build pipeline.

    The per-vocabulary snapshot the delta machinery diffs against: it holds
    the same normalized arabic frequencies, roman frequencies, homonym map,
    and roman word-length statistics the aggregate rebuild computes, scoped
    to a single vocabulary's counter.
    """

    arabicFreq: Counter[str]
    """(Counter[str]): Normalized arabic word to summed frequency."""
    romanFreq: Counter[str]
    """(Counter[str]): Encoded roman word to summed frequency."""
    rm2ar: defaultdict[str, dict[str, int]]
    """(defaultdict[str, dict[str, int]]): Encoded roman word to
    {arabic variant: frequency}."""
    minLen: int | None
    """(int | None): Shortest encoded roman word length; None when empty."""
    maxLen: int | None
    """(int | None): Longest encoded roman word length; None when empty."""


# ******************************************************************************
def _projectCounter(counter: Counter[str]) -> _Contribution:
    """Projects one vocabulary's word counter through the index pipeline.

    Applies the same steps as the aggregate rebuild — normalized arabic
    frequency accumulation, arabic-to-roman encoding with the unmapped-
    character assertion, homonym tracking, and roman word-length statistics
    — scoped to a single counter, so a per-vocabulary contribution equals
    that vocabulary's slice of the aggregate rebuild.

    Args:
        counter (Counter[str]): The vocabulary's raw arabic words and
            frequencies.

    Returns:
        _Contribution: The projected frequencies, homonym map, and length
        statistics; an empty counter yields empty projections and None
        statistics.

    Raises:
        AssertionError: If a word contains characters outside the
            Arabic->Roman encoding map. The assertion message names the
            offending word.

    Example:
        >>> from collections import Counter
        >>> from romanalfaz.engine import _projectCounter
        >>> _projectCounter(Counter({"کتاب": 10})).romanFreq["KTAB"]
        10
    """
    arabicFreq: Counter[str] = Counter()
    romanFreq: Counter[str] = Counter()
    rm2ar: defaultdict[str, dict[str, int]] = defaultdict(dict)
    minLen: int | None = None
    maxLen: int | None = None

    for arWord, freq in counter.items():
        # STAGE 2b mirror: distinct surface forms that normalize to the same
        # key have their frequencies summed.
        arabicFreq[normalize(arWord)] += freq

        # STAGE 3 mirror: encode to the roman representation, fencing words
        # with characters outside the map.
        encRomanWord, undef = tafseerUrduAr2Rm(arWord)
        assert undef == 0, f"{undef} unmapped character(s) in word {arWord!r}"

        romanFreq[encRomanWord] += freq

        # STAGE 3 mirror: min/max encoded-roman word lengths. Homonyms
        # (multiple arabic words sharing one roman key) repeat the same
        # length, so this is correct per-arabic-word as well as per-roman-key.
        romanWordLength = len(encRomanWord)
        if minLen is None or romanWordLength < minLen:
            minLen = romanWordLength
        if maxLen is None or romanWordLength > maxLen:
            maxLen = romanWordLength

        # STAGE 3 mirror: record or increment the arabic variant bound to
        # this roman word.
        if arWord not in rm2ar[encRomanWord]:
            rm2ar[encRomanWord][arWord] = 0
        rm2ar[encRomanWord][arWord] += freq

    return _Contribution(arabicFreq, romanFreq, rm2ar, minLen, maxLen)


# ******************************************************************************
def _buildDefaultIndexArtifact(symPath: Path) -> bytes:
    """Compiles a vocabulary file into precompiled index artifact bytes.

    Builds the engine state for ``symPath`` exactly the way the default cold
    start would, then serializes it into a RAIF container: both symspellpy
    dictionaries, the reverse mapping, and the roman word-length statistics.
    The container's header hashes ``symPath``'s content, so the artifact is
    only accepted while it matches the vocabulary file it was built from.

    The engine is constructed with ``includeBuiltIn=False``: the builder
    compiles only the given file, and seeding the built-in would
    double-count the bundled word list.

    Args:
        symPath (Path): The vocabulary file to compile.

    Returns:
        bytes: The complete RAIF container, ready to be written to a
        ``.raif`` file.

    Raises:
        OSError: If ``symPath`` cannot be read.
        ValueError: If a frequency field is not an integer.
        AssertionError: If the vocabulary contains words outside the
            romanization map, or a dictionary blob is not bytes.
    """
    vocab = Vocabulary.load(str(symPath))
    ra = RomanAlfaz(vocabularies=[vocab], includeBuiltIn=False)
    romanBlob = ra.romanUrduSymSpell.save_pickle(to_bytes=True)
    arabicBlob = ra.arabicUrduSymSpell.save_pickle(to_bytes=True)
    assert isinstance(romanBlob, bytes) and isinstance(arabicBlob, bytes)
    return serializeDefaultIndex(
        symBytes=symPath.read_bytes(),
        romanBlob=romanBlob,
        arabicBlob=arabicBlob,
        reverseMapping=ra._reverseMapping,
        minRomanWordLength=ra.minRomanWordLength,
        maxRomanWordLength=ra.maxRomanWordLength,
        wordCount=len(vocab.counter),
    )


# ******************************************************************************
class _FastDamerauOsaComparer(AbstractDistanceComparer):
    """Fast Damerau-Osa edit distance with the ``editdistpy`` import hoisted.

    Mirrors symspellpy's ``DamerauOsaFast`` but binds ``editdistpy.damerau_osa``
    once at module import instead of re-importing it on every distance call,
    which removes the per-call import machinery from the suggest hot path.
    ``editdistpy`` is a hard dependency (``symspellpy[editdistpy]``), so the
    import is unconditional. The algorithm and its results are unchanged.
    """

    def distance(self, string_1: str | None, string_2: str | None, max_distance: int) -> int:
        """Computes the Damerau-Levenshtein optimal string alignment edit
        distance between two strings.

        Args:
            string_1: One of the strings to compare.
            string_2: The other string to compare.
            max_distance: The maximum distance that is of interest.

        Returns:
            -1 if the distance is greater than the max_distance, 0 if the strings
            are equivalent, otherwise a positive number whose magnitude
            increases as difference between the strings increases.
        """
        return damerau_osa.distance(string_1, string_2, max_distance)


# ******************************************************************************
def _newEditDistance() -> EditDistance:
    """Builds the edit-distance comparer used by every SymSpell engine.

    symspellpy 6.10 switched its default to the pure-Python DAMERAU_OSA, so the
    engine pins the fast algorithm explicitly. Each SymSpell construction site
    asks for a fresh wrapper around :class:`_FastDamerauOsaComparer` (fast
    Damerau-Osa via ``editdistpy``, import hoisted to module scope).

    Returns:
        EditDistance: A new edit-distance wrapper around the fast comparer.
    """
    return EditDistance(DistanceAlgorithm.USER_PROVIDED, comparer=_FastDamerauOsaComparer())


# ******************************************************************************
class Vocabulary:
    """Manages a collection of words with their frequencies and completion status.

    Mutation observation: every actual mutation fires change notifications
    to the callbacks registered in ``onChangeCallbacks``, the observer
    registration seam. ``RomanAlfaz`` uses it to attach and detach one
    per-vocabulary delta callback that applies the mutation's contribution
    difference to the live index; duplicate registrations are harmless —
    the extra firing diffs the snapshot against itself and changes nothing.
    """

    # --------------------------------------------------------------------------
    def __init__(self, data: dict[str, int] | None = None):
        """Initialize vocabulary with optional preloaded word counts.

        Args:
            data (dict[str, int], optional): Dictionary mapping words to their initial counts.

        Raises:
            AssertionError: If `data` contains a key that normalizes to empty,
                since such a key cannot represent a word, or if `data`
                contains a value that is not a positive integer, matching
                :py:meth:`add`'s count contract.
        """
        assert data is None or all(len(normalize(w)) > 0 for w in data), (
            "data keys must normalize to non-empty words"
        )
        assert data is None or all(
            isinstance(count, int) and count >= 1 for count in data.values()
        ), "data values must be positive integers"
        self.counter = Counter(data) if data else Counter()
        self.completed = set()
        self.onChangeCallbacks: list[Callable[[], None]] = []
        # Tracks whether the word list has changed since the last save/load.
        self._dirty = False

    # --------------------------------------------------------------------------
    def _notifyChanges(self):
        """Marks the vocabulary modified and triggers the attached callbacks.

        Every actual mutation funnels through this single convergence point,
        so the ``_dirty`` flag is committed here, before any callback runs.
        """
        self._dirty = True
        for callback in self.onChangeCallbacks:
            callback()

    # --------------------------------------------------------------------------
    def add(self, word: str, count: int = 1, isCompleted: bool = False):
        """Accumulate the count for a specific word.

        If the word exists, its current count increases by `count`.
        Otherwise, it is added with the specified count.

        Args:
            word (str): The word to add or update.
            count (int): Number of times to increment the word's frequency. Defaults to 1.
            isCompleted (bool): When True, the word is also marked as completed
                in the same mutation, so a completed word needs only this
                single call and a single change notification. Defaults to
                False, in which case the completion status is left untouched.

        Raises:
            AssertionError: If `word` is not a string, is empty, or normalizes
                to empty (e.g., a tatweel-only or diacritic-only string), since
                such a word cannot represent a word; if `count` is not a
                positive integer; or if `isCompleted` is not a boolean.
        """
        assert isinstance(word, str)
        assert len(word) > 0
        assert isinstance(count, int)
        assert count >= 1
        assert isinstance(isCompleted, bool)
        assert len(normalize(word)) > 0, "word must normalize to a non-empty word"

        self.counter[word] += count
        if isCompleted:
            self.completed.add(word)
        self._notifyChanges()

    # --------------------------------------------------------------------------
    def remove(self, word: str):
        """Remove a word from both the counter and completed set if present."""
        assert isinstance(word, str)
        assert len(word) > 0

        changed = False
        # Remove from frequency tracker only if it exists
        if word in self.counter:
            del self.counter[word]
            changed = True

        # Remove from completion status only if marked as complete
        if word in self.completed:
            self.completed.remove(word)
            changed = True

        if changed:
            self._notifyChanges()

    # --------------------------------------------------------------------------
    def replace(self, oldWord: str, newWord: str):
        """Swap an existing word with a new one while preserving its frequency and status.

        This is useful for correcting typos or updating terminology without losing data.

        Args:
            oldWord (str): The current word to be replaced.
            newWord (str): The replacement word.
        """
        assert isinstance(oldWord, str)
        assert isinstance(newWord, str)

        if oldWord in self.counter:
            # Retrieve the frequency of the old word before removal
            oldFreq = self.counter.pop(oldWord)

            # Capture the completion status before removal so it can be
            # re-applied through add's isCompleted argument
            wasCompleted = oldWord in self.completed
            self.completed.discard(oldWord)

            # Add the same frequency to the new word in a single mutation
            # carrying its completion status, firing exactly one notification
            self.add(newWord, oldFreq, isCompleted=wasCompleted)

    # --------------------------------------------------------------------------
    def setCompleted(self, word: str, isCompleted: bool):
        """Toggle a word's completion status.

        A no-op toggle (the word already holds the requested status) is a
        non-mutation: it neither marks the vocabulary modified nor fires
        change notifications.

        Args:
            word (str): The word to update.
            isCompleted (bool): True to mark as completed, False otherwise.
        """
        assert isinstance(word, str)
        assert len(word) > 0
        assert isinstance(isCompleted, bool)

        changed = False
        if isCompleted:
            if word not in self.completed:
                self.completed.add(word)
                changed = True
        else:
            # discard() prevents KeyError if the word wasn't in the set
            if word in self.completed:
                self.completed.discard(word)
                changed = True

        if changed:
            self._notifyChanges()

    # --------------------------------------------------------------------------
    def save(self, filename: str, sep: str = "$"):
        """Persist completed words and their frequencies to a file.

        Writes only words that have been marked as completed, sorted by frequency (highest first).

        Args:
            filename (str): Path where the SymSpell-compatible file will be saved.
            sep (str): Separator character between word and count (default is '$').
        """
        assert isinstance(filename, str)
        assert len(filename) > 0
        assert isinstance(sep, str)
        assert len(sep) == 1
        assert not sep.isdigit(), "Seperator cannot be a digit"

        with open(filename, "w", encoding="utf-8") as sym:
            # Iterate through most common words to ensure high-frequency items come first
            for w, f in self.counter.most_common():
                if w in self.completed:
                    sym.write(f"{w}{sep}{f}\n")

        # The in-memory word list now matches the persisted file
        self._dirty = False

    # --------------------------------------------------------------------------
    @classmethod
    def load(cls, filename: str, sep: str = "$") -> "Vocabulary":
        """Reconstruct a Vocabulary instance from a saved SymSpell file.

        Args:
            filename (str): Path to the source file.
            sep (str): Separator character used in the file (default is '$').

        Returns:
            Vocabulary: A new Vocabulary object populated with loaded data.
        """
        assert isinstance(filename, str)
        assert len(filename) > 0
        assert isinstance(sep, str)
        assert len(sep) == 1
        assert not sep.isdigit(), "Seperator cannot be a digit"

        newVocab = cls()
        with open(filename, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    # Split from the right to handle cases where word might contain separators
                    parts = line.rsplit(sep, 1)
                    if len(parts) == 2:
                        word, freq = parts
                        # Every saved word is completed by definition, so it
                        # enters in a single mutation carrying its status
                        newVocab.add(word, int(freq), isCompleted=True)
        # The loaded word list matches its source file
        newVocab._dirty = False
        return newVocab

    # --------------------------------------------------------------------------
    def isModified(self) -> bool:
        """Reports whether the word list has changed since the last save/load.

        Returns:
            bool: ``True`` if any mutation has occurred since the vocabulary
            was constructed, or since :py:meth:`save` or :py:meth:`load`
            last marked it unmodified, ``False`` otherwise.

        Example:
            >>> from romanalfaz.engine import Vocabulary
            >>> v = Vocabulary()
            >>> v.isModified()
            False
            >>> v.add("کتاب")
            >>> v.isModified()
            True
        """
        return self._dirty


# ******************************************************************************
class Suggestion(NamedTuple):
    """Urdu transliteration suggestion pairing Arabic script to encoded Roman.

    All fields carry defaults, so ``Suggestion()`` constructs the blank
    (undefined) suggestion with no word and zero frequency.
    """

    arabic: str = ""
    """(str): The original word in Arabic script."""
    encodedRoman: str = ""
    """(str): The intermediate encoded Roman representation."""
    frequency: int = 0
    """(int): The usage count of this specific word."""

    def __str__(self) -> str:
        return f"{self.arabic}:{self.encodedRoman} [{self.frequency:}]"

    def __repr__(self) -> str:
        return (
            f"Suggestion(arabic={self.arabic!r}, "
            f"encodedRoman={self.encodedRoman!r}, "
            f"frequency={self.frequency!r})"
        )

    # **************************************************************************
    def isUndefined(self) -> bool:
        """Checks whether this suggestion is undefined.

        A suggestion is defined only when it holds an arabic-script word
        AND reports a positive frequency. It is undefined when either
        the arabic word is empty or the frequency is zero.

        Returns:
            bool: ``True`` if ``arabic == ""`` or ``frequency == 0``,
            ``False`` otherwise.

        Example:
            >>> Suggestion().isUndefined()
            True
            >>> Suggestion(arabic="کتاب").isUndefined()
            True
            >>> Suggestion(frequency=4643).isUndefined()
            True
            >>> Suggestion(arabic="کتاب", frequency=4643).isUndefined()
            False
        """
        return self.arabic == "" or self.frequency == 0


# ******************************************************************************
def _insertMissingSpaces(phrase: str, segments: list[str]) -> str | None:
    """Reinserts the word boundaries found by the segmentation index into the
    original arabic-script text, leaving every other codepoint untouched.

    ``segments`` is the ordered list of words the index found in
    :py:func:`~romanalfaz.urduspell.normalize` of the phrase. Each one is located
    in the phrase by growing the shortest span whose normalized form equals the
    segment: normalization is prefix-monotone, so the shortest span is the correct
    one and no span grows past the segment's own length. Whitespace already in
    the phrase is carried over verbatim and never receives a second space, so the
    result is the input plus the inserted spaces and nothing else.

    Args:
        phrase (str): The original arabic-script text, unmodified.
        segments (list[str]): The words the phrase was segmented into, in order,
            with no empty entries.

    Returns:
        str | None: ``phrase`` with a space inserted at every boundary that does
        not already sit on whitespace, or ``None`` when no space needed inserting.

    Example:
        >>> _insertMissingSpaces("میںنے", ["میں", "نے"])
        'میں نے'
        >>> _insertMissingSpaces("میں  نے", ["میں", "نے"]) is None
        True
    """
    assert isinstance(phrase, str)
    assert isinstance(segments, list)

    # Rebuilt piece by piece: input codepoints are copied verbatim, only the
    # missing boundaries are appended.
    pieces: list[str] = []
    cursor = 0
    inserted = False

    for segment in segments:
        # Whitespace is already a boundary: carry it over so the next space does
        # not land beside it.
        while cursor < len(phrase) and phrase[cursor].isspace():
            pieces.append(phrase[cursor])
            cursor += 1

        if cursor >= len(phrase):
            # The segments ran out of text: nothing left to place a boundary in.
            break

        # Grow the shortest span of the original text whose normalized form is
        # this segment. A normalized form longer than the segment can never come
        # back down to match it, which also keeps every normalize call small.
        start = cursor
        end = start
        matched = False
        while end <= len(phrase):
            normalized = normalize(phrase[start:end])
            if normalized == segment:
                matched = True
                break
            if len(normalized) > len(segment):
                break
            end += 1

        if not matched:
            # The segments no longer align with the text: stop inserting and
            # carry the remainder over verbatim rather than lose it.
            break

        # Non-letters that contribute nothing to the normalized form (punctuation,
        # digits, marks) belong to the word they follow, so the boundary lands
        # after them: "میں،نے" segments as "میں، نے".
        while end < len(phrase) and not phrase[end].isspace():
            if len(normalize(phrase[start : end + 1])) != len(segment):
                break
            end += 1

        if pieces and not pieces[-1].isspace():
            pieces.append(" ")
            inserted = True

        pieces.append(phrase[start:end])
        cursor = end

    pieces.append(phrase[cursor:])
    return "".join(pieces) if inserted else None


# ******************************************************************************
class _Pathway(NamedTuple):
    """The script-specific stages of the suggest pipeline.

    A pathway bundles the three hooks that adapt the one shared lookup
    pipeline to a single script:

    * ``prepare`` turns the input word into the dictionary keys to look up.
    * ``engine`` selects the SymSpell dictionary those keys are looked up in.
    * ``expand`` turns each surviving dictionary term into zero or more
      ``(arabic, encodedRoman, frequency)`` result triples.

    Everything downstream — tier separation, deduplication, frequency
    ranking, truncation, and the final sort — is shared by every pathway.
    Adding a script means adding one :py:class:`Script` member and one entry
    to ``_SCRIPT_PATHWAYS``; the pipeline itself never changes.
    """

    prepare: Callable[["RomanAlfaz", str], list[str]]
    engine: Callable[["RomanAlfaz"], SymSpell]
    expand: Callable[["RomanAlfaz", str, int], Iterable[tuple[str, str, int]]]


# ******************************************************************************
def _prepareRomanPathway(ra: "RomanAlfaz", word: str) -> list[str]:
    """Expands roman-script input into every possible encoded roman key."""
    return list(tafseerUrduRm2Rm(word))


# ******************************************************************************
def _romanPathwayEngine(ra: "RomanAlfaz") -> SymSpell:
    """Selects the encoded-roman dictionary."""
    return ra.romanUrduSymSpell


# ******************************************************************************
def _expandRomanPathway(ra: "RomanAlfaz", term: str, count: int) -> list[tuple[str, str, int]]:
    """Restores every stored arabic spelling behind a matched roman key.

    The roman dictionary is keyed on encoded terms, so the match says nothing
    about which arabic spellings produced it. The reverse mapping holds those
    spellings and their own frequencies, and one matched key can expand into
    several results — one per stored spelling.
    """
    return [(arWord, term, fr) for (arWord, fr) in ra._reverseMapping.get(term, set())]


# ******************************************************************************
def _prepareArabicPathway(ra: "RomanAlfaz", word: str) -> list[str]:
    """Normalizes arabic-script input into its single dictionary key.

    The arabic dictionary is keyed on normalized words, and arabic input
    carries no roman-style ambiguity to permute: the normalized form is the
    only key the input can look up under.
    """
    normalizedWord = normalize(word)
    return [normalizedWord] if normalizedWord else []


# ******************************************************************************
def _arabicPathwayEngine(ra: "RomanAlfaz") -> SymSpell:
    """Selects the normalized arabic dictionary."""
    return ra.arabicUrduSymSpell


# ******************************************************************************
def _expandArabicPathway(ra: "RomanAlfaz", term: str, count: int) -> list[tuple[str, str, int]]:
    """Returns the matched arabic key as the result word.

    The arabic dictionary is keyed on normalized words, so the matched term
    is itself the result's arabic script, carrying the frequency summed
    across the surface forms that normalize alike. The encoded roman
    representation is computed on the spot: normalization is idempotent and
    the rebuild fences every indexed word through the same encoder, so the
    key always encodes cleanly.
    """
    encRomanWord, undef = tafseerUrduAr2Rm(term)
    assert undef == 0, f"{undef} unmapped character(s) in dictionary word {term!r}"
    return [(term, encRomanWord, count)]


# ******************************************************************************
_ROMAN_PATHWAY = _Pathway(_prepareRomanPathway, _romanPathwayEngine, _expandRomanPathway)
_ARABIC_PATHWAY = _Pathway(_prepareArabicPathway, _arabicPathwayEngine, _expandArabicPathway)

# The script dispatch table: every Script member routes to its pathway.
_SCRIPT_PATHWAYS: dict[Script, _Pathway] = {
    Script.ROMAN: _ROMAN_PATHWAY,
    Script.ARABIC: _ARABIC_PATHWAY,
}


# ******************************************************************************
class RomanAlfaz:
    """
    `RomanAlfaz` facilitates fuzzy matching between input roman-script
    Urdu transliteration and arabic-script Urdu words.It aggregates data from multiple source
    'Vocabulary' instances at runtime, resolving cross-dictionary collisions
    by summing word frequencies.

    The built-in baseline is engine-private seed state: it is seeded once at
    init (the bundled precompiled index on a hit, a compile of the bundled
    list on fallback), never exposed through vocabularies, and never
    recompiled. Using the Observer Pattern, the engine listens for mutations
    within registered custom Vocabularies and applies each one as a
    per-vocabulary contribution delta to the live index, guaranteeing a
    live, accurate system state at O(vocabulary) cost.

    Attributes:
        romanUrduSymSpell (SymSpell): The underlying SymSpell engine instance used to
            perform efficient, high-performance edit-distance lookups and spelling
            corrections.
        arabicUrduSymSpell (SymSpell): A second SymSpell engine keyed by the normalized
            arabic-script words of the aggregate vocabulary, backing wordSegmentation,
            the arabic-script suggest pathway, and hasWord. Kept in sync with the
            built-in seed state and all attached custom vocabularies.
        minRomanWordLength (int | None): The minimum length, in characters, of the
            encoded roman words in the aggregate dictionary. None when the dictionary
            is empty. Recomputed from the built-in seed range and all attached
            custom vocabularies on every index change, so it stays in sync.
        maxRomanWordLength (int | None): The maximum length, in characters, of the
            encoded roman words in the aggregate dictionary. None when the dictionary
            is empty. Recomputed from the built-in seed range and all attached
            custom vocabularies on every index change, so it stays in sync.
        vocabularies (tuple[Vocabulary, ...]): A read-only view holding references to
            all currently attached custom Vocabulary instances. The built-in
            baseline is engine-private seed state and never appears here. Attach
            or detach vocabularies with addVocabulary and removeVocabulary.
    """

    def __init__(
        self,
        vocabularies: list[Vocabulary] | None = None,
        includeBuiltIn: bool = True,
    ):
        """
        Initializes the RomanAlfaz coordinator with optional starter vocabularies.

        Sets up the underlying SymSpell fuzzy logic core, initializes the
        structural reverse-mapping lookup, seeds the built-in baseline when
        requested, and hooks into any provided source vocabularies so their
        contributions apply to the index. The built-in path first tries the
        bundled precompiled index artifact; any artifact problem degrades
        silently to compiling the bundled list, so the default cold start is
        faster without changing behavior.

        Args:
            vocabularies (list[Vocabulary] | None): An optional collection of
                custom Vocabulary instances to populate the search matrix
                immediately. ``None`` and ``[]`` both mean no custom
                vocabularies; the built-in base composes additively with them.
            includeBuiltIn (bool): Whether to seed the built-in baseline.
                ``False`` makes the given list the engine's only source —
                ``RomanAlfaz(includeBuiltIn=False)`` is the empty engine when
                no custom vocabularies are given.
        """
        # Initialize the underlying SymSpell engine used for edit-distance algorithms.
        self.romanUrduSymSpell = SymSpell(distance_comparer=_newEditDistance())

        # Initialize the second SymSpell engine, keyed by the normalized
        # arabic-script words of the aggregate vocabulary, which backs
        # wordSegmentation. The mutation-delta path keeps it in sync with
        # self.romanUrduSymSpell; the oracle rebuild reproduces both.
        self.arabicUrduSymSpell = SymSpell(distance_comparer=_newEditDistance())

        # Create a many-to-many mapping structure (specifically, a dictionary of sets)
        # designed to handle cases where multiple arabic-script words might share
        # the same roman-script spelling.  This code stores a set (an unordered
        # collection of unique items) for every key automatically. If
        # the key doesn't exist, it creates an empty set set() automatically
        # when you try to access it or add to it. This allows
        # multiple (ArabicWord, Frequency) tuples to be stored under
        # a single Roman word key without overwriting each other.
        # Internal to the index rebuild and the suggest() homonym resolution.
        self._reverseMapping: defaultdict = defaultdict(set)

        # Holds the minimum and maximum length (in characters) of the encoded
        # roman words in the aggregate dictionary. None when the dictionary is
        # empty. Recomputed from the built-in seed range and every attached
        # custom vocabulary's contribution on every index change, so it stays
        # in sync.
        self.minRomanWordLength: int | None = None
        self.maxRomanWordLength: int | None = None

        # Holds references to all attached custom Vocabulary instances. The
        # built-in baseline is engine-private seed state and never appears
        # here. Private mutable storage; the public vocabularies property
        # exposes it as a read-only tuple.
        self._vocabularies: list[Vocabulary] = []

        # Per-vocabulary contribution snapshots and the observer callback
        # registered for each: a mutation re-projects the notifying vocabulary
        # and applies the difference against its snapshot to the live
        # structures in place, instead of rebuilding the whole index.
        self._contributions: dict[Vocabulary, _Contribution] = {}
        self._vocabCallbacks: dict[Vocabulary, Callable[[], None]] = {}

        # The built-in baseline's raw word data, retained engine-internally
        # for the full-rebuild oracle; None when no base is seeded. The base
        # is never observed, mutated, exposed, or re-processed on mutations.
        self._builtInCounter: Counter[str] | None = None

        # The frozen base's fixed roman word-length range, retained for the
        # aggregate statistics; None while no base is seeded.
        self._baseMinRomanWordLength: int | None = None
        self._baseMaxRomanWordLength: int | None = None

        # Seed the engine-private built-in baseline when requested, then link
        # the custom vocabularies: None and [] both mean no customs, and the
        # base composes additively with them.
        if includeBuiltIn:
            self._seedBuiltIn()
        for vocab in vocabularies or []:
            # addVocabulary handles tracking, callback registration, and the
            # initial contribution delta.
            self.addVocabulary(vocab)

    # **************************************************************************
    def _seedBuiltIn(self) -> None:
        """Seeds the engine-private built-in baseline.

        Parses the bundled word list once and retains its raw word data
        engine-internally for the full-rebuild oracle. The live index is
        then installed from the bundled precompiled artifact on a hit; any
        artifact problem degrades silently to compiling the parsed base
        through the contribution-delta machinery. The base is never
        attached, exposed, or re-processed on mutations.

        Raises:
            DictionaryNotFoundError: If the bundled word list cannot be
                loaded.
        """
        # Eager parse: the oracle rebuild needs the raw word data, so the
        # bundled list is always parsed when the base is included.
        try:
            vocab = Vocabulary.load(_getDefaultWordsFilename())
        except (OSError, ValueError) as e:
            raise DictionaryNotFoundError(e) from e
        builtInCounter: Counter[str] = vocab.counter
        self._builtInCounter = builtInCounter
        # Prefer the bundled precompiled index; any artifact problem degrades
        # silently to the fallback below.
        if self._installDefaultArtifact():
            return
        # Fallback: compile the base once through the delta machinery.
        contribution = _projectCounter(builtInCounter)
        self._baseMinRomanWordLength = contribution.minLen
        self._baseMaxRomanWordLength = contribution.maxLen
        self._applyContributionDelta(None, contribution)
        self._refreshLengthStats()

    # **************************************************************************
    @property
    def vocabularies(self) -> tuple[Vocabulary, ...]:
        """The currently attached custom vocabularies, as a read-only tuple.

        The built-in baseline is engine-private seed state: it is never
        attached and never appears here.

        Returns:
            tuple[Vocabulary, ...]: References to every custom Vocabulary
            instance currently attached to and monitored by this engine, in
            attachment order. Attach or detach vocabularies with
            :py:meth:`addVocabulary` and :py:meth:`removeVocabulary`; the
            returned tuple cannot be mutated.

        Example:
            >>> from romanalfaz import RomanAlfaz
            >>> from romanalfaz.engine import Vocabulary
            >>> ra = RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})])
            >>> len(ra.vocabularies)
            1
            >>> isinstance(ra.vocabularies, tuple)
            True
        """
        return tuple(self._vocabularies)

    # **************************************************************************
    def addVocabulary(self, vocab: Vocabulary) -> None:
        """
        Registers a new Vocabulary instance to be tracked by RomanAlfaz.
        Re-adding an already-attached vocabulary is a no-op.

        This method attaches a change listener to the target vocabulary. Any
        future mutations to that vocabulary automatically apply a contribution
        delta to the live index.

        Args:
            vocab (Vocabulary): The vocabulary instance to start monitoring.

        Note:
            Every mutation on an attached Vocabulary re-projects that
            vocabulary and applies the difference to the index, costing
            O(vocabulary) — never O(the whole index). A loop of single
            ``add`` calls therefore costs O(loop), not O(N × union): the
            built-in base is paid once, at init, and is never re-processed.

        Raises:
            AssertionError: If a stored word contains characters outside the
                Arabic->Roman encoding map. Nothing is attached when it
                raises: the fallible projection runs before any state change.
        """
        # Guard clause: Prevent duplicate registrations which would cause
        # identical data to be counted twice during aggregation.
        if vocab in self._vocabularies:
            return
        # Fallible projection first: an unmapped word raises before any
        # state changes, so a failed attach leaves the engine untouched.
        contribution = _projectCounter(vocab.counter)
        self._vocabularies.append(vocab)
        # Register the per-vocabulary delta callback. When the vocabulary
        # changes, it re-projects and applies the difference in place.
        callback = partial(self._handleVocabChanged, vocab)
        vocab.onChangeCallbacks.append(callback)
        self._vocabCallbacks[vocab] = callback
        self._contributions[vocab] = contribution
        self._applyContributionDelta(None, contribution)
        self._refreshLengthStats()

    # **************************************************************************
    def _installDefaultArtifact(self) -> bool:
        """Installs the bundled precompiled index as frozen seed state.

        Loads the RAIF artifact and, on a hit, commits both symspellpy
        dictionaries, the reverse mapping, and the roman length statistics
        atomically. Only called at seed time, before any custom vocabulary
        exists, so the payload's statistics are the engine's statistics.
        Any artifact problem (missing file, stale source hash, corrupt
        payload) returns ``False`` so the caller can fall back to compiling
        the parsed base; this method never raises for artifact failures.

        Returns:
            bool: ``True`` when the artifact state was installed; ``False``
            when the caller must compile the base from scratch.
        """
        state = loadDefaultIndex(Path(_getDefaultWordsFilename()))
        if state is None:
            return False
        try:
            freshRoman = SymSpell(distance_comparer=_newEditDistance())
            freshArabic = SymSpell(distance_comparer=_newEditDistance())
            if not freshRoman.load_pickle(state.romanBlob, from_bytes=True):
                return False
            if not freshArabic.load_pickle(state.arabicBlob, from_bytes=True):
                return False
        except Exception:
            # Any artifact failure degrades to the fallback path: the default
            # cold start must never break because of the artifact.
            return False
        self.romanUrduSymSpell = freshRoman
        self.arabicUrduSymSpell = freshArabic
        self._reverseMapping = state.reverseMapping
        self._baseMinRomanWordLength = state.minRomanWordLength
        self._baseMaxRomanWordLength = state.maxRomanWordLength
        self.minRomanWordLength = state.minRomanWordLength
        self.maxRomanWordLength = state.maxRomanWordLength
        return True

    # **************************************************************************
    def removeVocabulary(self, vocab: Vocabulary) -> None:
        """
        Unregisters a monitored Vocabulary instance from RomanAlfaz.

        This method detaches the delta callback, stops tracking the object,
        and applies the negation of its contribution, stripping its words
        out of the live index.

        Args:
            vocab (Vocabulary): The vocabulary instance to stop monitoring.
        """
        # Guard clause: Ensure the vocabulary is currently tracked before
        # attempting to remove it to avoid unexpected value errors.
        if vocab in self._vocabularies:
            self._vocabularies.remove(vocab)
            # Detach the callback to prevent ghost notifications
            # and allow proper garbage collection of the vocabulary object.
            # Remove every occurrence, since duplicate manual entries would
            # each fire a delta per mutation.
            callback = self._vocabCallbacks.pop(vocab)
            while callback in vocab.onChangeCallbacks:
                vocab.onChangeCallbacks.remove(callback)
            # Apply the negation of the snapshot immediately to purge the
            # detached vocabulary's words from the live structures.
            self._applyContributionDelta(self._contributions.pop(vocab), None)
            self._refreshLengthStats()

    # **************************************************************************
    def _handleVocabChanged(self, vocab: Vocabulary) -> None:
        """Observer callback for one attached vocabulary's mutations.

        Recomputes the notifying vocabulary's contribution projection first
        (the fallible pre-pass — an unmapped word raises before any live
        structure is touched), then applies the difference against the
        stored snapshot in place.

        Args:
            vocab (Vocabulary): The vocabulary whose mutation fired this
                callback.

        Raises:
            AssertionError: If the vocabulary now contains a word with
                characters outside the Arabic->Roman encoding map. The
                prior index state is intact when it raises.
        """
        # Fallible pre-pass: the projection runs before any apply, so a
        # failed validation leaves the prior state fully intact.
        newContribution = _projectCounter(vocab.counter)
        # The engine's callback exists only for attached vocabularies, so
        # the snapshot is always present here (a KeyError would be a bug —
        # let it surface).
        self._applyContributionDelta(self._contributions[vocab], newContribution)
        self._contributions[vocab] = newContribution
        self._refreshLengthStats()

    # **************************************************************************
    def _applyContributionDelta(
        self, old: _Contribution | None, new: _Contribution | None
    ) -> None:
        """Applies the difference between two contribution snapshots in place.

        Mutates the live structures directly: new keys and increases go
        through ``create_dictionary_entry`` (which accumulates on existing
        keys and generates delete variants for new words); decreases walk
        the live ``words`` reference and delete a key only when the
        aggregate reaches zero. ``None`` on either side means the empty
        projection, so attach, detach, and mutation share one code path.
        Delete entries are frequency-independent, so frequency changes
        never regenerate delete variants.

        Args:
            old (_Contribution | None): The previously applied snapshot.
            new (_Contribution | None): The snapshot to apply.
        """
        oldRoman = old.romanFreq if old is not None else {}
        newRoman = new.romanFreq if new is not None else {}
        oldRm2ar = old.rm2ar if old is not None else {}
        newRm2ar = new.rm2ar if new is not None else {}

        # Order-preserving key unions: the delta path applies words in
        # counter-insertion (file) order, exactly the order the full rebuild
        # and the artifact builder use, so delete-variant lists stay in the
        # same order as a fresh build.
        for encRomanWord in dict.fromkeys(chain(oldRoman, newRoman)):
            delta = newRoman.get(encRomanWord, 0) - oldRoman.get(encRomanWord, 0)
            if delta == 0:
                continue
            if delta > 0:
                # New key: frequency, _max_length update, and delete variants;
                # existing key: frequency accumulates.
                self.romanUrduSymSpell.create_dictionary_entry(encRomanWord, delta)
                # defaultdict auto-create is correct here: the key must exist.
                reverseSet = self._reverseMapping[encRomanWord]
            else:
                # Live reference: the key is present while the old snapshot
                # contributed, so the aggregate cannot drop below zero by
                # construction.
                words = self.romanUrduSymSpell.words
                aggregate = words[encRomanWord] + delta
                if aggregate > 0:
                    words[encRomanWord] = aggregate
                else:
                    # Zero aggregate: delete the key (possible only with no
                    # base and no other contributor). The assert guards the
                    # invariant — this cannot return False by construction.
                    assert self.romanUrduSymSpell.delete_dictionary_entry(
                        encRomanWord
                    )
                # Never auto-create here: a missing key has no reverse set.
                reverseSet = self._reverseMapping.get(encRomanWord)
            if reverseSet is not None:
                oldVariants = oldRm2ar.get(encRomanWord, {})
                newVariants = newRm2ar.get(encRomanWord, {})
                for arWord in dict.fromkeys(chain(oldVariants, newVariants)):
                    variantDelta = (
                        newVariants.get(arWord, 0) - oldVariants.get(arWord, 0)
                    )
                    if variantDelta == 0:
                        continue
                    existing = next(
                        (t for t in reverseSet if t[0] == arWord), None
                    )
                    if existing is not None:
                        reverseSet.discard(existing)
                        newAggregate = existing[1] + variantDelta
                        if newAggregate > 0:
                            reverseSet.add((arWord, newAggregate))
                    elif variantDelta > 0:
                        reverseSet.add((arWord, variantDelta))
                if not reverseSet and encRomanWord in self._reverseMapping:
                    # Explicit deletion: a defaultdict access would
                    # recreate the empty set.
                    del self._reverseMapping[encRomanWord]

        oldArabic = old.arabicFreq if old is not None else {}
        newArabic = new.arabicFreq if new is not None else {}
        for arabicWord in dict.fromkeys(chain(oldArabic, newArabic)):
            delta = newArabic.get(arabicWord, 0) - oldArabic.get(arabicWord, 0)
            if delta == 0:
                continue
            if delta > 0:
                self.arabicUrduSymSpell.create_dictionary_entry(arabicWord, delta)
            else:
                words = self.arabicUrduSymSpell.words
                aggregate = words[arabicWord] + delta
                if aggregate > 0:
                    words[arabicWord] = aggregate
                else:
                    assert self.arabicUrduSymSpell.delete_dictionary_entry(arabicWord)

    # **************************************************************************
    def _refreshLengthStats(self) -> None:
        """Recomputes the roman word-length statistics from all sources.

        The range is the min of the lower bounds and the max of the upper
        bounds across the frozen base's fixed range (when seeded) and every
        attached vocabulary's contribution snapshot — O(#custom vocabularies),
        exact, with no incremental bookkeeping to get wrong. Both statistics
        are None when no range exists.
        """
        ranges: list[tuple[int, int]] = []
        baseMin = self._baseMinRomanWordLength
        baseMax = self._baseMaxRomanWordLength
        if baseMin is not None and baseMax is not None:
            ranges.append((baseMin, baseMax))
        for contribution in self._contributions.values():
            if contribution.minLen is not None and contribution.maxLen is not None:
                ranges.append((contribution.minLen, contribution.maxLen))
        if not ranges:
            self.minRomanWordLength = None
            self.maxRomanWordLength = None
            return
        self.minRomanWordLength = min(lo for lo, _ in ranges)
        self.maxRomanWordLength = max(hi for _, hi in ranges)

    # **************************************************************************
    def _recompileLookup(self) -> None:
        """
        Recompiles the unified lookup indices from the built-in base and all
        attached custom vocabularies.

        This method is the full-rebuild oracle: it flattens the frozen
        built-in base and every attached custom vocabulary, resolves
        multi-source word collisions by summing their frequencies, and fully
        rebuilds the SymSpell fuzzy-search index, the arabic-script
        segmentation index, and the Arabic reverse mapping. It also recomputes
        the min/max encoded-roman word length statistics from the aggregate.
        The rebuild is atomic: the new engines are populated into fresh
        structures and swapped in only when the build succeeds, so a failed
        build leaves the previously compiled state, including the length
        statistics, intact.

        Runtime mutations never route through this method: attached
        vocabularies apply per-vocabulary contribution deltas instead. This
        method remains the equivalence reference the delta machinery is
        verified against.

        Raises:
            AssertionError: If a stored word contains characters outside the
                Arabic->Roman encoding map. The assertion message names the
                offending word.

        Complexity:
            O(N) where N is the total number of unique words across the
            built-in base and all attached custom Vocabulary instances.
        """
        # STAGE 1: Build Fresh Search Engines -----------------------------------
        # Populate brand-new engine structures rather than wiping the live ones,
        # so a failed build leaves the previously compiled state intact
        # (dead records are discarded wholesale when the fresh engines commit).
        freshSymSpell = SymSpell(distance_comparer=_newEditDistance())
        freshArabicSymSpell = SymSpell(distance_comparer=_newEditDistance())
        freshReverseMapping: defaultdict[str, set[tuple[str, int]]] = defaultdict(set)
        freshMinRomanWordLength: int | None = None
        freshMaxRomanWordLength: int | None = None

        # STAGE 2: Flatten & Sum Arabic script Word Frequencies ----------------
        # The frozen base composes with every attached custom vocabulary, and
        # multiple dictionaries might contain the exact same Arabic word.
        # Using Counter.update() merges them, automatically summing up their counts.
        aggregateCounter: Counter[str] = Counter()
        if self._builtInCounter is not None:
            aggregateCounter.update(self._builtInCounter)
        for vocab in self._vocabularies:
            aggregateCounter.update(vocab.counter)

        # STAGE 2b: Project arabic-script words into normalized keys -------------
        # Distinct surface forms that normalize to the same key have their
        # frequencies summed (the same collision handling as the roman side).
        # The counter feeds the arabic-script lookup engine in STAGE 4, which
        # backs wordSegmentation, the arabic-script suggest pathway, and the
        # O(1) membership check in hasWord.
        freshArabicFreqCounter: Counter[str] = Counter()
        for arabicWord, freq in aggregateCounter.items():
            freshArabicFreqCounter[normalize(arabicWord)] += freq

        # STAGE 3: Romanization & Homonym Mapping ------------------------------
        # Different Arabic words can resolve to the exact same Romanized string.
        # We track total Roman string frequency (critical for SymSpell ranking) and
        # preserve individual Arabic origin variants inside a nested dictionary structure.
        romanFreqCounter: Counter[str] = Counter()
        rm2arMapping: defaultdict[str, dict[str, int]] = defaultdict(dict)

        for arWord, freq in aggregateCounter.items():
            # Convert native script to Romanized representation
            encRomanWord, undef = tafseerUrduAr2Rm(arWord)
            assert undef == 0, f"{undef} unmapped character(s) in word {arWord!r}"

            # Accumulate weight for the Roman word entry (used by SymSpell)
            romanFreqCounter[encRomanWord] += freq

            # Track the min/max encoded-roman word length across the aggregate set.
            # freshMin/freshMax are locals (not self.) so a failed build leaves the
            # previously committed statistics intact (see STAGE 5 atomic commit).
            # Homonyms (multiple arabic words sharing one roman key) repeat the same
            # length, so this is correct per-arabic-word as well as per-roman-key.
            romanWordLength = len(encRomanWord)
            if freshMinRomanWordLength is None or romanWordLength < freshMinRomanWordLength:
                freshMinRomanWordLength = romanWordLength
            if freshMaxRomanWordLength is None or romanWordLength > freshMaxRomanWordLength:
                freshMaxRomanWordLength = romanWordLength

            # Record or increment the specific Arabic variant bound to this Roman word
            if arWord not in rm2arMapping[encRomanWord]:
                rm2arMapping[encRomanWord][arWord] = 0
            rm2arMapping[encRomanWord][arWord] += freq

        # STAGE 4: Populate Fresh Lookup Engines ---------------------------------
        for encRomanWord, combinedFreq in romanFreqCounter.items():
            # Populate SymSpell dictionary with the total aggregated string frequency
            freshSymSpell.create_dictionary_entry(encRomanWord, combinedFreq)

            # Hydrate the reverse mapping set for native script ranking inside suggest()
            for arWord, freq in rm2arMapping[encRomanWord].items():
                freshReverseMapping[encRomanWord].add((arWord, freq))

        # Populate the arabic-script segmentation engine with the same aggregated
        # frequencies, so wordSegmentation ranks segments by word usage counts.
        for arabicWord, combinedFreq in freshArabicFreqCounter.items():
            freshArabicSymSpell.create_dictionary_entry(arabicWord, combinedFreq)

        # STAGE 5: Commit the Fresh Engines Atomically ---------------------------
        # Only reached when the full build succeeded, so a failed build
        # (e.g., an unmapped character) leaves the previous engine state intact.
        self.romanUrduSymSpell = freshSymSpell
        self.arabicUrduSymSpell = freshArabicSymSpell
        self._reverseMapping = freshReverseMapping
        self.minRomanWordLength = freshMinRomanWordLength
        self.maxRomanWordLength = freshMaxRomanWordLength

    # **************************************************************************
    def _dictLookup(
        self, word: str, *, distance: int, symSpell: SymSpell
    ) -> tuple[list[SuggestItem], list[SuggestItem], list[SuggestItem]]:
        """
        Performs a fuzzy lookup in the dictionary based on edit distance.

        This method queries the given SymSpell engine for words similar to the
        provided input and separates results by their exact match (distance 0) or
        edit distance (1 or 2).

        Args:
            word (str): The dictionary key to search for, in the script the
                engine is keyed on.
            distance (int): Maximum allowed edit distance (must be 0, 1, or 2).
            symSpell (SymSpell): The dictionary engine to search.

        Returns:
            tuple[list, list, list]: A tuple containing three lists corresponding
            to exact matches (index 0), one-edit-distance matches (index 1), and two-
            edit-distance matches (index 2). Empty lists are returned if no matches
            exist for a specific distance tier.

        Raises:
            AssertionError: If the provided `distance` is outside the valid range [0, 2].
        """
        assert 0 <= distance <= 2

        # Query SymSpell with specified edit distance constraints
        suggestions = symSpell.lookup(
            word,
            Verbosity.CLOSEST,
            max_edit_distance=distance,
            include_unknown=False,
        )

        if distance == 0:
            # Filter strictly for exact matches (edit distance 0)
            s0 = list(filter(lambda item: item.distance == 0, suggestions))
            return s0, [], []

        elif distance == 1:
            # Separate results into exact matches and one-edit-distance matches
            s0 = list(filter(lambda item: item.distance == 0, suggestions))
            s1 = list(filter(lambda item: item.distance == 1, suggestions))
            return s0, s1, []

        else:
            # Handle distance of 2 by separating all three tiers
            s0 = list(filter(lambda item: item.distance == 0, suggestions))
            s1 = list(filter(lambda item: item.distance == 1, suggestions))
            s2 = list(filter(lambda item: item.distance == 2, suggestions))
            return s0, s1, s2

    # **************************************************************************
    def suggest(
        self,
        word: str,
        distance: int = 1,
        maxPredictions: int | None = 5,
        script: Script = Script.ROMAN,
    ) -> tuple[list[Suggestion], list[Suggestion], list[Suggestion]]:
        """
        Generates a ranked list of suggested arabic-script Urdu words from input
        in the selected script. The method performs the fuzzy lookup in the
        dictionary keyed on that script and returns the encoded roman spellings,
        arabic-script representation and corresponding word usage frequencies
        for further processing.

        Each script routes through a pathway: input preparation, the dictionary
        to look up, and result expansion. Tier separation, ranking, truncation,
        and sorting are shared by every pathway. The roman pathway permutes the
        input into every possible encoded roman key and restores the stored
        arabic spellings behind each matched key. The arabic-script pathway
        looks up the single normalized key of the input and returns the
        dictionary key itself as the suggestion, with the frequency summed
        across the surface forms that normalize alike. Input in the other
        script matches nothing and yields empty tiers.

        Args:
            word (str): The input word, in the script selected by ``script``.
            distance (int): Maximum edit distance to consider (default is 1).
            maxPredictions (int): Maximum number of unique suggestions per tier
                before truncating the list (default is 5). Use ``None`` to get
                all suggestions.
            script (Script): Which dictionary the lookup runs against (default
                is :py:attr:`Script.ROMAN`).

        Returns:
            tuple[list[Suggestion], list[Suggestion], list[Suggestion]]: A tuple
            containing three lists (in index order) exact matches, one-edit-distance
            matches, and two-edit-distance matches. Each list in turn is a list
            of :py:class:`Suggestion` items sorted in decreasing order
            of frequency.

        Raises:
            AssertionError: If `word` is not a string, or `script` is not a
                :py:class:`Script` member.

        Example:
            >>> from romanalfaz import RomanAlfaz, Script
            >>> from romanalfaz.engine import Vocabulary
            >>> ra = RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})], includeBuiltIn=False)
            >>> ra.suggest("kitab")[0]
            [Suggestion(arabic='کتاب', encodedRoman='KTAB', frequency=10)]
            >>> ra.suggest('کتاب', script=Script.ARABIC)[0]
            [Suggestion(arabic='کتاب', encodedRoman='KTAB', frequency=10)]
        """
        assert isinstance(word, str)
        assert isinstance(script, Script)

        # Return empty lists immediately if input is invalid or missing
        if not word:
            return [], [], []

        pathway = _SCRIPT_PATHWAYS[script]

        # Prepare the dictionary keys this pathway looks up for the input word
        preparedWords = pathway.prepare(self, word)

        # If no valid conversions exist, return empty results
        if len(preparedWords) == 0:
            return [], [], []

        # ------------------------------------------------------------------
        def getSuggestionsTier(
            suggestions: list[tuple[list[SuggestItem], list[SuggestItem], list[SuggestItem]]],
            tier: int,
            atmost: int | None = None,
        ):
            """
            Helper function to extract a specific edit distance tier of suggestions,
            then flatten them into a single list and remove any duplicates.

            Args:
                suggestions (list[tuple]): List of tuples from `_dictLookup` results.
                tier (int): The edit distance tier (0, 1, or 2) to process.
                atmost (int, optional): Maximum number of unique suggestions to return.
                    If ``None``, returns all available unique matches for the tier.

            Returns:
                list: A sorted list of unique matches ranked by frequency count.
            """
            # Flatten the nested suggestion lists for the current tier into a single stream
            matches = chain.from_iterable([s[tier] for s in suggestions])

            # Deduplicate by the dictionary term, keeping one instance per term
            deduped = {match.term: match for match in matches}

            # Rank by dictionary frequency (descending), breaking ties by term, before
            # truncating. Cutting in arrival order instead discards candidates purely
            # because of the set-iteration order they arrived in, dropping
            # higher-frequency words; arrival order is not stable across processes.
            ranked = sorted(deduped.values(), key=lambda match: (-match.count, match.term))

            # Return only the top N unique suggestions
            return ranked[:atmost]

        # ------------------------------------------------------------------

        # Perform lookup for each prepared dictionary key, against the
        # pathway's dictionary
        symSpell = pathway.engine(self)
        suggestionsList = [
            self._dictLookup(preparedWord, distance=distance, symSpell=symSpell)
            for preparedWord in preparedWords
        ]

        # Process the three tiers
        results = []
        for tier in (0, 1, 2):
            tierSuggestions = getSuggestionsTier(suggestionsList, tier=tier, atmost=maxPredictions)
            if tierSuggestions:
                tierSuggestions = [
                    Suggestion(arabic, encodedRoman, frequency)
                    for sg in tierSuggestions
                    for (arabic, encodedRoman, frequency) in pathway.expand(self, sg.term, sg.count)
                ]
                # Sort by frequency descending, breaking ties by the Urdu
                # alphabetical sequence so the order cannot depend on the
                # set-iteration order of the homonym expansion above, which
                # follows PYTHONHASHSEED.
                #
                # The tiebreak collates instead of comparing raw code points:
                # extended letters پ ٹ چ ڈ ڑ ک گ sit above the base letters in
                # code point but interleave with them alphabetically, so code-
                # point order misorders tied suggestions. urduSpellCollationKey
                # normalizes first and ends in the raw string, keeping the
                # order total and independent of PYTHONHASHSEED.
                tierSuggestions = sorted(
                    tierSuggestions,
                    key=lambda item: (-item.frequency, urduSpellCollationKey(item.arabic)),
                )
            results.append(tierSuggestions)

        return results[0], results[1], results[2]

    # **************************************************************************
    def getExactMatches(
        self, word: str, maxPredictions: int | None = 5, script: Script = Script.ROMAN
    ) -> list[Suggestion]:
        """
        Generates suggested arabic-script Urdu words which match exactly with the
        input.

        Args:
            word (str): The input word, in the script selected by ``script``.
            maxPredictions (int): Maximum number of unique suggestions
                to provide (default is 5). Use ``None`` to get
                all suggestions.
            script (Script): Which dictionary the lookup runs against
                (default is :py:attr:`Script.ROMAN`).

        Returns:
            list[Suggestion]: A list of :py:class:`Suggestion` exact matching items
            in order of word frequency.

        Raises:
            AssertionError: If `word` is not a string, or `script` is not a
                :py:class:`Script` member.
        """
        suggestions, _, _ = self.suggest(
            word, distance=1, maxPredictions=maxPredictions, script=script
        )
        return suggestions

    # **************************************************************************
    def getBestMatch(self, word: str, script: Script = Script.ROMAN) -> Suggestion | None:
        """
        Get single best arabic-script Urdu word suggestion for the input.

        Args:
           word (str): The input word, in the script selected by ``script``.
           script (Script): Which dictionary the lookup runs against
               (default is :py:attr:`Script.ROMAN`).

        Returns:
           Suggestion | None: Exact matching :py:class:`Suggestion` item
           with the highest frequency. ``None`` is returned if no exact match is found.

        Raises:
           AssertionError: If `word` is not a string, or `script` is not a
               :py:class:`Script` member.
        """
        suggestions = self.getExactMatches(word, maxPredictions=None, script=script)
        return suggestions[0] if suggestions else None

    # **************************************************************************
    def hasWord(self, arabicWord: str) -> bool:
        """
        Checks the presence of an arabic-script Urdu word in the dictionary.

        A word counts as present when it is stored in any attached Vocabulary.
        Both the stored word and the input are compared after
        :py:func:`romanalfaz.urduspell.normalize`, so input that differs from the
        stored spelling only in surface form (positional letter forms, tatweel,
        removable diacritics) still reports present.

        This is a plain membership check, not a fuzzy search: the input must be
        a single word, and no edit-distance suggestions are generated.

        Args:
            arabicWord (str): The arabic-script word to look up.

        Returns:
            bool: ``True`` if the normalized word is present in the aggregated
            dictionary, ``False`` otherwise (including empty input).

        Raises:
            AssertionError: If `arabicWord` is not a string.

        Example:
            >>> from romanalfaz import RomanAlfaz
            >>> from romanalfaz.engine import Vocabulary
            >>> ra = RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})], includeBuiltIn=False)
            >>> ra.hasWord("کتاب")
            True
            >>> ra.hasWord("قلم")
            False
        """
        assert isinstance(arabicWord, str)

        # Empty input can never be a dictionary word
        if not arabicWord:
            return False

        # Compare normalized forms: folds positional variants, tatweel, and
        # removable diacritics so surface-spelling differences still match.
        return normalize(arabicWord) in self.arabicUrduSymSpell.words

    # **************************************************************************
    def wordSegmentation(self, phrase: str, maxSegmentLength: int | None = None) -> str | None:
        """
        Segments run-together arabic-script Urdu text into dictionary words.

        Inserts the missing word boundaries in an arabic-script phrase against
        the arabic-script lookup index built during the internal index rebuild, so
        segmentation stays in sync with every attached Vocabulary. Existing
        spaces are preserved and considered for the optimum segmentation; text
        with no dictionary coverage is split at heuristic boundaries.

        The result is the input text with a space inserted at every boundary and
        nothing else changed: positional variants, tatweel, diacritics,
        punctuation, digits, and existing spacing are all preserved. The phrase
        is normalized with :py:func:`romanalfaz.urduspell.normalize` only to
        locate those boundaries, so that normalization never reaches the output.

        A segment never grows past ``maxSegmentLength``, which bounds how finely
        run-together text with no dictionary coverage can be split. The default
        ``None`` lets the dictionary decide: the ceiling is then the longest
        arabic word in the aggregate vocabulary, so a long unknown run stands
        whole whenever no dictionary word is longer than it. Raising the ceiling
        above that keeps long unknown runs unsplit; lowering it below splits them
        more finely. Known compounds are unaffected either way, because they win
        the segmentation at zero edit distance.

        Args:
            phrase (str): The arabic-script text to segment.
            maxSegmentLength (int | None): Upper bound on the length of a segment,
                in characters (default is None, which takes the bound from the
                dictionary: the longest arabic word in the aggregate vocabulary).
                Must be positive when given.

        Returns:
            str | None: The input with the missing spaces inserted, or ``None``
            when there is nothing to insert: an empty phrase, a phrase that
            normalizes to empty, an engine with no arabic-script words, or text
            whose words are already separated. Callers that want the best
            available text can write ``wordSegmentation(phrase) or phrase``.

        Raises:
            AssertionError: If `phrase` is not a string, or `maxSegmentLength` is
                neither ``None`` nor positive.

        Example:
            >>> from romanalfaz import RomanAlfaz
            >>> from romanalfaz.engine import Vocabulary
            >>> ra = RomanAlfaz(vocabularies=[Vocabulary({"میں": 3, "نے": 2, "کھایا": 1})])
            >>> ra.wordSegmentation("میںنےکھایا")
            'میں نے کھایا'
            >>> ra.wordSegmentation("میں  نے") is None
            True
            >>> ra.wordSegmentation("میںنے", maxSegmentLength=1)
            'م ی ں ن ے'
        """
        assert isinstance(phrase, str)
        assert maxSegmentLength is None or maxSegmentLength > 0

        # An engine with no arabic-script words cannot segment anything: the
        # upstream word_segmentation would raise StopIteration on an empty
        # dictionary, so report no segmentation instead.
        if not self.arabicUrduSymSpell.words:
            return None

        # The index is keyed on normalized words, so the phrase is normalized to
        # find the boundaries; _insertMissingSpaces then maps those boundaries back
        # onto the original text. A None ceiling is symspell's own default, which
        # takes the bound from the dictionary's longest word.
        normalizedPhrase = normalize(phrase)
        if not normalizedPhrase:
            return None

        composition = self.arabicUrduSymSpell.word_segmentation(
            normalizedPhrase,
            max_edit_distance=0,
            max_segmentation_word_length=maxSegmentLength,
        )
        segments = composition.segmented_string.split(" ")
        return _insertMissingSpaces(phrase, [segment for segment in segments if segment])


# ******************************************************************************
