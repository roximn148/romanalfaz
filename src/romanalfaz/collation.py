# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************
"""
The :py:mod:`romanalfaz.collation` module provides Urdu alphabetical collation:
a rank-order sort key that sequences arabic-script Urdu text the way the Urdu
alphabet does, rather than by raw Unicode code point.

Code point order and Urdu alphabetical order diverge for the extended letters:
پ (U+067E), ٹ (U+0679), چ (U+0686), ڈ (U+0688), ڑ (U+0691), ک (U+06A9), گ
(U+06AF) all sit *above* their base letters in code point but *interleave* with
them alphabetically. A plain ``sorted()`` on the strings therefore misorders
tied suggestions; this module supplies the rank-map collation that orders them
correctly.

The rank order is anchored to the CLDR ``ur`` collation tailoring (the
single-character core letter sequence), with one deliberate orthographic
relocation: TEH MARBUTA GOAL (ۃ, U+06C3) is placed in the ta/teh family
immediately after TEH (ت), rather than in CLDR's heh-cluster slot.

Design notes:

* :data:`URDU_COLLATION_ORDER` is the canonical sequence of single characters; a
  character's 1-based position in it *is* its rank.
* :func:`urduSpellCollationKey` normalizes first (via :func:`romanalfaz.urduspell.normalize`),
  then ranks **per character**. Aspirated compounds (base + ھ) are not entries —
  they are recorded as a reference comment below the tuple — so each base
  letter's rank precedes its aspirated neighbours, and a compound sequences
  correctly through its base letter without its own key.
* The key is a ``(rank_tuple, raw_string)`` pair. The trailing raw string makes
  the order total and deterministic even when two inputs normalize to equal
  ranks, removing any dependence on ``PYTHONHASHSEED``.
"""

# TODO(registry): Collation here is specialized to the ``urdu-spell``
# normalization and the Urdu alphabet. A future extension is a registry that
# maps each canonical form (script + normalization method) to its own
# (normalize, rank table, key-function) triple, so collation is no longer
# hardwired to Urdu. Until then, characters outside URDU_COLLATION_ORDER are
# unranked and sort after every ranked character; see urduSpellCollationKey.

# ******************************************************************************
from . import urduspell

# ******************************************************************************
# URDU COLLATION ORDER START
URDU_COLLATION_ORDER: tuple[str, ...] = (
    # --- ALEF family -------------------------------------------------------
    # ALIF (ا) — the anchor of the sequence
    "\u0627",
    # ALIF WITH HAMZA ABOVE (أ)
    "\u0623",
    # ALIF MADDA (آ)
    "\u0622",
    # --- BE family ---------------------------------------------------------
    # BE (ب)
    "\u0628",
    # PE (پ)
    "\u067e",
    # --- TE family ---------------------------------------------------------
    # TE (ت)
    "\u062a",
    # TA MARBUTA GOAL (ۃ) — relocated into the ta/teh family (CLDR places it
    # in the heh cluster); an orthographic judgement call for this table.
    "\u06c3",
    # TTE (ٹ) — retroflex TE
    "\u0679",
    # SE (ث) — the "s" of SAHIB, not SEEN
    "\u062b",
    # --- JEEM family -------------------------------------------------------
    # JEEM (ج)
    "\u062c",
    # CHE (چ)
    "\u0686",
    # --- HE (central) / KHE -------------------------------------------------
    # HE (ح) — central heh, no dot
    "\u062d",
    # KHE (خ)
    "\u062e",
    # --- DAL family --------------------------------------------------------
    # DAL (د)
    "\u062f",
    # DDAL (ڈ) — retroflex DAL
    "\u0688",
    # ZAL (ذ)
    "\u0630",
    # --- RE family ---------------------------------------------------------
    # RE (ر)
    "\u0631",
    # RRE (ڑ) — retroflex RE
    "\u0691",
    # ZE (ز)
    "\u0632",
    # ZHE (ژ)
    "\u0698",
    # --- SEEN / SHEEN ------------------------------------------------------
    # SEEN (س)
    "\u0633",
    # SHEEN (ش)
    "\u0634",
    # --- emphatic SAD / DAD ------------------------------------------------
    # SUAD (ص)
    "\u0635",
    # ZUAD (ض)
    "\u0636",
    # --- emphatic TAH / ZAH ------------------------------------------------
    # TO'E (ط)
    "\u0637",
    # ZO'E (ظ)
    "\u0638",
    # --- AIN / GHAIN -------------------------------------------------------
    # AIN (ع)
    "\u0639",
    # GHAIN (غ)
    "\u063a",
    # FE (ف)
    "\u0641",
    # QAF (ق)
    "\u0642",
    # --- KAF / GAF family --------------------------------------------------
    # KAF (ک) — Urdu/Persian kaf
    "\u06a9",
    # GAF (گ)
    "\u06af",
    # --- LAM family --------------------------------------------------------
    # LAM (ل)
    "\u0644",
    # --- MEEM family -------------------------------------------------------
    # MEEM (م)
    "\u0645",
    # --- NOON family -------------------------------------------------------
    # NOON (ن)
    "\u0646",
    # NOON GHUNNA (ں) — nasalized noon, a child of NOON placed after it
    "\u06ba",
    # --- WAO family --------------------------------------------------------
    # WAO (و)
    "\u0648",
    # WAO WITH HAMZA ABOVE (ؤ)
    "\u0624",
    # --- HE GOAL family ----------------------------------------------------
    # HE GOAL (ہ) — Urdu word-final heh
    "\u06c1",
    # HE GOAL WITH HAMZA ABOVE (ۂ)
    "\u06c2",
    # HE DO CHASHMI (ھ) — the aspirating heh, standalone
    "\u06be",
    # HAMZA (ء) — standalone glottal stop
    "\u0621",
    # --- CHOTI YE family ---------------------------------------------------
    # CHOTI YE (ی) — i-form yeh
    "\u06cc",
    # CHOTI YE WITH HAMZA ABOVE (ئ)
    "\u0626",
    # --- BARI YE family ----------------------------------------------------
    # BARI YE (ے) — u/aa-form yeh
    "\u06d2",
    # BARI YE WITH HAMZA ABOVE (ۓ)
    "\u06d3",
)
# URDU COLLATION ORDER END

# Aspirated inventory (reference only — not collation entries): each base letter
# above forms an aspirated counterpart by adding HE DO CHASHMI (ھ, U+06BE).
# These are deliberately not ranked as units; an aspirated word sequences through
# its base letter's rank. In base-letter order:
#   بھ پھ تھ ٹھ جھ چھ دھ ڈھ رھ ڑھ کھ گھ لھ مھ نھ ںھ وھ یھ

"""
The canonical Urdu alphabetical sequence: the 46 single-character CLDR ``ur``
core letters, with TEH MARBUTA GOAL (ۃ) relocated into the ta/teh family. A
character's 1-based position in this tuple is its collation rank.

Aspirated compounds (a base letter + HE DO CHASHMI, ھ U+06BE) are deliberately
not entries; they are recorded as the reference comment above and sequence
through their base letter's rank. Keeping the table to single characters keeps
the rank map one-to-one with characters.
"""


# ******************************************************************************
# Weight added to the code point of a character outside the collation table, so
# every unranked character sorts after every ranked one (ranks are 1..46).
_UNRANKED_BASE: int = 1 << 16

# Character -> rank, derived from URDU_COLLATION_ORDER. Every entry is a single
# character (the tuple holds no compounds), so the map is one-to-one with the
# order; aspirated compounds sequence through their base letter's rank.
_COLLATION_RANK: dict[str, int] = {
    entry: rank
    for rank, entry in enumerate(URDU_COLLATION_ORDER, start=1)
}
"""
Maps each ranked single character to its 1-based position in
:data:`URDU_COLLATION_ORDER`. Built at import from the canonical order, so the
two can never drift apart.
"""


# ******************************************************************************
def _charRank(char: str) -> int:
    """Maps one character to its collation weight.

    A ranked character weighs its position in :data:`URDU_COLLATION_ORDER`; an
    unranked character weighs after every ranked character, ordered by code
    point.

    Args:
        char (str): A single character.

    Returns:
        int: The collation weight for ``char``.

    Example:
        >>> from romanalfaz.collation import _charRank
        >>> _charRank("\u0627")  # ALIF, first in the order
        1
    """
    rank = _COLLATION_RANK.get(char)
    if rank is not None:
        return rank
    return _UNRANKED_BASE + ord(char)


# ******************************************************************************
def urduSpellCollationKey(text: str) -> tuple[tuple[int, ...], str]:
    """Builds a sort key that sequences arabic-script Urdu text by Urdu
    alphabetical order.

    Expected input: a string of arabic-script Urdu. The function folds it to
    canonical form with :func:`romanalfaz.urduspell.normalize` (the
    ``urdu-spell`` method), then weights each character by :func:`_charRank`.
    The result is a 2-tuple ``(rank_tuple, raw_string)``: the rank tuple
    carries the collation order, and the trailing raw string guarantees a
    total, deterministic order even when two inputs normalize to equal ranks.

    Limitations: collation is specialized to the ``urdu-spell`` canonical form
    and the Urdu alphabet. Characters outside :data:`URDU_COLLATION_ORDER` (latin
    letters, digits, punctuation, or any other script) are unranked and sort
    after every ranked character by code point. A canonical form that is not
    arabic-script Urdu would need a rank table of its own; see the module-level
    TODO for the planned collation registry.

    Use this as the ``key`` of :func:`sorted` (or of a ``sorted`` tiebreak) to
    order arabic-script Urdu text alphabetically instead of by code point:

    Example:
        >>> from romanalfaz.collation import urduSpellCollationKey
        >>> # Urdu order places PEH (پ) before THEH (ث), though ث has the
        >>> # lower code point.
        >>> urduSpellCollationKey("\u067e") < urduSpellCollationKey("\u062b")
        True

    Args:
        text (str): The arabic-script Urdu text to collate.

    Returns:
        tuple[tuple[int, ...], str]: ``(rank_tuple, raw_string)``, suitable as
        a ``sorted`` key.
    """
    normalized = urduspell.normalize(text)
    rankTuple = tuple(_charRank(char) for char in normalized)
    return (rankTuple, text)
