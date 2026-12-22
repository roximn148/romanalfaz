# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************

from romanalfaz.collation import URDU_COLLATION_ORDER, urduSpellCollationKey


# ******************************************************************************
class TestCollation:
    """Behaviour of the Urdu alphabetical collation key.

    The rank order is anchored to the CLDR ``ur`` tailoring with one deliberate
    relocation: TEH MARBUTA GOAL (ۃ, U+06C3) sits in the ta/teh family right
    after TEH (ت), not in CLDR's heh-cluster slot.
    """

    def testOrderIsSingleCharactersOnly(self):
        """The order holds only single characters; aspirated compounds are not entries."""
        assert len(URDU_COLLATION_ORDER) == 46
        assert all(len(entry) == 1 for entry in URDU_COLLATION_ORDER)

    def testTehMarbutaGoalRelocatedIntoTaTehFamily(self):
        """ۃ (U+06C3) sits in the ta/teh family, between ت (TEH) and ٹ (TTEH)."""
        idx = URDU_COLLATION_ORDER.index("\u06c3")  # ۃ TEH MARBUTA GOAL
        assert URDU_COLLATION_ORDER[idx - 1] == "\u062a"  # ت TEH
        assert URDU_COLLATION_ORDER[idx + 1] == "\u0679"  # ٹ TTEH

    def testPehPrecedesThehContraryToCodePoint(self):
        """پ (U+067E) ranks before ث (U+062B) in Urdu order; code point reverses."""
        assert urduSpellCollationKey("\u067e") < urduSpellCollationKey("\u062b")
        # The raw code-point order is the opposite, which is the misordering
        # this collation exists to fix.
        assert "\u062b" < "\u067e"

    def testTchehPrecedesHahContraryToCodePoint(self):
        """چ (U+0686) ranks before ح (U+062D) in Urdu order; code point reverses."""
        assert urduSpellCollationKey("\u0686") < urduSpellCollationKey("\u062d")
        assert "\u062d" < "\u0686"

    def testNormalizationFoldsBeforeRanking(self):
        """A presentation form folds to its base letter before ranking."""
        # PEH ISOLATED FORM (U+FB56) normalizes to PEH (U+067E): same rank.
        assert urduSpellCollationKey("\ufb56")[0] == urduSpellCollationKey("\u067e")[0]

    def testKeyEndsInRawStringForTotalOrder(self):
        """The key is a 2-tuple whose last element is the raw input string."""
        key = urduSpellCollationKey("\u06a9")  # KEHEH ک
        assert isinstance(key, tuple)
        assert len(key) == 2
        assert key[1] == "\u06a9"

    def testEqualRankTiesBreakByRawString(self):
        """Two inputs that normalize alike stay totally ordered by raw string."""
        isolated = urduSpellCollationKey("\ufb56")  # PEH ISOLATED FORM
        base = urduSpellCollationKey("\u067e")  # PEH
        assert isolated[0] == base[0]  # equal rank tuples after normalization
        assert isolated != base  # distinct keys: raw strings differ
        assert base < isolated  # U+067E < U+FB56 decides the tie

    def testUnrankedCharactersSortAfterAllRanked(self):
        """A character outside the table weighs after every ranked letter.

        ے (U+06D2, BARI YE) is the last letter that does not fold (ۓ, U+06D3,
        folds into it); latin 'z' survives normalization but is unranked, so it
        must sort after. Digits and punctuation would not work here: normalize
        strips them.
        """
        assert urduSpellCollationKey("\u06d2") < urduSpellCollationKey("z")

    def testUnrankedCharactersKeepCodePointOrderAmongThemselves(self):
        """Unranked characters fall back to code-point order between themselves."""
        assert urduSpellCollationKey("a") < urduSpellCollationKey("z")

    def testEmptyStringSortsFirst(self):
        """The empty string normalizes to no ranks and sorts before any letter."""
        assert urduSpellCollationKey("") == ((), "")
        assert urduSpellCollationKey("") < urduSpellCollationKey("\u0627")  # empty < ALIF

    def testRepeatedCallsAreMemoized(self):
        """urduSpellCollationKey is memoized: repeated calls hit the cache.

        The suggest tie-break collates the same dictionary words on every
        comparison, so the :func:`functools.lru_cache` wrapper is a deliberate
        performance decision. This guard fails if the decorator is removed.
        """
        assert hasattr(urduSpellCollationKey, "cache_info"), "must be memoized"
        urduSpellCollationKey.cache_clear()
        urduSpellCollationKey("\u067e")
        urduSpellCollationKey("\u067e")
        assert urduSpellCollationKey.cache_info().hits == 1
