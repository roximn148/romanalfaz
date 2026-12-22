# Default Index Artifact Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bundle a precompiled SymSpell index (`DefaultIndex.raif`) for the default vocabulary so `RomanAlfaz()` cold starts load it (~117 ms → ~50 ms at 5k) instead of rebuilding, with silent fallback to the rebuild path and a guard test against staleness.

**Architecture:** A new private format module `_indexartifact.py` defines the RAIF container (magic + JSON header carrying the sha256 of the source `.sym` + gzip/pickle payload holding two symspellpy `save_pickle` blobs, the reverse mapping, and length stats). The engine grows a build-side function (surfaced through a new `build-index` CLI command) and an install-side function on the default init path with atomic commit; any artifact failure degrades silently to today's full rebuild.

**Tech Stack:** Python 3.13 via uv; stdlib `gzip`, `pickle`, `json`, `struct`, `hashlib`, `importlib.metadata`; symspellpy `save_pickle`/`load_pickle`; pytest, ruff, pyrefly.

**Spec:** `docs/superpowers/specs/2026-12-22-index-artifact-design.md` (commit `23cc7e1`). The plan argues from the spec — read both. Byte-exact container layout: spec §6. Failure matrix: spec §9.

## Global Constraints

- Run every command with the shell `workdir` parameter set to `D:\projects\misc\romanalfaz`; plain `cd` into the repo fails in this environment (`Permission denied: external_directory`).
- Gates (definition of done, spec §14): `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q` — all clean before every commit; full gate run at minimum in Tasks 4 and 5.
- New files start with the exact MIT banner copied from the top of `src/romanalfaz/collation.py`; section separators are the 78-char `# ***...` asterisk lines used in `engine.py`.
- Naming: camelCase functions/methods, PascalCase classes, SCREAMING_SNAKE_CASE module constants. Google-style docstrings (Args/Returns/Raises/Example) with runnable `>>>` examples on user-facing functions. Entry asserts (`assert isinstance(...)`) matching existing style.
- Private by default (AGENTS.md): no `__all__` change anywhere; new module is `_indexartifact.py`; the engine builder is `_buildDefaultIndexArtifact` — spec §5.2 calls it a "private function", the underscore is the AGENTS.md-required spelling of that decision.
- Observer contract inviolable: Vocabulary mutation → `_recompileLookup` full atomic rebuild. No incremental index updates.
- Never strip or transliterate non-ASCII content; files are UTF-8.
- No new dependencies; no tooling/pyproject config changes without asking the user (spec §12: packaging verification may surface one — stop and ask).
- CHANGELOG `[Unreleased]` entry lands in the same commit as the user-visible change (Task 4). Commit titles: single line, conventional prefix (`feat:` / `test:`).
- Benchmarks are opt-in (`ROMANALFAZ_BENCHMARK=1`), never run in a normal session. Record hygiene: commit metric code first → run the benchmark at that commit (`dirty:false`) → commit the record separately.
- Test classes are behavior-named (`Test*`), mirroring the conventions in `tests/test_engine.py` / `tests/test_cli.py`; test names describe behavior.

## Review Focus

Failure modes the spec implies that no single listed test would otherwise exercise; each is pinned by the named test in the owning task:

1. A package-version bump with an unchanged `.sym` must NOT invalidate the artifact (spec §6: `packageVersion`/`wordCount` are diagnostic only) → Task 1, `testDiagnosticHeaderFieldsDoNotGateLoading`.
2. A stale artifact (bundled `.sym` edited without regeneration) must fail the suite loudly → Task 3 guard test + Task 1 tampered-hash rejection.
3. `build-index -o` pointed at an existing artifact file must overwrite cleanly → Task 2, `testBuildIndexOverwritesExistingOutput`.
4. Explicit vocabularies — including `[]` — must never touch the artifact path → Task 4, `testExplicitVocabulariesBypassArtifactLoader`.
5. Two artifact-loaded engines in one process must be independent (a mutation in one never leaks into the other) → Task 4, `testArtifactEnginesAreIndependentInOneProcess`.

---

### Task 1: RAIF Format Layer

**Files:**
- Create: `src/romanalfaz/_indexartifact.py`
- Create: `tests/test_indexartifact.py`

**Interfaces:**
- Consumes: nothing (first task).
- Produces (Tasks 2–5 rely on these exact names):
  - `MAGIC: bytes = b"RAIF"`, `FORMAT_VERSION: int = 1`, `DEFAULT_ARTIFACT_FILENAME: str = "DefaultIndex.raif"`
  - `defaultArtifactPath() -> Path` — `Path(__file__).parent / DEFAULT_ARTIFACT_FILENAME`
  - `_IndexArtifact(NamedTuple)` — fields in order: `romanBlob: bytes`, `arabicBlob: bytes`, `reverseMapping: defaultdict[str, set[tuple[str, int]]]`, `minRomanWordLength: int | None`, `maxRomanWordLength: int | None`
  - `readHeader(data: bytes) -> dict[str, Any] | None` — never raises; `None` on any mismatch/short input
  - `serializeDefaultIndex(*, symBytes: bytes, romanBlob: bytes, arabicBlob: bytes, reverseMapping: defaultdict[str, set[tuple[str, int]]], minRomanWordLength: int | None, maxRomanWordLength: int | None, wordCount: int) -> bytes`
  - `loadArtifact(artifactPath: Path, symPath: Path) -> _IndexArtifact | None` — pure two-path seam; never raises (catches `Exception` wholesale per spec §5.1)
  - `loadDefaultIndex(symPath: Path) -> _IndexArtifact | None` — `loadArtifact(defaultArtifactPath(), symPath)`

- [ ] **Step 1: Write the failing tests** in `tests/test_indexartifact.py` (banner + separators + Google docstrings). Module-level fixture helpers, then two classes:

```python
def _validContainer(symBytes: bytes = b"fixture-sym") -> bytes:
    return serializeDefaultIndex(
        symBytes=symBytes,
        romanBlob=pickle.dumps({"KTAB": 10}),
        arabicBlob=pickle.dumps({"کتاب": 10}),
        reverseMapping=defaultdict(set, {"KTAB": {("کتاب", 10)}}),
        minRomanWordLength=2,
        maxRomanWordLength=8,
        wordCount=2,
    )

def _rawContainer(headerDict: dict, payloadObject: object) -> bytes:
    # Hand-crafted for the invalid/diagnostic cases:
    # MAGIC + struct.pack(">I", jsonBytes) + jsonBytes + gzip(pickle(payloadObject))
```

`serializeDefaultIndex` computes `packageVersion` internally, so header-field
cases (format bump, diagnostic overrides, tampered hash) go through
`_rawContainer`, never through the serializer.

`TestIndexArtifactFormat`:
- `testRoundTripPreservesPayload` — serialize → `loadArtifact(tmpArtifact, tmpSym)` returns an equal `_IndexArtifact` (blobs `==`, reverse mappings equal as dicts of sets, min/max equal). The tmp sym file's *content* only matters as hash input: write `b"fixture-sym"` bytes; `loadArtifact` never parses it.
- `testReadHeaderParsesWellFormedContainer` — header dict has `format == FORMAT_VERSION`, 64-char hex `symSha256`, `packageVersion` (str), `wordCount` (int).
- `testValidationMatrixRejects` — parametrized over: bad magic; tampered `symSha256` (serialize with sym bytes A, load against sym file B); `format` bumped to 2; truncated container (slice last 10 bytes); garbage bytes (`b"not an artifact at all"`); corrupt gzip body (flip bytes in the payload region); payload missing the `"roman"` key. Each → `loadArtifact(...) is None` and `readHeader(...) is None` where applicable. Build hand-crafted containers with a small `_rawContainer(headerDict, payloadObject) -> bytes` helper (struct + json + gzip + pickle).
- `testDiagnosticHeaderFieldsDoNotGateLoading` (Review Focus 1) — `_rawContainer` with `packageVersion="0.0.0-test"`, `wordCount=999`, valid `symSha256` + `format` → `loadArtifact` returns state.
- `testRepeatedLoadsAreDeterministic` — two consecutive `loadArtifact` calls produce equal states.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_indexartifact.py -v`
Expected: FAIL — collection error, `ModuleNotFoundError: No module named 'romanalfaz._indexartifact'`.

- [ ] **Step 3: Implement `src/romanalfaz/_indexartifact.py`** per spec §5.1 + §6. Container packing (the only algorithm the signatures don't pin): `MAGIC + struct.pack(">I", len(headerJson)) + headerJson + gzip.compress(pickle.dumps(payloadDict))`. Header JSON keys exactly: `format`, `symSha256`, `packageVersion`, `wordCount` (`packageVersion` via `importlib.metadata.version("romanalfaz")`). `loadArtifact`: read both files, sha256 the sym bytes, validate magic/format/hash, gunzip, pickle-loads, pull the five payload values. Both `readHeader` and `loadArtifact` catch `Exception` and return `None` (spec §5.1: degradation is the designed failure mode). Keep the module free of any `engine`/`cli` import.

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_indexartifact.py -v` → PASS; `uv run ruff check src/romanalfaz/_indexartifact.py tests/test_indexartifact.py` → clean.

- [ ] **Step 5: Commit**

```bash
git add src/romanalfaz/_indexartifact.py tests/test_indexartifact.py
git commit -m "feat: add RAIF index artifact format layer"
```

---

### Task 2: Builder + `build-index` CLI

**Files:**
- Modify: `src/romanalfaz/engine.py` (add `_buildDefaultIndexArtifact`; extend imports with `from ._indexartifact import serializeDefaultIndex`)
- Modify: `src/romanalfaz/cli.py` (`commandBuildIndex`, parser registration, `_HANDLERS`, module docstring command list)
- Modify: `tests/test_engine.py` (new class `TestBuildDefaultIndexArtifact`)
- Modify: `tests/test_cli.py` (new class `TestBuildIndexCommand(SymFileFixture)` or standalone — follow the file's fixture conventions)

**Interfaces:**
- Consumes (Task 1): `serializeDefaultIndex`, `readHeader`, `MAGIC`, `loadArtifact`, `_IndexArtifact`.
- Produces (Tasks 3–4 rely on these):
  - `romanalfaz.engine._buildDefaultIndexArtifact(symPath: Path) -> bytes`
  - CLI subcommand `build-index INPUT -o OUTPUT`; handler `commandBuildIndex(args: argparse.Namespace) -> int` (0 success, 1 on `(OSError, ValueError, AssertionError)`)

- [ ] **Step 1: Write the failing tests**

`tests/test_engine.py` — shared fixture helper (module level, near `_suggestTier1UnderSeed`):

```python
def _smallSymFixture(tmp_path) -> Path:
    """First three lines of the bundled list — guaranteed-valid entries."""
    lines = Path(_getDefaultWordsFilename()).read_text(encoding="utf-8").splitlines()[:3]
    target = tmp_path / "small.sym"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target
```

(import `_getDefaultWordsFilename` from `romanalfaz.engine`.) Class `TestBuildDefaultIndexArtifact`:
- `testBuildProducesValidContainer` — build from the fixture → bytes start with `MAGIC`; `readHeader(data)["symSha256"] == hashlib.sha256(symPath.read_bytes()).hexdigest()`; `wordCount == 3`.
- `testBuildRoundTripsThroughLoader` — write container to tmp `.raif`; `loadArtifact(raifPath, symPath)` returns non-`None` with non-empty `romanBlob`/`arabicBlob` and a non-empty `reverseMapping`.

`tests/test_cli.py` — class `TestBuildIndexCommand`:
- `testBuildIndexHappyPath` — `main(["build-index", str(sym), "-o", str(out)])` returns 0; `out` exists, starts with `MAGIC`, header hash matches source.
- `testBuildIndexOverwritesExistingOutput` (Review Focus 3) — run twice against the same output path; second run returns 0 and the file is a valid container.
- `testBuildIndexMissingInputFailsCleanly` — nonexistent input → return 1, `"error:"` on stderr (capsys), no traceback.
- `testBuildIndexUnmappableWordFailsCleanly` — input `.sym` containing a Latin-char word (e.g. `abc$1`) → return 1 (engine assert), `"error:"` on stderr.
- `testParserIncludesBuildIndex` — `buildParser().parse_args(["build-index", "in.sym", "-o", "out.raif"]).output == Path("out.raif")`; missing `-o` raises `SystemExit`.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_engine.py::TestBuildDefaultIndexArtifact tests/test_cli.py::TestBuildIndexCommand -v`
Expected: FAIL — `AttributeError`/`ImportError` on `_buildDefaultIndexArtifact`; `main` rejects `build-index` (SystemExit 2).

- [ ] **Step 3: Implement**

`engine.py`, module-level private function (place near `_getDefaultWordsFilename`):

```python
def _buildDefaultIndexArtifact(symPath: Path) -> bytes:
    vocab = Vocabulary.load(str(symPath))
    ra = RomanAlfaz(vocabularies=[vocab])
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
```

`cli.py`: `commandBuildIndex` calls the builder inside `try: ... except (OSError, ValueError, AssertionError) as error: print(f"error: {error}", file=sys.stderr); return 1`; writes bytes via `args.output.write_bytes(data)`; gets the word count for the stderr message by re-parsing: `header = readHeader(data)` then `f"wrote {header['wordCount']} words to {args.output}"` (mirrors `commandNormalize`'s stderr line). Imports: `from .engine import _buildDefaultIndexArtifact` and `from ._indexartifact import readHeader, MAGIC` (MAGIC only if a test needs it — otherwise omit; keep isort ordering clean). Register the subparser (`input` positional `type=Path`, `-o/--output` `type=Path, required=True`) and add `_HANDLERS["build-index"] = commandBuildIndex`. Extend the module docstring command list with a `build-index` line (spec §11). Note: cli now imports engine (pulls symspellpy) — acceptable for a build tool; no lazy-import cleverness.

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_engine.py tests/test_cli.py -v` → PASS (full files, catch regressions); `uv run ruff check .` → clean.

- [ ] **Step 5: Commit**

```bash
git add src/romanalfaz/engine.py src/romanalfaz/cli.py tests/test_engine.py tests/test_cli.py
git commit -m "feat: add default index artifact builder and build-index CLI"
```

---

### Task 3: Bundled Artifact + Guard Test + Packaging Verification

**Files:**
- Create: `src/romanalfaz/DefaultIndex.raif` (generated by the Task 2 CLI, committed)
- Modify: `tests/test_indexartifact.py` (new class `TestBundledArtifact`)

**Interfaces:**
- Consumes (Tasks 1–2): CLI `build-index`, `readHeader`, `MAGIC`, `FORMAT_VERSION`, `_getDefaultWordsFilename`.
- Produces: `src/romanalfaz/DefaultIndex.raif` at `defaultArtifactPath()` — the file Task 4's engine integration loads.

- [ ] **Step 1: Write the failing guard test** — class `TestBundledArtifact`:

```python
def testBundledArtifactMatchesBundledSym():
    symBytes = Path(_getDefaultWordsFilename()).read_bytes()
    header = readHeader(defaultArtifactPath().read_bytes())
    assert header is not None
    assert header["format"] == FORMAT_VERSION
    assert header["symSha256"] == hashlib.sha256(symBytes).hexdigest()

def testBundledArtifactWordCountMatchesVocabulary():
    vocab = Vocabulary.load(_getDefaultWordsFilename())
    header = readHeader(defaultArtifactPath().read_bytes())
    assert header["wordCount"] == len(vocab.counter)
```

Header-only parse keeps it fast (spec §10); the `read_bytes()` on a missing artifact fails loudly with `FileNotFoundError` — intended.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_indexartifact.py::TestBundledArtifact -v`
Expected: FAIL — `FileNotFoundError` (artifact not generated yet).

- [ ] **Step 3: Generate the artifact**

Run: `uv run romanalfaz build-index src/romanalfaz/UrduWords5k.sym -o src/romanalfaz/DefaultIndex.raif`
Expected: stderr `wrote 4994 words to src/romanalfaz/DefaultIndex.raif`; file size ~550–600 KiB (spec §6 estimate ~570 KiB — anything outside 400–800 KiB means investigate before committing).

- [ ] **Step 4: Run guard tests to verify passing**

Run: `uv run pytest tests/test_indexartifact.py -v` → all PASS (format + bundled).

- [ ] **Step 5: Verify wheel packaging** (spec §12/§14 gate 3)

Run: `uv build` then:
`uv run python -c "import zipfile; names = zipfile.ZipFile(next(iter(__import__('pathlib').Path('dist').glob('*.whl')))).namelist(); print([n for n in names if n.endswith(('.raif', '.sym'))])"`
Expected: both `romanalfaz/DefaultIndex.raif` and `romanalfaz/UrduWords5k.sym` listed. Then remove `dist/` (`rm -rf dist`).
**If the `.raif` is missing:** STOP. A pyproject package-data change would be required — ask the user before adding any config (Global Constraints).

- [ ] **Step 6: Commit**

```bash
git add src/romanalfaz/DefaultIndex.raif tests/test_indexartifact.py
git commit -m "feat: bundle precompiled default index artifact"
```

---

### Task 4: Engine Integration + Docs Sync

**Files:**
- Modify: `src/romanalfaz/engine.py` (import seam, `_attachVocabulary` split, `_installDefaultArtifact`, `__init__` default path, docstrings per spec §11)
- Modify: `tests/test_engine.py` (equivalence + canary, observer contract, explicit-vocab canary, isolation, seed-invariance extension)
- Modify: `CHANGELOG.md`, `AGENTS.md`

**Interfaces:**
- Consumes (Tasks 1–3): `loadDefaultIndex`, `_IndexArtifact`, `defaultArtifactPath`, bundled artifact file.
- Produces: default `RomanAlfaz()` now installs the artifact; monkeypatch seam `romanalfaz.engine.loadDefaultIndex` (tests rely on this exact name — engine must use `from ._indexartifact import loadDefaultIndex`, matching the `from .urduspell import normalize` style).

- [ ] **Step 1: Write the failing tests**

Extend `_suggestTier1UnderSeed` (line ~17) with `forceFallback: bool = False`: when true, inject `"import romanalfaz.engine as _e\n_e.loadDefaultIndex = lambda _p: None\n"` into the subprocess `script` before the `RomanAlfaz()` line.

New tests in `TestRomanAlfaz` (fixture: `_smallSymFixture` words are *not* appropriate here — use bundled-data words already proven in this file, e.g. `کتاب`; for a mutation fixture, read one line from the bundled `.sym` like `_smallSymFixture` does):

- `testDefaultEngineInstallsBundledArtifact` (RED via canary) — monkeypatch `romanalfaz.engine.loadDefaultIndex` with a counting wrapper delegating to the real function; `RomanAlfaz()` → counter == 1. Then build a second engine with the counter patched to return `None` (forced rebuild) and assert structural equality: `_words` and `_deletes` of both SymSpells, `_reverseMapping`, `minRomanWordLength`, `maxRomanWordLength`; and identical `suggest()` output over the sample `["hai", "ulloo", "shukriya", "namaz", "kitab"]` plus `("کتاب", Script.ARABIC)`, comparing all three tiers as `(arabic, encodedRoman, frequency)` triples.
- `testArtifactPathPreservesObserverContract` — `ra = RomanAlfaz()`; `ra.vocabularies` has length 1. Take word W read from the bundled `.sym` (same fixture approach as `_smallSymFixture`, one line): `W in ra` via `hasWord` → True (already indexed); `vocab.remove(W)` → rebuild fires, `hasWord(W)` → False; `vocab.add(W, 1)` → `hasWord(W)` → True again. The round trip on an existing word proves mutation → full rebuild → correct new state on the artifact-installed engine. `removeVocabulary(ra.vocabularies[0])` works afterwards.
- `testInstallFailureFallsBackToRebuild` (spec §9, install-exception row) — monkeypatch `romanalfaz.engine.loadDefaultIndex` to return `_IndexArtifact(romanBlob=b"not-a-pickle", arabicBlob=b"not-a-pickle", reverseMapping=defaultdict(set), minRomanWordLength=None, maxRomanWordLength=None)` (import from `romanalfaz._indexartifact`); default `RomanAlfaz()` must not raise and must produce a working engine: `hasWord("کتاب")` True and `suggest` returns non-empty tiers (rebuild path completed).
- `testExplicitVocabulariesBypassArtifactLoader` (Review Focus 4) — counting canary on `loadDefaultIndex`: `RomanAlfaz(vocabularies=[Vocabulary({"کتاب": 10})])` → 0 calls; `RomanAlfaz(vocabularies=[])` → 0 calls.
- `testArtifactEnginesAreIndependentInOneProcess` (Review Focus 5) — build two default engines; snapshot `suggest("hai")` on engine 2; mutate engine 1's vocabularies[0] (add a bundled word); engine 2's snapshot output unchanged.
- `testSuggestOutputIsInvariantAcrossPathsUnderSeeds` — parametrized over seeds `"0"`, `"12345"`: `_suggestTier1UnderSeed(seed) == _suggestTier1UnderSeed(seed, forceFallback=True)`. (Existing `testSuggestOutputIsInvariantAcrossHashSeeds` stays untouched; it now exercises the artifact path implicitly.)

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_engine.py -v`
Expected: FAIL — `testDefaultEngineInstallsBundledArtifact` canary count 0 (no `_installDefaultArtifact` yet); seed-path test fails (helper kwarg) or both paths identical-by-accident only after canary assertion fails first.

- [ ] **Step 3: Implement engine changes** (spec §5.2)

1. Import seam: `from ._indexartifact import loadDefaultIndex` (isort-clean placement with the other relative imports).
2. Split `addVocabulary`: extract the existing append + `onChangeCallbacks.append(self._recompileLookup)` into `_attachVocabulary(self, vocab: Vocabulary) -> None` (Google docstring); `addVocabulary` becomes `_attachVocabulary(vocab)` + `self._recompileLookup()`, public behavior and docstring notes unchanged except the added note.
3. `_installDefaultArtifact(self, vocab: Vocabulary) -> bool`:

```python
def _installDefaultArtifact(self, vocab: Vocabulary) -> bool:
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
    except Exception:  # noqa: S110 — any artifact failure degrades to rebuild (spec §9)
        return False
    self._attachVocabulary(vocab)
    self.romanUrduSymSpell = freshRoman
    self.arabicUrduSymSpell = freshArabic
    self._reverseMapping = state.reverseMapping
    self.minRomanWordLength = state.minRomanWordLength
    self.maxRomanWordLength = state.maxRomanWordLength
    return True
```

   (Drop the `# noqa` if ruff doesn't flag it — selected rules are E,F,W,I,UP,B; keep the justifying comment either way. Attachment happens only after full verification: no partial state on failure.)
4. `__init__` default path (`vocabularies is None` branch, ~line 659): replace `self.addVocabulary(vocab)` with:

```python
else:
    if not self._installDefaultArtifact(vocab):
        self.addVocabulary(vocab)
```

5. Docstrings (spec §11): `__init__` notes the artifact fast path + silent fallback; `addVocabulary` notes attach-without-rebuild split; `_attachVocabulary`/`_installDefaultArtifact` get Google-style docstrings with `Example` sections where runnable.

- [ ] **Step 4: Run to verify passing**

Run: `uv run pytest tests/test_engine.py -v` → PASS.

- [ ] **Step 5: Docs sync**

`CHANGELOG.md` `[Unreleased]` — one `### Added` and one `### Changed` bullet using the spec §11 wording verbatim (117 ms → ~50 ms at 5k; 100k figures explicitly labeled estimates from the scaling probe; `build-index` regeneration note).
`AGENTS.md` — Repository Layout gains: `_indexartifact.py` (RAIF format layer, private), `DefaultIndex.raif` (bundled precompiled default index, generated — never hand-edited), and the regeneration rule: after any `UrduWords5k.sym` change run `uv run romanalfaz build-index src/romanalfaz/UrduWords5k.sym -o src/romanalfaz/DefaultIndex.raif`; the guard test catches omissions.

- [ ] **Step 6: Full gate**

Run: `uv run ruff check .` → clean; `uv run pyrefly check` → 0 errors; `uv run pytest -q` → all pass (220+ passed, 9 skipped baseline).

- [ ] **Step 7: Commit**

```bash
git add src/romanalfaz/engine.py tests/test_engine.py CHANGELOG.md AGENTS.md
git commit -m "feat: load bundled index artifact on default cold start"
```

---

### Task 5: Benchmark Metric + Record

**Files:**
- Modify: `tests/test_benchmark.py` (new `coldInitRebuildMs` metric)
- Modify: `tests/benchmark_history.json` (written by the benchmark run)

**Interfaces:**
- Consumes (Task 4): monkeypatch seam `romanalfaz.engine.loadDefaultIndex`; existing `Measurement`/`BenchmarkSnapshot`/`_writeBenchmarkRecord` machinery (record keys on `git rev-parse HEAD`, stamps `dirty` from porcelain status).
- Produces: per-commit record entries carrying both `coldInitMs` (default = artifact path) and `coldInitRebuildMs` (fallback path).

- [ ] **Step 1: Implement the metric** — in `tests/test_benchmark.py`, follow the existing snapshot/measurement pattern: measure a forced-fallback cold init by monkeypatching `romanalfaz.engine.loadDefaultIndex` to return `None`, timing `RomanAlfaz()` construction, and store as `results["coldInitRebuildMs"]` (microseconds→ms conversion matching `coldInitMs`' `* 1e3` convention at ~line 321). Docstring: one line stating it measures the fallback rebuild path, since the default path now loads the artifact.

- [ ] **Step 2: Commit the metric code first** (record hygiene: clean `dirty:false` requires benchmarking at the commit that contains the code)

```bash
git add tests/test_benchmark.py
git commit -m "test: add cold-init rebuild benchmark metric"
```

- [ ] **Step 3: Run the benchmark at that commit**

Run: `ROMANALFAZ_BENCHMARK=1 uv run pytest tests/test_benchmark.py -s -q`
Expected: 9 passed; printed timings include the new metric; record written for the new HEAD.

- [ ] **Step 4: Verify the record** — read `tests/benchmark_history.json`: new entry keyed by the current HEAD sha, `"dirty": false`, containing both `coldInitMs` and `coldInitRebuildMs`. Sanity bands: `coldInitMs` ~45–55 ms (was ~146), `coldInitRebuildMs` ~110–135 ms. Out of band → investigate before committing the record.

- [ ] **Step 5: Commit the record + final gate**

```bash
git add tests/benchmark_history.json
git commit -m "test: record benchmark metrics for the index artifact commit"
```

Then final verification: `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q` → all clean; `git status --short` → empty; `git --no-pager log --oneline -8` shows Tasks 1–5 commits in order.

---

## Self-Review Notes (author)

- Spec coverage: §5.1→Task 1; §5.2 builder→Task 2, install/split/init→Task 4; §5.3→Task 2; §6→Task 1; §7→Task 4; §8→Task 4 tests (canary/isolation/observer); §9→Task 1 validation matrix + Task 4 fallback/install-failure tests; §10→Tasks 1–5 test steps; §11→Task 2 (cli docstring), Task 4 (CHANGELOG/AGENTS/docstrings); §12 packaging→Task 3 Step 5; §14 gates→Task 4 Step 6, Task 5 Steps 3–5.
- Naming note: spec §5.2 wrote `buildDefaultIndexArtifact`; the plan spells it `_buildDefaultIndexArtifact` per AGENTS.md private-by-default (spec itself calls it a "private function"). Recorded here, not a behavior deviation.