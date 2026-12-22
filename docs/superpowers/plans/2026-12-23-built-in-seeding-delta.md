# Built-In Seeding and Delta Mutations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Internalize the built-in vocabulary as engine-private frozen seed state and replace per-mutation full recompilation with per-vocabulary contribution deltas, so custom mutation cost is O(custom), never O(built-in).

**Architecture:** A single unified index is seeded once at init from the RAIF artifact (fallback: compiled from the bundled `.sym`). Custom vocabularies are the only observed, mutable surface: each mutation recomputes that vocabulary's contribution projection, diffs it against its snapshot, and applies the delta to the live structures in place. `_recompileLookup` survives as the full-rebuild oracle; the query paths are untouched.

**Tech Stack:** Python 3.13, symspellpy 6.10.1 (+ editdistpy), pytest, uv; ruff + pyrefly gates.

**Spec:** `docs/superpowers/specs/2026-12-23-built-in-seeding-delta-design.md`

## Global Constraints

- Work in place on branch `fix/optimize`; one commit per task; the full gate suite is green at every task end.
- Gates per task: `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q` (ruff line-length 100).
- camelCase functions/methods, PascalCase classes, SCREAMING_SNAKE_CASE constants (AGENTS.md).
- Google-style docstrings (`Args`/`Returns`/`Raises`/`Example`); runnable `>>>` examples for user-facing changes.
- Preserve `# ***...` section separators. Files are UTF-8; literal arabic-script strings in tests — copy codepoints from existing fixtures, then run a non-ASCII scan after edits (repo convention: edit tools sometimes mangle `\uXXXX` literals).
- `__all__` unchanged; every new engine name is `_`-private; no new dependencies or tooling config.
- Benchmark hygiene (Task 6 only): opt-in suite, clean tree at run time, `dirty:false` record committed separately.
- Plan/spec files are LF; source files keep the repo's existing line endings.

## File Structure

- `src/romanalfaz/engine.py` — all engine changes: `_Contribution` + `_projectCounter` (Task 1); delta machinery + observer rewiring (Task 2); seeding rework, `includeBuiltIn`, oracle extension, builder opt-out (Task 3); docstrings throughout.
- `tests/test_engine.py` — projection/delta/seeding/hardening tests; redesign of landed pins (Tasks 1–4).
- `tests/test_benchmark.py` — custom-mutation metrics + the verified variant generator (Task 6).
- `tests/benchmark_history.json` — record (Task 6, separate commit).
- `README.md`, `docs/engine.rst`, `docs/usage.rst`, `AGENTS.md`, `CHANGELOG.md` — doc sync (Task 5).
- No new files, no new public modules.

## Review Focus

Input classes and failure modes the spec implies that a reasonable user would trip on; each is pinned by the named test in the owning task.

1. A custom word sharing a roman key with a built-in word — expected: summed frequency, both spellings under one key, base delete entries untouched. Pinned by `testDecrementsPreserveSharedKeyAggregates` (Task 2) and the backbone's collision pool (Task 4).
2. Removing the last contributor to a key under `includeBuiltIn=False` — expected: the word vanishes from `suggest`/`hasWord`, not a stale zero-frequency entry. Pinned by `testZeroAggregateDeletionRemovesWord` (Task 2).
3. `addVocabulary` or a mutation carrying an unmappable word — expected: the documented `AssertionError`, a working engine, no half-attached vocabulary. Pinned by `testAddVocabularyInvalidLeavesVocabUnattached` and `testUnmappedCharMutationLeavesStateIntact` (Task 2).
4. Baseline content passed as a custom vocabulary (Package B) — expected: the documented additive semantics, not a silent surprise. Pinned by `testListConstructionSeedsBuiltInAdditively` (Task 3) and the migration note (Task 5).
5. Deleting the longest word, then querying — expected: suggestions still correct after the `_max_length` rescan. Pinned by `testDeleteLongestWordKeepsLookupsCorrect` (Task 4).

---

### Task 1: Contribution Projection

**Files:**
- Modify: `src/romanalfaz/engine.py` (module-level private helpers, after `_getDefaultWordsFilename` at line ~58)
- Test: `tests/test_engine.py` (new class `TestContributionProjection`)
- Test imports: add `Counter` to the `collections` import (test_engine.py:11 imports only `defaultdict`); add `_projectCounter` to the `romanalfaz.engine` import block (:18-26).

**Interfaces:**
- Consumes: `normalize` (`.urduspell`), `tafseerUrduAr2Rm` (`.algorithm`) — existing imports.
- Produces (Tasks 2–4 rely on these exact names):
  - `_Contribution(NamedTuple)` — fields: `arabicFreq: Counter[str]`, `romanFreq: Counter[str]`, `rm2ar: defaultdict[str, dict[str, int]]`, `minLen: int | None`, `maxLen: int | None`. (`NamedTuple` is already imported at engine.py:17.)
  - `_projectCounter(counter: Counter[str]) -> _Contribution` — projects one vocabulary's counter through the same pipeline as rebuild STAGE 2b/3 (engine.py:890-929): normalize each arabic word and sum into `arabicFreq`; romanize each raw word (asserting `undef == 0` with the STAGE 3 message format), accumulate `romanFreq`, fill `rm2ar[encRomanWord][arWord]`, track `minLen`/`maxLen`. Empty counter → empty dicts, `None` stats.

- [ ] **Step 1: Write the failing tests** — new class in `tests/test_engine.py`; copy arabic literals from existing fixtures (e.g. :615).

```python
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
```

- [ ] **Step 2: Run to verify failure** — `uv run pytest tests/test_engine.py::TestContributionProjection -q` → FAIL (`_projectCounter` not defined).
- [ ] **Step 3: Implement `_Contribution` and `_projectCounter`** in `engine.py`. Mirror STAGE 2b/3 verbatim in logic: the assert message must be `f"{undef} unmapped character(s) in word {arWord!r}"` (Task 2's pre-pass and the existing pin at :516 depend on the format). Google-style docstring with an `Example`.
- [ ] **Step 4: Run to verify pass** — `uv run pytest tests/test_engine.py::TestContributionProjection -q` → PASS.
- [ ] **Step 5: Gates** — ruff, pyrefly, full pytest green (no engine behavior changed).
- [ ] **Step 6: Commit** — `git add src/romanalfaz/engine.py tests/test_engine.py && git commit -m "feat: add per-vocabulary contribution projection"`

---

### Task 2: Delta Machinery and Observer Rewiring

Mutations stop routing through `_recompileLookup` and instead apply a per-vocabulary contribution delta to the live structures. The built-in stays an attached `Vocabulary` in this task (it receives a snapshot and a delta callback like any other) — Task 3 replaces that. All other landed pins are behavior-preserving under the delta path and pass untouched; only the two pins below assert rebuild call counts or callback identity.

**Files:**
- Modify: `src/romanalfaz/engine.py` — `__init__` (new attributes), `_attachVocabulary` (:764-781), `addVocabulary` (:733-761), `removeVocabulary` (:824-846); new `_applyContributionDelta`, `_refreshLengthStats`, `_handleVocabChanged`. Add `from functools import partial` (isort: stdlib block; `Callable` and `Counter`/`defaultdict` already imported).
- Test: `tests/test_engine.py` — new class `TestDeltaMutations`; redesign :452 and :535.

**Interfaces:**
- Consumes: `_Contribution`, `_projectCounter` (Task 1); symspellpy verified mechanics — `create_dictionary_entry` (accumulates on existing keys; sets `_max_length` for new keys), `delete_dictionary_entry` (removes from `_words`, prunes delete lists, leaves empty lists), `.words`/`.deletes` live references.
- Produces (Tasks 3–4 rely on these exact names):
  - `RomanAlfaz._applyContributionDelta(old: _Contribution | None, new: _Contribution | None) -> None` — `None` side means empty; mutates live structures in place; cannot raise.
  - `RomanAlfaz._refreshLengthStats() -> None` — recomputes `minRomanWordLength`/`maxRomanWordLength` from `self._baseMinRomanWordLength`/`self._baseMaxRomanWordLength` (always `None` in this task; Task 3's seeding sets them) plus every `self._contributions.values()`; both `None` when no range exists.
  - `RomanAlfaz._handleVocabChanged(vocab: Vocabulary) -> None` — the registered zero-arg observer callback.
  - `__init__` attributes: `self._contributions: dict[Vocabulary, _Contribution] = {}`, `self._vocabCallbacks: dict[Vocabulary, Callable[[], None]] = {}`, `self._baseMinRomanWordLength: int | None = None`, `self._baseMaxRomanWordLength: int | None = None`.
- Unchanged here: `__init__` signature and seeding flow; `_recompileLookup` (still rebuilds from `self._vocabularies`).

Intermediate-state note: the artifact-hit cold start now projects the built-in counter at attach (~10–15 ms at 5k). Task 3 removes this (seeding never attaches the built-in). Do not chase it in benchmarks.

- [ ] **Step 1: Write the failing tests** — new class `TestDeltaMutations` plus a module-level helper:

```python
def _deltaStructures(ra):
    """Structural snapshot of the five committed structures; empty delete lists dropped."""
    def spell(ss):
        return dict(ss.words), {k: sorted(v) for k, v in ss.deletes.items() if v}
    return (spell(ra.romanUrduSymSpell), spell(ra.arabicUrduSymSpell),
            {k: set(v) for k, v in ra._reverseMapping.items()},
            ra.minRomanWordLength, ra.maxRomanWordLength)

class TestDeltaMutations:
    def testMutationDeltaMatchesFullRebuild(self):
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v])
        v.add("دنیا", 3)                       # delta path applies automatically
        before = _deltaStructures(ra)
        ra._recompileLookup()                  # oracle: full rebuild from current counters
        assert _deltaStructures(ra) == before

    def testZeroAggregateDeletionRemovesWord(self):
        v = Vocabulary({"کلام": 5})
        ra = RomanAlfaz([v])
        assert ra.hasWord("کلام")
        v.remove("کلام")
        assert not ra.hasWord("کلام")
        assert "KLAM" not in ra.romanUrduSymSpell.words
        # the verified cosmetic divergence exists internally, queries unaffected
        assert any(not lst for lst in ra.romanUrduSymSpell.deletes.values())

    def testDecrementsPreserveSharedKeyAggregates(self):
        v1 = Vocabulary({"کتاب": 10})
        v2 = Vocabulary({"کتاب": 5})
        ra = RomanAlfaz([v1, v2])
        assert ra.romanUrduSymSpell.words["KTAB"] == 15
        v2.remove("کتاب")
        assert ra.romanUrduSymSpell.words["KTAB"] == 10   # v1 still contributes; key survives
        v1.remove("کتاب")
        assert "KTAB" not in ra.romanUrduSymSpell.words   # last contributor gone; key deleted

    def testSetCompletedIsNoOpForIndex(self):
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v])
        before = _deltaStructures(ra)
        v.setCompleted("کتاب", True)                      # real toggle; fires notification
        assert _deltaStructures(ra) == before             # empty delta

    def testUnmappedCharMutationLeavesStateIntact(self):
        v = Vocabulary({"کتاب": 10})
        ra = RomanAlfaz([v])
        with pytest.raises(AssertionError, match="abc"):
            v.add("abc", 1)                               # pre-pass raises; nothing applied
        assert ra.romanUrduSymSpell.words["KTAB"] == 10
        assert ra.hasWord("کتاب")
        with pytest.raises(AssertionError):               # poisoned counter re-raises (today's semantics)
            v.add("دوسرا", 1)

    def testAddVocabularyInvalidLeavesVocabUnattached(self):
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])
        bad = Vocabulary({"abc": 1})
        with pytest.raises(AssertionError, match="abc"):
            ra.addVocabulary(bad)
        assert bad not in ra.vocabularies
        assert bad.onChangeCallbacks == []
        assert ra.romanUrduSymSpell.words["KTAB"] == 10
```

- [ ] **Step 2: Run to verify failure** — `uv run pytest tests/test_engine.py::TestDeltaMutations -q` → FAIL (delta methods do not exist).
- [ ] **Step 3: Implement the machinery.**

`_attachVocabulary` (validate-then-attach; the fallible projection runs before any state change):

```python
if vocab in self._vocabularies:
    return
contribution = self._projectCounter(vocab.counter)        # may raise; nothing touched yet
self._vocabularies.append(vocab)
callback = partial(self._handleVocabChanged, vocab)
vocab.onChangeCallbacks.append(callback)
self._vocabCallbacks[vocab] = callback
self._contributions[vocab] = contribution
self._applyContributionDelta(None, contribution)
self._refreshLengthStats()
```

`addVocabulary`: guard clause + `self._attachVocabulary(vocab)` — delete the `_recompileLookup` call. Docstring: replace the O(N²) rebuild-per-word Note with delta cost (mutation is O(vocabulary); a DIY loop costs O(loop), not O(N × union)).

`removeVocabulary`: after the membership guard —

```python
self._vocabularies.remove(vocab)
callback = self._vocabCallbacks.pop(vocab)
while callback in vocab.onChangeCallbacks:
    vocab.onChangeCallbacks.remove(callback)              # every occurrence, old semantics
self._applyContributionDelta(self._contributions.pop(vocab), None)
self._refreshLengthStats()
```

`_handleVocabChanged(vocab)`:

```python
newContribution = self._projectCounter(vocab.counter)     # fallible pre-pass, before any apply
self._applyContributionDelta(self._contributions[vocab], newContribution)
self._contributions[vocab] = newContribution
self._refreshLengthStats()
```

Invariant: the engine's callback exists only for attached vocabularies, so `_contributions[vocab]` is always present when the callback fires (a `KeyError` here is a bug — let it surface).

`_applyContributionDelta(old, new)` — the core algorithm (None side = empty projection):

```
roman side: for k in union(old.romanFreq, new.romanFreq):
    delta = new.romanFreq.get(k, 0) - old.romanFreq.get(k, 0);  skip 0
    if delta > 0:
        romanSymSpell.create_dictionary_entry(k, delta)    # new key: freq + _max_length + deletes; existing: increment
        s = self._reverseMapping[k]                        # defaultdict auto-create is correct: the key must exist
    else:
        words = romanSymSpell.words                        # live reference
        aggregate = words[k] + delta                       # invariant: k present while old snapshot contributed
        if aggregate > 0:
            words[k] = aggregate
        else:
            assert romanSymSpell.delete_dictionary_entry(k)
        s = self._reverseMapping.get(k)                    # never auto-create here
    if s is not None:
        for arWord in union(old.rm2ar.get(k, {}), new.rm2ar.get(k, {})):
            dAr = new.rm2ar.get(k, {}).get(arWord, 0) - old.rm2ar.get(k, {}).get(arWord, 0);  skip 0
            existing = next((t for t in s if t[0] == arWord), None)
            if existing is not None:
                s.discard(existing)
                newAgg = existing[1] + dAr
                if newAgg > 0:
                    s.add((arWord, newAgg))
            elif dAr > 0:
                s.add((arWord, dAr))
        if not s and k in self._reverseMapping:
            del self._reverseMapping[k]                    # explicit deletion; defaultdict access would recreate
arabic side: identical create/decrement/delete loop over union(old.arabicFreq, new.arabicFreq) on arabicSymSpell (no tuples).
```

`_refreshLengthStats`: collect `(lo, hi)` ranges from the base pair (skip when `None`) and every contribution (skip when `minLen is None`); set both stats to `None` when empty, else min of los / max of his.

Docstrings for all four new/changed methods, Google style per AGENTS.md.

- [ ] **Step 4: Run the new tests** — `uv run pytest tests/test_engine.py::TestDeltaMutations -q` → PASS.
- [ ] **Step 5: Redesign the two broken pins.**
  - :452 `testDefaultConstructionCompilesAtMostOnce` → rename `testDefaultConstructionNeverRecompiles`; the fallback branch expectation `calls == [1]` becomes `calls == []` (attach now applies a delta); docstring: both default branches install state without any `_recompileLookup` call.
  - :535 `testRemoveVocabularyDetachesDuplicateCallbackEntries` → obtain the registered callback via `callback = ra._vocabCallbacks[v]`, double-attach that object, remove, assert `callback not in v.onChangeCallbacks`; docstring: detaching removes every occurrence of the registered delta callback.
- [ ] **Step 6: Full suite + gates** — `uv run pytest -q` green (verified passing untouched: :495, :516, :523, :544, :559, :583, :774, :800-829, :983, :1045, :1068, :1108), then ruff + pyrefly.
- [ ] **Step 7: Commit** — `git add src/romanalfaz/engine.py tests/test_engine.py && git commit -m "feat: route vocabulary mutations through contribution deltas"`

---

### Task 3: Seeding Rework and Package B API

The built-in becomes engine-private frozen seed state; `__init__` gains `includeBuiltIn`; the oracle rebuilds from base + customs; the artifact builder opts out of the built-in. This task lands the breaking composition changes — the pin redesigns below keep coverage.

Two spec-flagged plan decisions, made here:
- **Base-data retention form: bare `Counter[str]`** (`self._builtInCounter`). The base is never observed, mutated, or saved; a `Vocabulary` would drag in unused callback/dirty/completed machinery.
- **Eager parse.** `includeBuiltIn=True` always parses the `.sym` at init (~7 ms at 5k — today's artifact path pays this too, so no regression). Lazy parse is a follow-up refinement, out of scope.

**Files:**
- Modify: `src/romanalfaz/engine.py` — `__init__` (:638-707), new `_seedBuiltIn`, `_installDefaultArtifact` (:784-821), `_recompileLookup` STAGE 2 (:883-888), `_buildDefaultIndexArtifact` (:62-97), fold `_attachVocabulary` into `addVocabulary` (delete the method), class docstring (:630-635), `vocabularies` property docstring (:710-730).
- Test: `tests/test_engine.py` — new class `TestBuiltInSeeding`; pin redesigns per Rules A/B below.
- Test imports: add `from romanalfaz import DictionaryNotFoundError` (exported at `romanalfaz/__init__.py:7`); `_deltaStructures` comes from Task 2.

**Interfaces:**
- Consumes: `_projectCounter`/`_Contribution` (Task 1), `_applyContributionDelta`/`_refreshLengthStats` (Task 2), `loadDefaultIndex`, `Vocabulary.load`, `DictionaryNotFoundError`.
- Produces:
  - `RomanAlfaz.__init__(vocabularies: list[Vocabulary] | None = None, includeBuiltIn: bool = True)`.
  - `RomanAlfaz._seedBuiltIn() -> None`; `RomanAlfaz._installDefaultArtifact() -> bool` (no vocab parameter; no attach).
  - `self._builtInCounter: Counter[str] | None`.
  - `_recompileLookup` aggregates `self._builtInCounter` plus all attached custom vocabularies (oracle role; docstring records it).
  - `_buildDefaultIndexArtifact` constructs with `includeBuiltIn=False`.

- [ ] **Step 1: Write the failing tests** — new class `TestBuiltInSeeding` (uses the Task 2 `_deltaStructures` helper):

```python
class TestBuiltInSeeding:
    def testIncludeBuiltInFalseYieldsEmptyEngine(self):
        ra = RomanAlfaz(includeBuiltIn=False)
        assert ra.vocabularies == ()
        assert len(ra.romanUrduSymSpell.words) == 0
        assert ra.minRomanWordLength is None
        assert ra.hasWord("کتاب") is False
        assert ra.wordSegmentation("میںنے") is None

    def testEmptyListSeedsBuiltInInternally(self):
        ra = RomanAlfaz([])
        assert ra.vocabularies == ()                     # built-in never exposed
        assert "KY" in ra.romanUrduSymSpell.words        # but its words are indexed
        exact, _, _ = ra.suggest("kya")
        assert exact

    def testListConstructionSeedsBuiltInAdditively(self):
        base = RomanAlfaz()
        ra = RomanAlfaz([Vocabulary({"کتاب": 10})])
        assert ra.romanUrduSymSpell.words["KTAB"] == base.romanUrduSymSpell.words["KTAB"] + 10

    def testBuiltInCounterRetainedForOracle(self):
        ra = RomanAlfaz()
        assert ra._builtInCounter is not None
        assert sum(ra._builtInCounter.values()) > 0

    def testSeedFailureRaisesDictionaryNotFoundError(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError("missing")
        monkeypatch.setattr(Vocabulary, "load", boom)
        with pytest.raises(DictionaryNotFoundError):
            RomanAlfaz()
        RomanAlfaz(includeBuiltIn=False)                 # the flag skips the load entirely

    def testFallbackSeedMatchesArtifactSeed(self, monkeypatch):
        monkeypatch.setattr("romanalfaz.engine.loadDefaultIndex", lambda symPath: None)
        fallback = RomanAlfaz()
        artifact = RomanAlfaz()
        assert _deltaStructures(fallback) == _deltaStructures(artifact)
```

- [ ] **Step 2: Run to verify failure** — `uv run pytest tests/test_engine.py::TestBuiltInSeeding -q` → FAIL (`includeBuiltIn` unknown).
- [ ] **Step 3: Implement the engine changes.**

`__init__`: new signature + docstring (Package B: `None`/`[]` mean no custom vocabularies; `includeBuiltIn` is the sole built-in control; the `vocabularies` property is custom-only). Body: existing fresh-structure block, then

```python
self._vocabularies: list[Vocabulary] = []
self._contributions: dict[Vocabulary, _Contribution] = {}
self._vocabCallbacks: dict[Vocabulary, Callable[[], None]] = {}
self._builtInCounter: Counter[str] | None = None
self._baseMinRomanWordLength: int | None = None
self._baseMaxRomanWordLength: int | None = None
if includeBuiltIn:
    self._seedBuiltIn()
for vocab in vocabularies or []:
    self.addVocabulary(vocab)
```

(delete the old `None`-branch/`else` split at :688-707.)

`_seedBuiltIn`:

```python
try:
    vocab = Vocabulary.load(_getDefaultWordsFilename())
except (OSError, ValueError) as e:
    raise DictionaryNotFoundError(e) from e
self._builtInCounter = vocab.counter
if self._installDefaultArtifact():
    return
contribution = self._projectCounter(self._builtInCounter)   # fallback: compile the base once
self._baseMinRomanWordLength = contribution.minLen
self._baseMaxRomanWordLength = contribution.maxLen
self._applyContributionDelta(None, contribution)
self._refreshLengthStats()
```

`_installDefaultArtifact() -> bool`: drop the vocab parameter and the `_attachVocabulary` call; on success set `self._baseMinRomanWordLength`/`self._baseMaxRomanWordLength` from the payload, install the five structures, and set the public stats from the payload (no customs exist at seed time). Docstring: installs frozen seed state; never attaches.

Fold `_attachVocabulary` (Task 2 body) into `addVocabulary` and delete the method; drop its "factored into" sentence from the docstring.

`_recompileLookup` STAGE 2:

```python
aggregateCounter: Counter[str] = Counter()
if self._builtInCounter is not None:
    aggregateCounter.update(self._builtInCounter)
for vocab in self._vocabularies:
    aggregateCounter.update(vocab.counter)
```

Docstring: full-rebuild oracle over base + customs; runtime mutations never route through it (canary pins, Task 4).

`_buildDefaultIndexArtifact`: `ra = RomanAlfaz(vocabularies=[vocab], includeBuiltIn=False)`; docstring note — the builder compiles only the given file; seeding the built-in would double-count.

Class docstring (:630-635) and `vocabularies` property docstring: custom-only semantics; built-in is engine-internal seed state.

- [ ] **Step 4: Run the new tests** — `uv run pytest tests/test_engine.py::TestBuiltInSeeding -q` → PASS.
- [ ] **Step 5: Full suite, then apply the mechanical rules to every failure.**

**Rule A (custom-only intent):** a test constructing `RomanAlfaz([custom...])` / `RomanAlfaz(vocabularies=[...])` that asserts absolute frequencies, stats, absence, or empty-engine semantics gets `includeBuiltIn=False`. Known targets (line refs at `ff5e804`): :495-514, :523-533, :544-557, :559-580, :583-598, :648-657, :700-705, :734-751 (the "longest dictionary word is 4 characters" comment is only true without the built-in), :774-785, :787-792, :794-798, :800-809, :811-820, :822-829, :891, :939. Presence-only tests (:600-646) pass either way — leave them unless the suite says otherwise. Any other failure gets the rule applied or a judgment call recorded in the commit message.

**Rule B (default construction / exposure redesigns):**
- :438-443 → rename `testDefaultConstructionSeedsBuiltInInternally`; `len(ra.vocabularies) == 0`; index assertions unchanged.
- :445-450 `testEmptyVocabulariesListYieldsEmptyEngine` → delete; both halves of the new contract are pinned by `testEmptyListSeedsBuiltInInternally` and `testIncludeBuiltInFalseYieldsEmptyEngine` (coverage preserved, names honest).
- :1025-1043 `testArtifactPathPreservesObserverContract` → redesign: default engine `vocabularies == ()`; attach a custom vocabulary via `addVocabulary`; mutate it (hasWord flips); `removeVocabulary` it; built-in words still found (base unaffected by detach).
- :1045-1066 `testReAddingAttachedVocabularyDoesNotRebuild` → `vocab = Vocabulary({"کتاب": 5})`; add twice → `calls == []`, `len(ra.vocabularies) == 1`, `len(vocab.onChangeCallbacks) == 1`.
- :1091-1106 → rename `testArtifactLoaderConsultedOnlyWhenBuiltInIncluded`: `RomanAlfaz([v], includeBuiltIn=False)` → loader not consulted; `RomanAlfaz([v])` → consulted.
- :1108-1120 `testArtifactEnginesAreIndependentInOneProcess` → attach a custom vocabulary to `first` via `addVocabulary`, mutate it, assert `second` unaffected.

Unaffected and still green: :452 (Task 2 rename — fallback still makes zero `_recompileLookup` calls), :983, :1068, :1122-1132.

- [ ] **Step 6: Gates** — ruff, pyrefly, full pytest green.
- [ ] **Step 7: Commit** — `git add -A && git commit -m "feat: internalize built-in seeding behind includeBuiltIn"`

---

### Task 4: Equivalence Hardening — Backbone, Canary, Guards

Tasks 2–3 landed the delta machinery; this task pins it. These are hardening tests against landed code: **expect green on first run** — a failure is a Task 2/3 defect, root-caused before proceeding (systematic debugging); never weaken a test to make it pass. If a guard finds a genuine engine defect, the fix lands here with its own failing-test evidence.

Every literal below was verified on this machine (2026-12-23 probe): each pool word romanizes cleanly (`undef == 0`), and all five distinct pool keys (DNYA, DOSRA, KLAM, KTAB, ZRORT) collide with built-in keys — Review Focus 1 is genuinely exercised. ZRORT (5) is the pool's longest romanization; KTAB is 4. The segmentation phrase's codepoints are copied from `test_benchmark.py:74`.

**Files:**
- Test: `tests/test_engine.py` — new top-level class `TestDeltaEquivalence` (placed with the other new engine classes: after `TestBuiltInSeeding`, before `TestBuildDefaultIndexArtifact`, with the `# ***` separator); module-level constants and helpers next to `_suggestTier1UnderSeed` (:29-73).
- No engine changes expected (see framing above).
- Test imports: add `import random` and `from contextlib import ExitStack` (stdlib block, isort order); `Counter`/`_projectCounter` come from Task 1's import note, `DictionaryNotFoundError` from Task 3's.

**Interfaces:**
- Consumes: `_deltaStructures` (Task 2), `_projectCounter` (Task 1), the extended `_recompileLookup` oracle (Task 3), `patch` (test_engine.py:13), `subprocess`/`sys`/`os`/`json` (already imported).
- Produces (Review Focus names, pinned exactly): `testDeleteLongestWordKeepsLookupsCorrect`, `testBackboneCollisionPoolIsNonEmpty`, the backbone `testRandomizedSequencesMatchDeltaOracle`, the canary `testMutationSequencesNeverRecompile`.

- [ ] **Step 1: Write the hardening tests** — module-level constants, helpers, then the class.

Constants and helpers (module level, next to `_suggestTier1UnderSeed`):

```python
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
    assert proc.returncode == 0, f"mutation sequence failed under seed {seed}:\n{proc.stderr}"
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
```

Tracking note: the `words` dicts mirror each vocabulary's counter (add sums, remove deletes, replace moves the frequency — `Vocabulary.replace` at engine.py:251-262 pops the old word and re-adds its frequency through `add`, summing on collision). `setCompleted` touches no frequencies, so it needs no tracking.

The class:

```python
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
```

- [ ] **Step 2: Run the class** — `uv run pytest tests/test_engine.py::TestDeltaEquivalence -q` → expect PASS (hardening against landed code). A failure is a Task 2/3 defect: root-cause it, fix in `engine.py` here, re-run. Never relax an assertion to make it green.
- [ ] **Step 3: Non-ASCII scan** — confirm the new literals survived the edit tool intact:

```
PYTHONIOENCODING=utf-8 uv run python - << 'PYEOF'
from pathlib import Path
text = Path("tests/test_engine.py").read_text(encoding="utf-8")
for literal in ["کتاب", "دنیا", "کلام", "ضرورت", "كتاب", "دوسرا", "قلم", "میںنےکھایاکتابپڑھی", "میںنےکھایاکتاب"]:
    assert literal in text, literal
print("non-ASCII literals intact")
PYEOF
```

- [ ] **Step 4: Full suite + gates** — `uv run pytest -q` green (runtime grows ~5–6 s for the backbone plus six subprocess spawns), then ruff + pyrefly.
- [ ] **Step 5: Commit** — `git add tests/test_engine.py && git commit -m "test: pin delta equivalence with seeded backbone, canary, and guards"` (if a defect fix touched `engine.py`, add it and explain in the commit body).

---

### Task 5: Docs and Repo Sync

Spec §8: README, engine/usage docs, AGENTS.md, CHANGELOG, and the migration inventory — "called out prominently rather than buried". Stale wording verified against the current tree:

- `README.md:101` — "Instantiating the class automatically loads the include baseline, 5000-word vocabulary." (carries the existing typo "include baseline").
- `README.md:163-174` — the sparse segmentation example builds `RomanAlfaz(vocabularies=[Vocabulary({'کتاب': 10})])` and claims "the window is 4": under Package B the built-in is seeded too, so the window becomes the built-in maximum and the example's outputs break. It needs `includeBuiltIn=False` to keep its teaching point (and `includeBuiltIn=False` reproduces today's explicit-list behavior exactly, so the documented outputs stay true).
- `docs/usage.rst:55-59` — the same stale built-in wording.
- `docs/usage.rst:124-129` — "Configuration and Customization" is a stub with the multiple-vocabularies todo: fill it with the custom-vocabulary pattern and the migration table (spec §9).
- `docs/engine.rst:26-30` — "the engine's index rebuild raises an ``AssertionError``": the raising frame moved to the delta pre-pass, prior state intact (spec §4.2).
- `docs/engine.rst:46-55` — the example `RomanAlfaz(vocabularies=[vocabulary])` plus the claim that `getBestMatch` returns the file's spelling: the seeded built-in competes on frequency, so the example needs `includeBuiltIn=False`.
- `AGENTS.md` Notes — the observer bullet says "mutations trigger `RomanAlfaz._recompileLookup`"; Repository Layout's engine.py bullet needs a seeding note.

**Files:**
- Modify: `README.md`, `docs/usage.rst`, `docs/engine.rst`, `AGENTS.md`, `CHANGELOG.md`.
- No code, no tests.

- [ ] **Step 1: README.md.** Rewrite the Initialization bullet: the built-in is seeded as engine-private frozen state — not exposed through `vocabularies` (custom only, `len(RomanAlfaz().vocabularies) == 0`), never mutated, paid once at init; `includeBuiltIn=False` makes the given list the engine's only source. Add a one-line pointer to the migration notes on the docs usage page. Fix the sparse example to `RomanAlfaz(vocabularies=[Vocabulary({'کتاب': 10})], includeBuiltIn=False)` (outputs unchanged — verified in Step 5). Keep the bullet style of the section.
- [ ] **Step 2: docs/usage.rst.** Rewrite the Built-in Vocabulary section to the seeded-not-exposed semantics (same content as the README bullet, rst style). Replace the Configuration-and-Customization todo with: the `Vocabulary.load` → `addVocabulary` pattern (code block), the delta-cost note (mutation is O(the notifying vocabulary), independent of the built-in base; a loop of `add` calls costs O(loop); `setCompleted` toggles are index no-ops), and a "Migrating to built-in seeding" subsection carrying the spec §9 table as an rst `list-table` (five rows: default construction; `[]`; explicit list; `removeVocabulary` on the built-in — now impossible, it is not in the list; baseline content as custom — additive, use `includeBuiltIn=False`). Note the alpha-SemVer cover.
- [ ] **Step 3: docs/engine.rst.** Fix the AssertionError sentence (raised from the mutation that introduced the word, before any index state changes). Fix the example to `includeBuiltIn=False`. Add a Design-section paragraph: custom vocabularies are the mutable surface; mutations re-project the notifying vocabulary and apply a contribution delta (O(vocabulary), never re-processes the base); the built-in is seeded once at init from the bundled precompiled index with a silent fallback to compiling the bundled list, and is not exposed through `vocabularies`. The API section is `automodule` — Task 3's docstrings carry the new parameter; no rst change needed there.
- [ ] **Step 4: AGENTS.md.** Amend the Notes observer bullet: mutations apply per-vocabulary contribution deltas (cost O(vocabulary)); `_recompileLookup` is retained only as the full-rebuild oracle and runtime never routes through it; the built-in is engine-private seed state, not a `Vocabulary`. Keep the observer-seam contract note (the zero-arg `onChangeCallbacks` seam is unchanged). Add a built-in-seeding note to the Repository Layout engine.py bullet.
- [ ] **Step 5: Verify the changed examples actually run.** Execute the README sparse snippet and the engine.rst example with `includeBuiltIn=False` and confirm the documented outputs hold (window 4 → `'اٹکجھڑپ'` chops; `getBestMatch("kitab")` returns the file's spelling). Then docs build: `uv run sphinx-build -b html docs docs/_build/html` (use `make html` from `docs/` only if make is available) — no new errors. Non-ASCII scan on all five files (new Arabic literals in examples).
- [ ] **Step 6: CHANGELOG.md.** Under `## [Unreleased]` → `### Changed`, add two bullets: (1) the Package B breaking change — built-in is engine-private seeded state, `vocabularies` custom-only (`len == 0`, was 1), `RomanAlfaz([])` seeds the built-in (empty engine = `RomanAlfaz(includeBuiltIn=False)`), explicit lists compose additively (use `includeBuiltIn=False` for custom-only); migration table on the docs usage page; alpha SemVer covers the break. (2) the mutation-cost win — deltas instead of full recompiles, O(notifying vocabulary) independent of base size, `setCompleted` index no-ops, AssertionError frame moved with prior state intact. Terse — the salient change, not the details (AGENTS.md).
- [ ] **Step 7: Gates** — ruff, pyrefly, full pytest green (docs-only changes; the suite confirms nothing drifted).
- [ ] **Step 8: Commit** — `git add README.md docs/usage.rst docs/engine.rst AGENTS.md CHANGELOG.md && git commit -m "docs: sync construction semantics, migration notes, and changelog"`.

Deviation note (record in the commit body if challenged): AGENTS.md asks for the changelog entry "in the same commit that makes the change". The feature lands as a commit series on one branch before merge; the Task 5 entry rides the same branch, satisfying the intent. Do not reword history to force same-commit pairing.

---

### Task 6: Benchmark — Custom Mutation Cost Against a 100k Base

Spec §7.6: opt-in, custom-mutation cost against a synthetic 100k base, demonstrating O(custom). Labeled an estimate until measured; hygiene per the established flow (metric code committed first, benchmark run at that commit from a clean tree, record committed separately).

Verified fact this task builds on (probe 2026-12-23): the suffix-variant generator over the bundled 4,994 words (first char and last char repeated 1..20 times) yields 196,962 distinct normalized keys with zero unmappable — enough for a 100k base with no normalization collisions to resolve.

Cost-model note for the printed interpretation: each timed mutation re-projects the whole notifying vocabulary (spec §3 — no per-word incrementalism), so per-op cost is O(vocabulary) ≈ 25–30 µs/word end-to-end × 100 words ≈ 2.5–3 ms — an estimate until the record run; the recorded numbers are the truth. The demonstration is base-independence: the same op costs the same against a 5k base and a 100k base.

**Files:**
- Modify: `tests/test_benchmark.py` — new constants, `_generateSyntheticBaseWords`, one new test method on `TestRuntimeBenchmarks`, one sentence in the class docstring.
- `tests/benchmark_history.json` — the record (Step 6, separate commit).
- No Arabic-script literals are added (words are read from the bundled file at runtime); the non-ASCII scan still applies to the edited file.

**Interfaces:**
- Consumes: the existing `results` fixture + `recordBenchmarkResults` teardown (:250-271), `_measure`/`Measurement` (:150-167), `_formatDuration` (:133-147), `SYM_FILE_PATH` (:41). The `snapshot` fixture is deliberately not used — the test builds its own engines to avoid mutating shared benchmark state.
- Produces metric names: `seedSyntheticBaseMs`, `customMutationUsPerOp100k`, `customMutationUsPerOp5k`.

- [ ] **Step 1: Implement the metric.**
  - Constants next to the existing ones:

```python
SYNTHETIC_BASE_WORD_COUNT = 100_000
"""Words in the synthetic 100k base for the mutation-cost benchmark."""

CUSTOM_VOCAB_WORD_COUNT = 100
"""Words in the small custom vocabulary whose mutations are timed."""

CUSTOM_MUTATION_OPS = 50
"""Timed add+remove cycles in the mutation benchmark."""

VARIANT_REPEATS = range(1, 21)
"""Suffix-repeat lengths of the verified synthetic-base variant generator."""
```

  - `_generateSyntheticBaseWords(count: int) -> list[str]`: read the bundled words from `SYM_FILE_PATH`; for each word emit first-char and last-char repetitions for `k` in `VARIANT_REPEATS`; normalize each variant (`urduspell.normalize`, already imported); keep distinct normalized forms in first-seen order; truncate to `count`. Google docstring with an `Example`; record the verification in the docstring (probe 2026-12-23: 196,962 distinct clean keys from the bundled 5k list, zero unmappable).
  - Test method `testCustomMutationDurationIsRecorded(self, tmp_path, results, monkeypatch)`:
    1. Read the first `CUSTOM_VOCAB_WORD_COUNT` lines of `SYM_FILE_PATH` (word before `$`) and generate `SYNTHETIC_BASE_WORD_COUNT` base words — both before patching anything.
    2. Write the base to `tmp_path / "synthetic.sym"` (`f"{word}$1"` lines); `monkeypatch.setattr("romanalfaz.engine._getDefaultWordsFilename", lambda: str(symPath))`. Comment: the bundled artifact's header hash cannot match the synthetic file, so seeding silently falls back to compiling it — the path this benchmark measures.
    3. Time the seeding (`seedSyntheticBaseMs`) — the one-time init cost, recorded for context (~4–8 s estimate until measured).
    4. Build the engine; attach a `Vocabulary` of the 100 custom words. Sanity probe: add one extra word, assert `hasWord` flips True, remove it, assert False — the timed phase measures real work.
    5. Time one op = `vocab.add(word, 1)` + `vocab.remove(word)` over rotating words via `_measure` (a closure cycling an index; the vocabulary stays at 100 words throughout). Record `customMutationUsPerOp100k`.
    6. Build a second default engine (5k artifact, ~40 ms), attach the same 100 words, run the identical `_measure`, record `customMutationUsPerOp5k`.
    7. Print: base scale (5k → 100k, ×20) with the per-op costs side by side. Docstring: the independence claim is structural (O(vocabulary)); numbers are recorded per commit, not asserted against thresholds (the suite's recorded-not-asserted stance).
  - Class docstring: extend the list of what the suite documents with the custom-mutation metrics (one sentence).
- [ ] **Step 2: Validation run (record-pollution guard)** — `ROMANALFAZ_BENCHMARK=1 uv run pytest tests/test_benchmark.py -s -q`. The run writes a `dirty:true` record entry (the tree is dirty with Step 1's changes); discard it: `git checkout -- tests/benchmark_history.json`. Confirm the new metrics printed and the sanity probes passed.
- [ ] **Step 3: Gates** — ruff, pyrefly, full pytest (benchmark file skips by default; skip count unchanged).
- [ ] **Step 4: Commit the metric code** — `git add tests/test_benchmark.py && git commit -m "bench: record custom-mutation cost against a synthetic 100k base"`.
- [ ] **Step 5: Clean-tree record run** — confirm `git status --porcelain` is empty; run `ROMANALFAZ_BENCHMARK=1 uv run pytest tests/test_benchmark.py -s -q`; the record entry lands against the Step 4 commit with `"dirty": false`. Inspect `tests/benchmark_history.json`: the new commit's entry carries all metrics including the three new ones.
- [ ] **Step 6: Commit the record separately** — `git add tests/benchmark_history.json && git commit -m "bench: record metrics at the landing commit"`.