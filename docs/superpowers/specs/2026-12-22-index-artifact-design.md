# Default Index Artifact Design

- **Date:** 2026-12-22
- **Status:** Approved in chat (design), pending spec review
- **Branch:** `fix/optimize`
- **Scope:** Bundle a precompiled SymSpell index for the default vocabulary so cold
  starts load it instead of rebuilding. Mechanism lands now against the current 5k
  bundled list; the ~100k-word list arrives later as a data change with no code edits.

## 1. Motivation (measured, not estimated)

All numbers from scratch probes run on this machine at HEAD `760190c`
(`index_cache_probe.py`, `index_cache_scaling.py` in the OpenCode temp dir; medians of
3–9 trials):

| Quantity | Value |
|---|---|
| Full cold `RomanAlfaz()` init | ~117 ms median |
| `Vocabulary.load` (file parse) | ~7.3 ms |
| Delete-index build, both SymSpells | ~93 ms |
| Romanization + reverse-map + commit + shell | ~17 ms |
| Artifact load, both SymSpells (`load_pickle`) | ~32 ms |
| Full artifact apply (in-memory) | ~41–44 ms |
| Artifact size at 5k | 1.83 MiB raw / 572 KiB gzipped |
| Serialize-once cost | ~29 ms |

cProfile self-time attributes ~95% of the rebuild to delete-variant generation
(`_edits`, `create_dictionary_entry`, `set.add`, `list.append`). The delete index is
therefore the right thing to cache.

Scaling probe (synthetic vocabs, 20k→80k rows double cleanly): build is linear at
~65 ms/1k words (per-word cap), deserialize linear at ~11 ms/1k, gzip artifact
~135–150 KiB/1k with per-word size *shrinking* as delete-string collisions saturate,
build memory ~3 MB/1k. At the ~100k target: build ~6.7 s vs load ~1.1 s
(~5–6× win), artifact ~46 MiB raw / ~13 MiB gzipped, ~300 MB memory.

Prototype correctness: an artifact-applied engine produced `suggest()` output
identical to the freshly built engine on a 6-word probe.

## 2. Goals

1. Cold start with the default vocabulary loads a precompiled index shipped inside
   the package; no cache directory, no user-space state.
2. Zero observable behavior change: `vocabularies` property, the observer contract
   (mutation → `_recompileLookup`), determinism across hash seeds, and error types
   all stay exactly as today.
3. The artifact can never break the engine: any artifact problem degrades silently
   to today's rebuild path.
4. Stale artifacts are detectable for free: the header records the sha256 of the
   bundled `.sym` bytes; a guard test fails the suite when the list changes without
   regeneration.
5. The mechanism scales to 100k without code changes (regeneration is one CLI run).

## 3. Non-goals

- User-space / runtime-built vocabulary caching (bundled default only).
- Incremental index updates — `_recompileLookup` stays a full atomic rebuild.
- An opt-out knob or public API surface. `__all__` is untouched.
- The 100k word list itself (data task, later).
- New dependencies, new tooling config, CI changes.
- Wheel-size policy at 100k (~13 MiB committed artifact) — decided when the list
  arrives, not now.

## 4. User-visible behavior

- `RomanAlfaz()` (default path) cold start drops from ~117 ms to ~48–51 ms at 5k
  (vocab parse ~7 ms + artifact load ~41–44 ms), roughly 2.3–2.4×.
- `RomanAlfaz(vocabularies=[...])` (explicit vocabularies, including `[]`) is
  unchanged: no artifact involvement.
- First mutation or `addVocabulary` after startup pays the full rebuild, exactly as
  today (~110 ms at 5k; ~6.7 s at 100k).
- New CLI command: `romanalfaz build-index <input.sym> -o <out.raif>` (maintainer
  tool, not a runtime dependency).

## 5. Architecture

Dependency direction: `cli → engine → _indexartifact`. `_indexartifact` imports
nothing from `engine` or `cli`.

### 5.1 New private module `src/romanalfaz/_indexartifact.py`

Format layer only. Private by default per AGENTS.md (no `__all__` change; autodoc
skips it). Contents:

- Constants (SCREAMING_SNAKE_CASE, module-private by virtue of the `_` module):
  - `MAGIC = b"RAIF"`
  - `FORMAT_VERSION = 1`
  - `DEFAULT_ARTIFACT_FILENAME = "DefaultIndex.raif"` — fixed name independent of
    the `.sym` name, so a future 100k rename does not ripple.
- `_IndexArtifact(NamedTuple)` — deserialized payload:
  `romanBlob: bytes`, `arabicBlob: bytes`,
  `reverseMapping: defaultdict[str, set[tuple[str, int]]]`,
  `minRomanWordLength: int | None`, `maxRomanWordLength: int | None`.
- `readHeader(data: bytes) -> dict | None` — parses magic + header length + JSON
  header; `None` on any mismatch. Used by the loader, the guard test, and the CLI.
- `loadDefaultIndex(symPath: Path) -> _IndexArtifact | None` — reads `symPath`
  bytes, computes sha256, resolves the artifact beside the module
  (`Path(__file__).parent / DEFAULT_ARTIFACT_FILENAME`), validates the header
  against that hash and `FORMAT_VERSION`, deserializes the payload. **Returns
  `None` on any failure and never raises** — it catches `Exception` wholesale:
  corrupt or hostile-shaped payloads can surface as any of OSError, EOFError,
  ValueError, TypeError, KeyError, IndexError, or pickle/gzip-specific errors, and
  degradation to rebuild is the designed failure mode.
- `serializeDefaultIndex(*, symBytes, romanBlob, arabicBlob, reverseMapping,
  minRomanWordLength, maxRomanWordLength, wordCount) -> bytes` — builds the header
  (`packageVersion` via `importlib.metadata.version("romanalfaz")`; `wordCount` is
  an explicit parameter supplied by the caller, which knows the loaded Vocabulary
  size) and the container. Pure format function; the build orchestration lives in
  `engine`.

### 5.2 Engine changes (`src/romanalfaz/engine.py`)

- Import seam: `from ._indexartifact import loadDefaultIndex` (direct name import,
  matching the existing `from .urduspell import normalize` style; also gives tests a
  clean monkeypatch seam on `romanalfaz.engine.loadDefaultIndex`).
- Split `addVocabulary` into:
  - `_attachVocabulary(vocab)` — the existing append + `onChangeCallbacks`
    registration, minus the rebuild.
  - `addVocabulary(vocab)` — `_attachVocabulary(vocab)` + `self._recompileLookup()`.
    Public behavior identical.
- New private method `_installDefaultArtifact(vocab) -> bool` (resolves the
  default sym path via `_getDefaultWordsFilename()`):
  1. `state = loadDefaultIndex(symPath)`; bail out (`False`) if `None`.
  2. Build both fresh SymSpells with `_newEditDistance()`; `load_pickle(blob,
     from_bytes=True)` each; **treat a `False` return (symspellpy `data_version`
     mismatch) as failure**.
  3. On any exception: `False`, engine untouched.
  4. On success: `self._attachVocabulary(vocab)` then atomically assign
     `romanUrduSymSpell`, `arabicUrduSymSpell`, `_reverseMapping`,
     `minRomanWordLength`, `maxRomanWordLength` (build-fresh-then-commit, same
     pattern as `_recompileLookup` STAGE 5). Returns `True`.
  Attachment happens only after full verification, so a failure leaves no partial
  state.
- `__init__` default path (`vocabularies is None`) becomes:

  ```python
  vocab = Vocabulary.load(symPath)          # DictionaryNotFoundError unchanged
  if not self._installDefaultArtifact(vocab):
      self.addVocabulary(vocab)             # today's full rebuild
  ```

  The default Vocabulary is parsed and attached even on the artifact path (+~7 ms):
  the observer contract requires the live counter so any later mutation rebuilds
  from the complete default data.
- New module-level private function `buildDefaultIndexArtifact(symPath: Path)
  -> bytes`: loads the Vocabulary, builds `RomanAlfaz(vocabularies=[vocab])`,
  extracts `save_pickle(to_bytes=True)` blobs from both SymSpells plus
  `_reverseMapping` and min/max stats, delegates to
  `_indexartifact.serializeDefaultIndex`. Index-state extraction stays in `engine`
  (it owns the state fields).

### 5.3 CLI (`src/romanalfaz/cli.py`)

- New subcommand `build-index`: positional `input` (the `.sym`), `-o/--output`
  (required), matching the verb-style commands and the `merge`/`subtract` output
  convention.
- `commandBuildIndex(args)`: calls `engine.buildDefaultIndexArtifact`, writes the
  bytes, prints `wrote <N> words to <path>` on stderr (mirrors `normalize`).
  Catches `(OSError, ValueError, AssertionError)` — a malformed or unmappable
  vocabulary fails with `error: ...` on stderr and exit code 1, never a traceback.
- Module docstring command list gains a `build-index` line.

## 6. File format (`RAIF`)

```
offset  size  field
0       4     MAGIC b"RAIF"
4       4     u32 big-endian (struct ">I"): length N of the UTF-8 JSON header
8       N     JSON header
8+N     ...   gzip-compressed pickle payload
```

JSON header schema:

```json
{
  "format": 1,
  "symSha256": "<hex sha256 of the source .sym bytes>",
  "packageVersion": "0.3.0a3",
  "wordCount": 4994
}
```

- Validation gate: `MAGIC` + `format == FORMAT_VERSION` + `symSha256` match.
  `packageVersion` and `wordCount` are diagnostic only — a package-version bump
  with an unchanged `.sym` must NOT invalidate the artifact.
- Payload pickle (Python 3.13 default protocol; byte-reproducibility across
  Python versions is explicitly not required — correctness is gated by
  `symSha256`, not by identical bytes):

```python
{
  "roman":  <bytes from romanUrduSymSpell.save_pickle(to_bytes=True)>,
  "arabic": <bytes from arabicUrduSymSpell.save_pickle(to_bytes=True)>,
  "reverse": <pickled defaultdict[str, set[tuple[str, int]]]>,
  "minRomanWordLength": int | None,
  "maxRomanWordLength": int | None,
}
```

- SymSpell state rides inside symspellpy's own `save_pickle` blobs, inheriting its
  `data_version`/settings validation: on a symspellpy upgrade that changes the
  internal format, `load_pickle` returns `False` (or the blob settings simply
  overwrite identical defaults) and the engine falls back to rebuild.
- `symspellpy.save_pickle(to_bytes=True)` returns an uncompressed pickle (its
  `compressed` flag applies only to file paths); the container applies its own
  gzip layer, so compression is uniform.
- Expected size at 5k: ~570 KiB. At 100k: ~13 MiB (see §12).

## 7. Cold-start data flow

```
RomanAlfaz()  (vocabularies is None)
  ├─ Vocabulary.load(defaultSymPath)            # ~7 ms; errors unchanged
  ├─ _installDefaultArtifact(vocab)
  │    ├─ loadDefaultIndex(symPath)             # read sym bytes → sha256 →
  │    │    read RAIF → validate header →       # gunzip → pickle → _IndexArtifact
  │    │    deserialize payload                 # ~39 ms total; None on any failure
  │    ├─ fresh SymSpell ×2 + load_pickle blobs # verify True returns
  │    └─ attach vocab (no rebuild) + atomic install of all five state fields
  └─ fallback: addVocabulary(vocab)             # today's full rebuild (~110 ms)
```

Cold start with a valid artifact: ~48–51 ms at 5k (vs ~117 ms). The artifact file is
read-only shared state; every engine instance loads its own copy — no cross-process
sharing or locking concerns.

## 8. Interaction with user vocabularies and recompilation

- The artifact applies **only** to the default path and is keyed to the bundled
  `.sym` hash. User-supplied vocabularies never participate in artifact creation,
  validation, or loading.
- The installed artifact state is ordinary engine state. The first mutation or
  `addVocabulary` triggers `_recompileLookup`, which rebuilds **fully** from the
  union of all attached vocabularies and atomically replaces symspells, reverse
  mapping, and stats. There is no incremental-update path and no special-casing of
  artifact-derived state anywhere in the rebuild.
- `removeVocabulary(defaultVocab)` likewise triggers a normal rebuild from the
  remainder.
- Consequence (accepted, pre-existing): at 100k the "one rebuild per mutation"
  contract costs ~6.7 s per change. This design neither worsens nor fixes that;
  batch cascading remains a deferred item.

## 9. Error handling

| Failure | Behavior |
|---|---|
| Artifact file missing | silent fallback to rebuild |
| Corrupt / truncated / garbage payload | silent fallback |
| `symSha256` mismatch (stale artifact) | silent fallback |
| Unknown `format` version | silent fallback |
| symspellpy `data_version` mismatch (`load_pickle` → `False`) | silent fallback |
| Exception during fresh-SymSpell construction/install | silent fallback, engine untouched |
| `Vocabulary.load` failure | `DictionaryNotFoundError` — unchanged, artifact never attempted |

No runtime logging or stderr noise on fallback (consistent with the library's
current silence); maintainer mistakes are caught by the guard test (§10), not by
runtime warnings. The artifact can only ever degrade cold-start speed, never
correctness.

## 10. Testing strategy

One new test file mirroring the new module, plus extensions of existing files
(AGENTS.md: one test file per source module; classes mirror the module under test).

### `tests/test_indexartifact.py` (new)

- **Round-trip:** `serializeDefaultIndex` → `loadDefaultIndex` returns an equal
  `_IndexArtifact` (blobs, reverse mapping, stats).
- **Validation matrix** (each returns `None` / is rejected): bad magic; header
  hash tampered (valid artifact, wrong `symSha256`); `format` bumped to 2;
  truncated container; garbage bytes; corrupt gzip body; payload missing a key.
- **`readHeader`:** parses a well-formed container; `None` on the same bad inputs.
- **Guard test (bundled data):** sha256 of bundled `UrduWords5k.sym` equals
  `symSha256` in bundled `DefaultIndex.raif`'s header; header `wordCount` matches
  the loaded Vocabulary size. Fails the suite whenever the list changes without
  regeneration. Header-only parse, so it stays fast.
- **Determinism:** two consecutive `loadDefaultIndex` calls produce equal state;
  restored reverse-mapping sets compare equal to runtime-built ones as *sets*
  (iteration order may legitimately differ; ordering is `suggest()`'s contract,
  covered below).

### `tests/test_engine.py` (extended)

- **Equivalence:** default `RomanAlfaz()` (artifact path) vs forced-rebuild engine
  (`monkeypatch` `romanalfaz.engine.loadDefaultIndex` → `None`): structural
  equality of `_words`/`_deletes` on both SymSpells, `_reverseMapping`,
  `minRomanWordLength`, `maxRomanWordLength`, and identical `suggest()` output
  (all three tiers, `Suggestion` triples) over a word sample.
- **Observer contract on the artifact path:** `ra.vocabularies == (defaultVocab,)`;
  `defaultVocab.add(word)` fires the rebuild (word then found by `suggest`/
  `hasWord`); `removeVocabulary` works afterwards.
- **Fallback seam:** monkeypatched `loadDefaultIndex → None` yields a working
  engine identical to today's behavior; a raising `loadDefaultIndex` is impossible
  by contract (loader never raises), so the monkeypatch target is the None path.
- **Hash-seed invariance:** extend `_suggestTier1UnderSeed` (subprocess helper,
  line ~788) to run under both paths — artifact (default) and forced fallback
  (env-var-controlled monkeypatch inside the subprocess snippet) — asserting
  identical tier-1 output across seeds 0 and 12345 on both paths. Unpickled sets
  must not leak iteration order into output.

### `tests/test_cli.py` (extended)

- `build-index` happy path: build from a small temp `.sym` → output starts with
  `RAIF` magic → `readHeader` hash matches the source → an engine installed from
  the artifact equals the directly built engine.
- `build-index` error path: malformed input → exit code 1, `error:` on stderr, no
  traceback.
- `buildParser` includes `build-index` with required `-o`.

### Benchmark (`tests/test_benchmark.py`)

- **Metric refinement (flagged for veto):** the approved design said
  `coldInitArtifactMs`, but after landing, the default path *is* the artifact
  path, so the existing `coldInitMs` metric already measures it. The new metric
  therefore becomes **`coldInitRebuildMs`**: the fallback path cost, measured by
  monkeypatching `loadDefaultIndex` → `None` (or equivalent direct
  `Vocabulary.load` + `addVocabulary` construction). Each per-commit record then
  carries both numbers, and the history diff shows the win without ambiguity.
- Record committed at the landing commit per the established flow (code commit →
  benchmark at that commit → record commit).

## 11. Docs & repo sync

- **CHANGELOG.md** `[Unreleased]`:
  - Added: bundled precompiled default index (`DefaultIndex.raif`); default-engine
    cold start loads it instead of rebuilding (~117 ms → ~50 ms at 5k; expected
    ~5–6× at the planned 100k scale — the 100k figure is an estimate from the
    scaling probe, not a measurement of this feature). New `build-index` CLI
    command; regenerate after any `.sym` change (guard test enforces).
  - Changed: cold start falls back silently to a full rebuild if the artifact is
    missing or invalid. No observable behavior change otherwise.
- **AGENTS.md**: Repository Layout gains `_indexartifact.py`, `DefaultIndex.raif`,
  and the `build-index` regeneration note (artifact must be regenerated whenever
  `UrduWords5k.sym` changes; the suite's guard test catches omissions).
- **`cli.py` module docstring**: command list gains `build-index`.
- **Engine docstrings**: `__init__`/`addVocabulary` docstrings note the artifact
  fast path and the attach-without-rebuild semantics; `_attachVocabulary` and
  `_installDefaultArtifact` get Google-style docstrings with `Example` sections
  where runnable.
- No README change in this scope: README documents tier semantics, not startup
  performance; the CHANGELOG and AGENTS.md carry the user/maintainer-facing notes.
- Sphinx: no new public modules; docstring changes only.

## 12. Risks & future work

- **Wheel/repo size at 100k:** ~13 MiB gzipped artifact committed to git and
  shipped in the wheel. Fine at 5k (~570 KiB); at 100k this becomes a policy
  decision (commit vs build-time generation vs alternative distribution). Deferred
  to the data change, by design.
- **Pickle trust boundary:** the artifact is package-bundled, trusted data —
  pickle's trust level equals the package's own. No user-writable cache exists, so
  there is no untrusted-deserialization surface. If a runtime cache is ever added,
  this decision must be revisited (safe format or signed integrity).
- **Packaging:** uv_build is expected to include `DefaultIndex.raif` beside
  `UrduWords5k.sym` without config. Verify by building a wheel and listing its
  contents during implementation. If explicit package-data config is required,
  that is a pyproject change — ask before adding (AGENTS.md: no new tooling
  config without being asked).
- **Stale-artifact window:** between editing the `.sym` and regenerating, the
  guard test fails loudly — intended.
- **Deferred, unchanged:** native migration, batch cascade (the 100k per-mutation
  rebuild cost), fold-alignment normalization, parent-code cache tuning.

## 13. Decision log

| # | Decision | Chosen |
|---|---|---|
| D1 | 100k vocab location | Bundled default (user) |
| D2 | Scope now | Mechanism + generation script against 5k; 100k later (user) |
| D3 | Container approach | Headered RAIF container + full-state restore (user; pickled-only and data-only alternatives rejected) |
| D4 | Default Vocabulary on artifact path | Parse + attach without rebuild (+7 ms buys observer-contract preservation) |
| D5 | Incremental updates | None — full atomic rebuild replaces artifact state |
| D6 | Fallback visibility | Silent; guard test catches maintainer mistakes |
| D7 | CLI subcommand name | `build-index` (veto-able, approved) |
| D8 | Artifact filename | `DefaultIndex.raif`, fixed, sym-name-independent |
| D9 | SymSpell payload form | symspellpy `save_pickle` blobs (free `data_version` validation) |
| D10 | Benchmark metric | `coldInitRebuildMs` replacing the redundant `coldInitArtifactMs` (refinement, flagged for veto at spec review) |

## 14. Verification gates (definition of done)

1. `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q` all clean.
2. Artifact regenerated via the new CLI from the bundled `.sym`; guard test green.
3. Wheel build contains `DefaultIndex.raif` (and `UrduWords5k.sym`).
4. Opt-in benchmark run at the landing commit; `coldInitMs` and
   `coldInitRebuildMs` recorded in `tests/benchmark_history.json` (`dirty: false`),
   record committed separately per the established flow.
5. CHANGELOG/AGENTS/cli-docstring sync committed with the change.