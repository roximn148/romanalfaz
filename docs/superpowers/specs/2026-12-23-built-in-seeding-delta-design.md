# Built-In Seeding and Delta Mutations Design

- **Date:** 2026-12-23
- **Status:** Approved in chat (design), pending spec review
- **Branch:** `fix/optimize` (base `ff5e804`, plus formatting commit `206303e`)
- **Amends:** `2026-12-22-index-artifact-design.md` — §3 (non-goal re-scoped), §5.2
  (artifact install path), §8 (superseded), decisions D4/D5 (see §12)
- **Scope:** Internalize the built-in vocabulary as engine-private frozen seed state
  (artifact on hit, compiled from the bundled `.sym` on fallback), seeded once and
  never recompiled; replace per-mutation full recompilation with per-vocabulary
  contribution deltas so custom mutation cost is O(custom), never O(built-in).

## 1. Motivation (measured, plus verified mechanics)

The landed index artifact made cold start load the bundled index instead of
rebuilding it: `coldInitMs` 146.29 → 80.22 at 5k (commit `26d2e0f`, benchmark
record `dirty:false`); steady-state artifact apply ~54 ms vs rebuild 124–153 ms.
Two costs remain, both verified against the code at `ff5e804`:

1. **Every custom mutation pays for the built-in base.** `_recompileLookup`
   (engine.py:849-952) rebuilds the unified index from the union of all attached
   vocabularies, and the built-in vocabulary is attached and subscribed
   (`_installDefaultArtifact` → `_attachVocabulary`, engine.py:815). Adding one
   word to a small custom vocabulary re-processes all 4,994 built-in words —
   ~124–139 ms at 5k measured; the artifact spec's scaling probe estimates
   ~6.7 s per mutation at a 100k base (estimate, not a measurement of this design).
2. **Explicit lists bypass the frozen index with no way back.** The artifact path
   exists only in the `__init__` `None` branch; any explicit list — even one
   carrying baseline content — goes through full recompile, and the API has no
   clean way to say "include the built-in" independently of the list.

The DIY-loop pathology that motivated the original deferral (N mutations on an
attached vocabulary → N full rebuilds) is subsumed: with delta mutations, a loop
of `add` calls costs O(loop) instead of O(N × union).

Verified symspellpy mechanics the design leans on (6.10.1 probes on this machine):

- `create_dictionary_entry` accumulates frequency on existing keys and creates
  delete variants for new words (~37 µs/word; ~29 delete variants/word at
  distance 2).
- `delete_dictionary_entry` removes the word from `_words` and prunes its name
  from every delete-variant list, but leaves empty lists behind (probe: 10 empty
  keys remained); it rescans `_max_length` in O(N) only when the deleted word was
  the longest.
- `.words` and `.deletes` expose live mutable references through their properties.
- Delete entries are frequency-independent: frequency changes never require
  variant regeneration.

## 2. Goals

1. The built-in base is engine-private frozen seed state: seeded once at init
   from the artifact (fallback: compiled from the bundled `.sym`), never
   recompiled, never exposed, never subscribed.
2. `__init__` gains a separate `includeBuiltIn` boolean — the sole built-in
   control, decoupled from the custom-vocabulary list.
3. Custom-vocabulary mutation cost is O(that vocabulary's words), never
   O(built-in). The built-in base is paid once, at init.
4. A single unified index: `suggest()`, `wordSegmentation`, and `hasWord` consume
   the same single-index structures as today — no query-path changes, no merge
   logic.
5. The equivalence discipline carries over: the delta path is provably equal to
   a full rebuild by construction, pinned by tests.
6. Atomicity preserved: a failed validation leaves prior state intact, exactly
   as today's build-fresh-then-commit.

## 3. Non-goals

- symspellpy-internal incremental patching (re-scoped amendment of the artifact
  spec's "no incremental index updates" non-goal: engine-level contribution
  diffing over the public API is now in scope; library-internal incrementalism
  remains out).
- Cross-mutation coalescing or dirty-flag deferral — each mutation still
  recomputes its notifying vocabulary's full contribution (O(vocab)); no
  batch/flush semantics are added.
- True incremental per-word mutation of isolated sequential edits beyond delta
  application.
- The 100k word list itself (data task, later).
- New dependencies, new tooling config, CI changes, `__all__` changes.
- Thread safety (unchanged; current code is single-threaded).
- A public API for base inspection — the base is deliberately unreachable.

## 4. User-visible behavior

### 4.1 Construction (Package B — breaking)

```python
RomanAlfaz(vocabularies: list[Vocabulary] | None = None, includeBuiltIn: bool = True)
```

- `includeBuiltIn=True` (default): the engine seeds the built-in base. The list
  is purely custom. `None` and `[]` both mean "no custom vocabularies".
- `includeBuiltIn=False`: no base is seeded; the list is the whole engine.
  `RomanAlfaz(includeBuiltIn=False)` is the empty engine.
- The `vocabularies` property returns custom vocabularies only — the built-in
  never appears, so `len(RomanAlfaz().vocabularies) == 0` (was 1).
- A caller passing baseline content explicitly as a custom vocabulary now gets
  additive semantics: base seed + the list's words sum. Use
  `includeBuiltIn=False` if that content should be the only source. (Today such
  a caller bypasses the artifact entirely; the silent double-count is a Package B
  cost, documented in the migration notes, §9.)

### 4.2 Mutations

- Custom vocabulary mutations fire deltas, not full recompiles: cost
  O(notifying vocabulary) — ~37 µs/word-class operations at 5k scale instead of
  ~124–139 ms.
- `setCompleted` produces an empty delta — a near no-op (today it fires a full
  rebuild).
- The unmapped-character `AssertionError` still propagates from the triggering
  mutation with prior state intact; the raising frame moves from
  `_recompileLookup` to the delta pre-pass (§5.4).
- `addVocabulary`/`removeVocabulary` operate on custom vocabularies only; the
  duplicate `addVocabulary` no-op guard is preserved.

### 4.3 Unchanged

- Query paths (`suggest`, `wordSegmentation`, `hasWord`), tier semantics,
  ranking, collation tie-breaks, determinism across hash seeds.
- `Vocabulary` class surface: `add`, `remove`, `replace`, `setCompleted`,
  `load`, `save`, `_notifyChanges` (zero-arg observer seam).
- Artifact format, `build-index` CLI, guard test, silent-fallback discipline.

## 5. Architecture

Dependency direction unchanged: `cli → engine → _indexartifact`. All new names
are `_`-private in `engine.py`; `__all__` untouched.

### 5.1 Built-in seeding (init)

```
__init__(vocabularies, includeBuiltIn=True)
  ├─ fresh SymSpells + empty structures (existing init)
  ├─ self._vocabularies = []                    # custom only
  ├─ if includeBuiltIn: _seedBuiltIn()
  │    ├─ artifact hit: loadDefaultIndex → install the five live structures
  │    │   from the payload; retain base stats (min/max) from the payload
  │    └─ fallback: parse bundled .sym → project → install → retain base data
  └─ for vocab in (vocabularies or []): addVocabulary(vocab)   # snapshot + delta apply
```

- The built-in is no longer a public `Vocabulary`: it never enters
  `_vocabularies`, never appears in the `vocabularies` property, never
  subscribes a callback. Read-only by non-exposure — unreachable means
  unmutable, with no refusal machinery.
- Base word data is retained engine-internally (bare `Counter` vs a private
  `Vocabulary` is a plan decision; it serves the fallback compile and the
  oracle, §5.5). Eager vs lazy parse is also a plan decision: runtime never
  needs base data on the artifact-hit path (deltas never diff the base; stats
  come from the payload), so lazy parse saves the ~7 ms `Vocabulary.load` cost
  at 5k; eager parse matches today's cost exactly. Neither regresses against
  today's artifact path.
- The seeded state *is* the initial live unified index. The base contributes no
  snapshot, no diff, no recompile — ever. Its only ongoing runtime footprint is
  its fixed min/max values, retained for aggregate statistics.

### 5.2 Public API

- The only public-surface change is the `__init__` parameter `includeBuiltIn`
  (camelCase per project style; rename vetoable).
- `vocabularies` property: custom only. No new exported names; `__all__`
  unchanged; autodoc unaffected.
- The `Vocabulary` class and its `load`/`save` surface are unchanged.

### 5.3 Contribution tracking and delta application

Per-vocabulary contribution snapshot (custom vocabularies only), computed with
the *same* pipeline as rebuild STAGE 2b/3 (engine.py:890-929) scoped to one
vocabulary:

- `arabicFreq`: normalized-arabic → frequency
- `romanFreq`: roman → frequency
- `rm2ar`: roman → {arabic: frequency}
- `minLen` / `maxLen` over the vocabulary's romanized words

**The equivalence keystone:** `normalize` and `tafseerUrduAr2Rm` are pure
per-word functions, so *project-then-sum* commutes with *sum-then-project*
(today's STAGE 2, engine.py:883-888, sums before projecting). The delta state
is therefore equal to the rebuild state **by construction**, not merely equal
in tested cases — the test suite pins the construction (§7).

On a mutation notification (zero-arg observer seam preserved; the engine
registers a per-vocabulary callback instead of the shared `_recompileLookup`):

1. **Pre-pass — fallible, runs first.** Recompute the notifying vocabulary's
   contribution. An unmapped-character `AssertionError` raises here, *before
   any live structure is touched*.
2. **Diff.** Signed per-key deltas across the three projections.
3. **Apply — infallible by construction:**
   - New key or frequency increase → `create_dictionary_entry` (accumulates on
     existing keys — verified; identical variant generation to STAGE 4, which
     uses the same entry point, engine.py:934/943).
   - Frequency decrease where the key retains positive aggregate (base or
     another vocabulary still contributes) → direct `words[key] -= d` through
     the live reference; delete entries are frequency-independent, so no
     variant regeneration.
   - Aggregate reaches 0 (possible only with `includeBuiltIn=False` or no other
     contributor) → `delete_dictionary_entry`. Two verified side effects, both
     handled: empty delete lists remain (query-invisible; guarded by a
     query-equivalence test, not assumed away), and the O(N) `_max_length`
     rescan fires only when the longest word is deleted.
   - `_reverseMapping`: drop the stale `(arabic, freq)` tuple, add the new
     one; delete the roman key when its set empties — with explicit key
     deletion, because `defaultdict` access would otherwise create empty sets.
     Flagged now as an implementation pitfall.
   - min/max: recomputed from the base's fixed values plus all custom
     snapshots — O(#custom vocabularies), exact, no incremental-min bookkeeping
     to get wrong.
4. `setCompleted` changes no frequencies → empty delta → near no-op.

Attach and detach reuse the same machinery: `addVocabulary` applies the new
vocabulary's full contribution as one delta (old snapshot empty), and
`removeVocabulary` unregisters the callback, applies the negation of the
snapshot, discards it, and removes the vocabulary from the list — cost
O(removed vocabulary).

A single projection pipeline serves three consumers — fallback seed, delta
apply, and the oracle rebuild (§5.5) — so the three cannot diverge.

### 5.4 Atomicity and failure semantics

Today's commit-or-nothing comes from building fresh structures and swapping
them at STAGE 5 (engine.py:945-952). The delta path gets the identical
guarantee from validate-then-apply ordering: every fallible step (per-word
normalize/romanize validation) runs in the pre-pass; the apply phase is dict
arithmetic plus symspellpy entry calls that cannot fail mid-way. A failed
validation leaves the prior state fully intact — the same observable contract
as today, with the raising frame moved (§4.2).

### 5.5 The fate of `_recompileLookup`

Retained as the **full-rebuild oracle**, extended to rebuild from the retained
base data plus all attached custom vocabularies. Runtime mutations never route
through it — the no-recompile canary (§7.2) pins this. The fallback base
compile at seed time (§5.1) goes through the same projection pipeline directly,
not through `_recompileLookup` (which at seed time would see an empty custom
list).

Keeping the oracle on the full-rebuild path is deliberate: it is the reference
implementation the equivalence backbone compares against, and the only code
path that still exercises the five-stage build. Its docstring and the
AGENTS.md note are updated to record the role change.

### 5.6 Cost model

- Custom mutation: O(notifying vocabulary's words) — the ~37 µs/word-class
  delta operations verified at 5k scale. The built-in base is never
  re-processed.
- Init with built-in: one artifact load (~41–44 ms measured at 5k) [+ base
  parse if eager — plan decision, §5.1] + O(custom) attach deltas.
- The ~6.7 s/mutation figure at 100k dies structurally: mutation cost is
  independent of base scale. The 5k numbers are measured; the 100k
  independence claim is structural (O(custom)) and verified at 5k plus
  synthetic scale, not measured at 100k — labeled an estimate until the opt-in
  benchmark runs (§7.6).

## 6. Error handling

| Failure | Behavior |
|---|---|
| Artifact file missing / corrupt / stale hash / unknown format | Silent fallback to base compile from the bundled `.sym` — unchanged discipline |
| symspellpy `data_version` mismatch (`load_pickle` → `False`) | Silent fallback — unchanged |
| Unmapped character in a custom vocabulary's word | `AssertionError` from the delta pre-pass; prior state intact; propagates from the triggering mutation (frame moved, §4.2) |
| `Vocabulary.load` failure on the fallback seed path | `DictionaryNotFoundError` — unchanged |
| `delete_dictionary_entry` returning `False` (key absent) | Cannot occur by construction — the delta deletes only keys present at zero aggregate; an `assert` guards the invariant |
| Empty delete lists left by deletion | Query-invisible cosmetic divergence from a fresh rebuild; guarded by the equivalence backbone's normalization rule (§7.1) |

No runtime logging or stderr noise (consistent with the library's current
silence). The artifact can still only degrade speed, never correctness.

## 7. Testing strategy

The delta machinery lives in `engine.py`, so its tests extend
`tests/test_engine.py` (AGENTS.md: one test file per source module; classes
mirror the module under test). The plan decides whether a dedicated test class
or a separate file reads clearer.

### 7.1 The equivalence backbone (the spine)

A seeded-RNG property test runs randomized operation sequences —
`add`/`remove`/`replace`/`setCompleted` across two or three custom
vocabularies, `addVocabulary`/`removeVocabulary` attach/detach,
`includeBuiltIn` on/off, artifact-hit vs forced fallback — and after **every**
operation asserts:

1. **Structural equality** with a fresh full rebuild (the `_recompileLookup`
   oracle) across all five committed structures, with one documented
   normalization: empty delete lists are dropped before comparison (the known
   cosmetic divergence; everything else must match exactly).
2. **Exact output equality** of `suggest()` and `wordSegmentation` — no
   normalization there; output is user-visible and must be bit-identical.

Seeded RNG keeps it deterministic and reproducible. This reuses the
equivalence-test pattern landed for the artifact path.

### 7.2 No-recompile canary

A spy on `_recompileLookup` asserting **zero** calls across any mutation
sequence. This pins the cost guarantee — without it, a future edit could
silently revert mutations to full rebuilds and every equivalence test would
still pass (they compare states, not call counts).

### 7.3 Divergence guards

- Empty-delete-list query equivalence: `suggest()`/segmentation identical even
  though internal `deletes` carries empty lists.
- min/max aggregation equals oracle statistics across base+custom combinations,
  including `includeBuiltIn=False` (base stats `None`).
- Hash-seed invariance extended to delta operations (the existing subprocess
  helper runs mutation sequences under both paths).

### 7.4 Redesign of landed pins

The blast radius inventoried against `test_engine.py` at `ff5e804`: observer
round-trip (:1032-1043), isolation mutation (:1118), length assertions (:441,
:1053, :1065), the `[]`-semantics pins (:447-450, :703, :796, :941, :1104),
explicit-list content (:511). Principle: **redesign each to pin the new
contract — never delete coverage.** The artifact hash-guard and wheel check
stay untouched.

### 7.5 New API pins

- `includeBuiltIn=False` + no customs → genuinely empty engine.
- `includeBuiltIn=True` + `[]` → built-in words present in `suggest()` but
  `vocabularies == ()`.
- Duplicate `addVocabulary` no-op preserved.
- Baseline-content-as-custom additive semantics (§4.1) pinned explicitly.

### 7.6 Benchmark

Opt-in (`ROMANALFAZ_BENCHMARK=1`): custom-mutation cost against a synthetic
100k base, demonstrating O(custom). Labeled an estimate until measured;
benchmark hygiene per existing convention (clean tree, `dirty:false` stamp,
record committed separately at the landing commit).

## 8. Docs & repo sync

- **README.md**: construction and `vocabularies` semantics (built-in no longer
  exposed; the `includeBuiltIn` parameter).
- **docs/engine.rst**: the new parameter in the API reference; delta-behavior
  note on mutations.
- **docs/usage.rst**: bulk-load and custom-vocabulary patterns — the documented
  `Vocabulary.load` → `addVocabulary` pattern stays; the DIY-loop cost note is
  updated.
- **AGENTS.md**: amend the observer-contract note — mutations trigger deltas,
  not full recompiles, and the built-in is no longer a `Vocabulary`;
  Repository Layout gains a built-in seeding note.
- **CHANGELOG.md** `[Unreleased]`: Package B breaking changes flagged; the
  mutation-cost win.
- **Engine docstrings**: `__init__`/`addVocabulary`/`removeVocabulary` updated;
  `_recompileLookup` docstring records the oracle role change; Google style
  with runnable `Example` sections per AGENTS.md.
- **Migration notes** (in docs): the §9 inventory, called out prominently
  rather than buried.

## 9. Migration (Package B)

Breaking-change inventory and mechanical migration:

| Today | New | Migration |
|---|---|---|
| `RomanAlfaz()` — built-in attached, `vocabularies` len 1 | Built-in seeded, not exposed, len 0 | None for construction; code indexing `vocabularies` changes |
| `RomanAlfaz([])` — empty engine | Seeds the built-in | Empty engine = `RomanAlfaz(includeBuiltIn=False)` |
| `RomanAlfaz([custom])` — custom only | Silently gains the built-in words | `includeBuiltIn=False` to keep custom-only |
| `removeVocabulary(builtInVocab)` | Not possible — built-in not in the list | n/a |
| Baseline content passed as a custom vocabulary | Additive double-count with the base | `includeBuiltIn=False` if it should be the sole source |

Alpha SemVer (`0.1.0a*`) covers the breaking changes; the version bump is a
separate release-flow decision (AGENTS.md release flow).

## 10. Risks & future work

- **Empty delete lists:** cosmetic divergence from a fresh rebuild,
  query-invisible; guarded by the backbone's normalization rule. A symspellpy
  behavior change would be caught by the guard.
- **`_max_length` O(N) rescan:** fires only when deleting the longest word;
  rare and bounded at 5k (~4,904 words); at 100k it is one rescan per
  longest-word deletion — accepted.
- **`defaultdict` pitfall in `_reverseMapping`:** explicit key deletion,
  pinned by tests (§7.3).
- **Delta/oracle divergence:** structurally impossible via the single
  projection pipeline (§5.3/§5.5) + canary + equivalence backbone.
- **Lazy base parse:** possible refinement saving ~7 ms at 5k on the
  artifact-hit init path; plan decision (§5.1).
- **Wheel/repo size at 100k:** unchanged from the artifact spec — deferred to
  the data change.
- **Deferred, unchanged:** native migration, fold-alignment normalization,
  parent-code cache tuning.

## 11. Decision log

| # | Decision | Chosen |
|---|---|---|
| D1 | Mutation-cost target | Built-in frozen seed + custom-only delta (user) |
| D2 | Index topology | Single unified index; queries unchanged — "a singular index to be used as in the current implementation" (user) |
| D3 | API package | B: `includeBuiltIn=True` default, list purely custom, `None` == `[]` (user) |
| D4 | Read-only semantics | Non-exposure, not enforcement — "never exposed to the user, so it remains effectively read-only" (user) |
| D5 | Delta application | In-place contribution diffing, not copy-and-re-augment (assistant; approved) |
| D6 | Base diffing | Base never diffed; deltas apply to custom vocabularies only (user direction) |
| D7 | `_recompileLookup` | Retained as the full-rebuild oracle; runtime never routes through it (assistant; approved) |
| D8 | Equality rules | Structural equality normalizes empty delete lists; output equality exact (assistant; approved) |
| D9 | Equivalence keystone | Project-then-sum commutes with sum-then-project (assistant; approved) |
| D10 | Parameter naming | `includeBuiltIn` — rename vetoable (assistant proposal) |

## 12. Amends to the 2026-12-22 spec

| Landed item | Amendment |
|---|---|
| §3 non-goal "Incremental index updates — `_recompileLookup` stays a full atomic rebuild" | Re-scoped: symspellpy-internal incrementalism remains out; engine-level contribution diffing over the public API is in. `_recompileLookup` stays a full rebuild — as the oracle, not the mutation path. |
| §5.2 `_installDefaultArtifact(vocab)` attaches the default Vocabulary | Becomes `_seedBuiltIn()`: installs state without attaching any Vocabulary; no observer contract to preserve for the base. |
| §5.2 decision D4 "+7 ms buys observer-contract preservation" | Superseded: the base is never observed or mutated, so the attach-for-observer rationale dissolves; base-data retention form and eager/lazy parse become plan decisions (§5.1). |
| §8 "The first mutation or `addVocabulary` triggers `_recompileLookup`" | Superseded by the delta path (§5.3); §8's deferred "batch cascading" becomes this design. |
| Decision D5 "Incremental updates: None" | Superseded at the engine level; unchanged at the symspellpy level. |

## 13. Verification gates (definition of done)

1. `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q` all clean.
2. Equivalence backbone + no-recompile canary green; hash-seed invariance
   extended and green.
3. Landed-pin redesigns committed with coverage preserved (§7.4); artifact
   hash-guard and wheel check untouched.
4. Opt-in benchmark at the landing commit; the custom-mutation metric recorded
   in `tests/benchmark_history.json` (`dirty: false`), record committed
   separately per the established flow.
5. CHANGELOG/AGENTS/docs/migration sync committed with the change.