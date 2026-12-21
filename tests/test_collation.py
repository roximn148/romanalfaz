# ******************************************************************************
# Copyright (c) 2026 RoXimn <roximn148@gmail.com>
# This source code is licensed under the MIT license found in the
# LICENSE.txt file in the root directory of this source tree.
# ******************************************************************************

from romanalfaz.collation import URDU_COLLATION_ORDER, collationKey


# ******************************************************************************
class TestCollation:
    """Behaviour of the Urdu alphabetical collation key.

    The rank order is anchored to the CLDR ``ur`` tailoring with one deliberate
    relocation: TEH MARBUTA GOAL (ۃ, U+06C3) sits in the ta/teh family right
    after TEH + HEH DOACHASHMEE (تھ), not in CLDR's heh-cluster slot.
    """

    def testOrderHas64Entries(self):
        """The collation order covers the CLDR ``ur`` core letter set."""
        assert len(URDU_COLLATION_ORDER) == 64

    def testTehMarbutaGoalRelocatedAfterTehHeh(self):
        """ۃ (U+06C3) is placed at position 10, immediately after تھ."""
        idx = URDU_COLLATION_ORDER.index("\u06c3")  # ۃ TEH MARBUTA GOAL
        assert idx == 9  # 0-based index -> position 10
        assert URDU_COLLATION_ORDER[idx - 1] == "\u062a\u06be"  # تھ TEH + DOACHASHMEE
        assert URDU_COLLATION_ORDER[idx + 1] == "\u0679"  # ٹ TTEH

    def testPehPrecedesThehContraryToCodePoint(self):
        """پ (U+067E) ranks before ث (U+062B) in Urdu order; code point reverses."""
        assert collationKey("\u067e") < collationKey("\u062b")
        # The raw code-point order is the opposite, which is the misordering
        # this collation exists to fix.
        assert "\u062b" < "\u067e"

    def testTchehPrecedesHahContraryToCodePoint(self):
        """چ (U+0686) ranks before ح (U+062D) in Urdu order; code point reverses."""
        assert collationKey("\u0686") < collationKey("\u062d")
        assert "\u062d" < "\u0686"

    def testNormalizationFoldsBeforeRanking(self):
        """A presentation form folds to its base letter before ranking."""
        # PEH ISOLATED FORM (U+FB56) normalizes to PEH (U+067E): same rank.
        assert collationKey("\ufb56")[0] == collationKey("\u067e")[0]

    def testCollationKeyUsesSuppliedNormalize(self):
        """The normalize argument replaces the urduspell default when ranking."""

        def foldToPeh(text):
            return "\u067e"  # PEH, rank 6

        bariYe = "\u06d2"  # BARI YE: rank 63 under the default normalize
        # The supplied normalize maps the input to PEH, so it is ranked as PEH ...
        assert collationKey(bariYe, normalize=foldToPeh)[0] == (6,)
        # ... unlike the default normalize, which keeps BARI YE's own rank.
        assert collationKey(bariYe)[0] == (63,)

    def testKeyEndsInRawStringForTotalOrder(self):
        """The key is a 2-tuple whose last element is the raw input string."""
        key = collationKey("\u06a9")  # KEHEH ک
        assert isinstance(key, tuple)
        assert len(key) == 2
        assert key[1] == "\u06a9"

    def testEqualRankTiesBreakByRawString(self):
        """Two inputs that normalize alike stay totally ordered by raw string."""
        isolated = collationKey("\ufb56")  # PEH ISOLATED FORM
        base = collationKey("\u067e")  # PEH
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
        assert collationKey("\u06d2") < collationKey("z")

    def testUnrankedCharactersKeepCodePointOrderAmongThemselves(self):
        """Unranked characters fall back to code-point order between themselves."""
        assert collationKey("a") < collationKey("z")

    def testEmptyStringSortsFirst(self):
        """The empty string normalizes to no ranks and sorts before any letter."""
        assert collationKey("") == ((), "")
        assert collationKey("") < collationKey("\u0627")  # empty < ALIF
