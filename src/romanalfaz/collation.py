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
  then ranks **per character**. Aspirated compounds (base + ھ) are not entries,
  so each base letter's rank precedes its aspirated neighbours, and a compound
  sequences correctly through its base letter without its own key.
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
from functools import lru_cache

from . import urduspell

# ******************************************************************************
# COLLATION CACHE
_COLLATION_CACHE_SIZE: int = 8192
"""Number of distinct collation keys retained by the :func:`urduSpellCollationKey`
memoizer. The suggest tie-break only ever collates dictionary words, so this is
sized to keep the bundled ~5,000-word vocabulary's distinct arabic-script words
resident; raise it if a larger dictionary is attached."""

# ******************************************************************************
# URDU COLLATION ORDER START
URDU_COLLATION_ORDER: tuple[str, ...] = (
    # --- ALEF family -------------------------------------------------------
    "\u0627",  # ARABIC LETTER ALEF
    "\u0623",  # ARABIC LETTER ALEF WITH HAMZA ABOVE
    "\u0622",  # ARABIC LETTER ALEF WITH MADDA ABOVE
    # --- BE family ---------------------------------------------------------
    "\u0628",  # ARABIC LETTER BEH
    "\u067e",  # ARABIC LETTER PEH
    "\u062a",  # ARABIC LETTER TEH
    # TA MARBUTA GOAL (ۃ) — relocated into the ta/teh family (CLDR places it
    # in the heh cluster); an orthographic judgement call for this table.
    "\u06c3",  # ARABIC LETTER TEH MARBUTA GOAL
    "\u0679",  # ARABIC LETTER TTEH
    "\u062b",  # ARABIC LETTER THEH
    # --- JEEM family -------------------------------------------------------
    "\u062c",  # ARABIC LETTER JEEM
    "\u0686",  # ARABIC LETTER TCHEH
    "\u062d",  # ARABIC LETTER HAH
    "\u062e",  # ARABIC LETTER KHAH
    # --- DAL family --------------------------------------------------------
    "\u062f",  # ARABIC LETTER DAL
    "\u0688",  # ARABIC LETTER DDAL
    "\u0630",  # ARABIC LETTER THAL
    # --- RE family ---------------------------------------------------------
    "\u0631",  # ARABIC LETTER REH
    "\u0691",  # ARABIC LETTER RREH
    "\u0632",  # ARABIC LETTER ZAIN
    "\u0698",  # ARABIC LETTER JEH
    # --- SEEN / SHEEN ------------------------------------------------------
    "\u0633",  # ARABIC LETTER SEEN
    "\u0634",  # ARABIC LETTER SHEEN
    # --- SAD / DAD ---------------------------------------------------------
    "\u0635",  # ARABIC LETTER SAD
    "\u0636",  # ARABIC LETTER DAD
    # --- TAH / ZAH ---------------------------------------------------------
    "\u0637",  # ARABIC LETTER TAH
    "\u0638",  # ARABIC LETTER ZAH
    # --- AIN / GHAIN -------------------------------------------------------
    "\u0639",  # ARABIC LETTER AIN
    "\u063a",  # ARABIC LETTER GHAIN
    # --- FE / KAF /GHAF ----------------------------------------------------
    "\u0641",  # ARABIC LETTER FEH
    "\u0642",  # ARABIC LETTER QAF
    "\u06a9",  # ARABIC LETTER KEHEH
    "\u06af",  # ARABIC LETTER GAF
    # --- LAM / MEEM / NOON -------------------------------------------------
    "\u0644",  # ARABIC LETTER LAM
    "\u0645",  # ARABIC LETTER MEEM
    "\u0646",  # ARABIC LETTER NOON
    # NOON GHUNNA (ں) — nasalized noon, a child of NOON placed after it
    "\u06ba",  # ARABIC LETTER NOON GHUNNA
    # --- WAO / HEH / HAMZA -------------------------------------------------
    "\u0648",  # ARABIC LETTER WAW
    "\u0624",  # ARABIC LETTER WAW WITH HAMZA ABOVE
    "\u06c1",  # ARABIC LETTER HEH GOAL
    "\u06c2",  # ARABIC LETTER HEH GOAL WITH HAMZA ABOVE
    "\u06be",  # ARABIC LETTER HEH DOACHASHMEE
    # HAMZA (ء) — Standalone
    "\u0621",  # ARABIC LETTER HAMZA
    # --- YE family --------------------------------------------------------
    "\u06cc",  # ARABIC LETTER FARSI YEH
    "\u0626",  # ARABIC LETTER YEH WITH HAMZA ABOVE
    "\u06d2",  # ARABIC LETTER YEH BARREE
    "\u06d3",  # ARABIC LETTER YEH BARREE WITH HAMZA ABOVE
)
# URDU COLLATION ORDER END

"""
The canonical Urdu alphabetical sequence: the 46 single-character CLDR ``ur``
core letters, with TEH MARBUTA GOAL (ۃ) relocated into the ta/teh family. A
character's 1-based position in this tuple is its collation rank.

Aspirated compounds (a base letter + HE DO CHASHMI, ھ U+06BE) are deliberately
not entries; they sequence through their base letter's rank. Keeping the table
to single characters keeps the rank map one-to-one with characters.
"""


# ******************************************************************************
# Weight added to the code point of a character outside the collation table, so
# every unranked character sorts after every ranked one (ranks are 1..46).
_UNRANKED_BASE: int = 1 << 16

# Character -> rank, derived from URDU_COLLATION_ORDER. Every entry is a single
# character (the tuple holds no compounds), so the map is one-to-one with the
# order; aspirated compounds sequence through their base letter's rank.
_COLLATION_RANK: dict[str, int] = {
    entry: rank for rank, entry in enumerate(URDU_COLLATION_ORDER, start=1)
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
@lru_cache(maxsize=_COLLATION_CACHE_SIZE)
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
