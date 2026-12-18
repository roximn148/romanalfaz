.. *****************************************************************************
   Copyright (c) 2026 RoXimn <roximn148@gmail.com>
   This source code is licensed under the MIT license found in the
   LICENSE.txt file in the root directory of this source tree.
   *****************************************************************************

********************************************************************************
Usage
********************************************************************************

Core Concepts
================================================================================

Tafseer Encoding
----------------
Romanized Urdu features massive phonetic variation (e.g., "khair", "kher", "khayr").
The engine normalizes these spelling gaps into a strict structural intermediate
format before querying the dictionary. This drastically improves match accuracy.
The details of the :ref:`algorithm<TafseerAlgorithm>` and its
:ref:`implementation<TafseerImplementation>` can be seen in the relevant
sections.

Normalization
-------------
Normalization standardizes input text into one canonical form. Language text 
across different sources can use different Unicode variants for the same word; different character
sequences but representing a single word. For `romanalfaz`, Normalization strips
these surface differences (markers, positional shapes, etc) leaving only
the core linguistic sequence that conveys meaning, which is used for comparing
input against the dictionary.

.. list-table:: Example: "Canonical" form after removing marks.
   :header-rows: 1
   :widths: 70 30

   * - Input
     - Normalized

   * - * ``کتابْ``
       * ``کِتاب``
       * ``کتَاب``
       * ``کتَابْ``
       * ``کِتابْ``
       * ``کِتَاب``
       * ``کِتَابْ``
     - ``کتاب``

SymSpellPy Backend
------------------
Instead of relying purely on complex linguistic rules, `romanalfaz` processes
the intermediate string through a symmetric delete spelling correction algorithm.
This enables ultra-fast predictive matching, even if the user introduces typos
or non-standard phonetic spellings.

Built-in Vocabulary
-------------------
Instantiating the class automatically loads the include baseline, 5000-word
vocabulary. You can also provide a bigger and more comprehensive or domain-
specific vocabulary to use.

Word-Level Inputs
-----------------
:py:meth:`~romanalfaz.engine.RomanAlfaz.suggest` function processes
*single words only*. It is your responsibility to tokenize sentences or
larger paragraphs into individual words before passing them to the function.

Word Segmentation
-----------------
:py:meth:`~romanalfaz.engine.RomanAlfaz.wordSegmentation` inserts the missing
spaces in run-together arabic-script Urdu text, splitting it into the words
the dictionary knows. The result is the input text with a space at every word
boundary and nothing else changed: positional variants, tatweel, diacritics,
punctuation, digits, and existing spacing are all preserved, because the
phrase is normalized only to locate the boundaries. It returns ``None`` when
there is nothing to insert, so a caller never has to compare the result
against the input.

The segmentation window defaults to the longest word in the dictionary, which
is also why a long run with no dictionary coverage can stand unsplit.
``maxSegmentLength`` overrides that bound: a smaller value splits run-together
text more finely, a larger one lets long unknown runs stay whole. It must be
positive when given.

Outputs and Edit Distance
-------------------------
The :py:meth:`~romanalfaz.engine.RomanAlfaz.suggest` function always returns
a **3-tuple** representing three lists of :py:class:`~romanalfaz.engine.Suggestion`
in each of the following matching tiers:

1. Exact Matches,
2. One-Edit Distance Matches, and
3. Two-Edit Distance Matches

The ``distance`` parameter determines the maximum search depth. The function
will always include the lowest tiers as well and return results across
all matching levels up to your configured limit.


Detailed Usage Scenarios
================================================================================
Handling Predictive Suggestions
-------------------------------
When converting a word, you can request the top `N` closest vocabulary matches
instead of just a single result or a large number of results.

..  code-block:: python

    import romanalfaz

    ra = romanalfaz.RomanAlfaz()

    # Retrieve the top 3 best matching Arabic-script predictions
    suggestions, _, _ = ra.suggest("kam", maxPredictions=3)

    for item in suggestions:
        print(f"Word: {item.arabic} | Frequency: {item.frequency}")


Batch Transliteration
---------------------
.. todo:: Add batch processing instructions


Configuration and Customization
================================================================================
You can override or supplement the default dictionary with your own specialized
precompiled vocabulary list or frequency dictionary.

.. todo:: Add instructions on how manage multiple vocabularies.

Common Errors & Troubleshooting
================================================================================

* **DictionaryNotFoundError**: The precompiled vocabulary asset failed to load.

  Reinstall the package or explicitly pass a valid path

* **Word lookup fails**: The word does not exist in the SymSpell vocabulary list.

  Add the target word and its relative frequency to your dictionary file.
