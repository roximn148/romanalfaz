# RomanAlfaz (رومن الفاظ)

`RomanAlfaz` is a dictionary-based, predictive transliterator that
converts roman-script Urdu words into their arabic-script equivalents.
It automatically ranks and prioritizes matching suggestions
based on their real-world usage frequency.

### How it Works

The tool processes text using a specialized two-layer transformation workflow:

1. **Intermediate Representation**: It leverages the rule-based transliteration algorithm
proposed by [Tafseer Ahmed](https://www.cle.org.pk/clt09/download/ahmed_translit.pdf "Roman to Urdu Transliteration using word list. (2009)").
This converts the user's Roman Urdu input into an intermediate format
designed to bridge the phonetic and structural spelling gaps between the two scripts.
2. **Dictionary Lookup**: The engine passes this intermediate form to
[SymSpellPy](https://github.com/mammothb/symspellpy) to execute
an optimized dictionary search against a precompiled vocabulary list.

### Baseline Vocabulary

The baseline included dictionary is built upon the [CLE Urdu 5000 words](https://www.cle.org.pk/software/ling_resources/UrduHighFreqWords.htm) dataset,
which captures the most frequently used words in the Urdu language.

### Core Workflow

Using `RomanAlfaz` follows a simple three-step process:

1. **Load**: Load a preconfigured arabic-script Urdu vocabulary and corresponding usage frequency.
2. **Input**: Provide a roman-script Urdu word.
3. **Output**: Receive a ranked list of predicted arabic-script suggestions.

<img src="docs/romanalfaz.png" width="70%" alt="RomanAlfaz Core Workflow">

## Optimizations

The engine is tuned so the everyday paths stay fast:

* **Fast startup**: the built-in vocabulary ships with a precompiled
  search index. Creating a `RomanAlfaz` loads that index instead of
  rebuilding it from the word list — about twice as fast, and the
  saving grows with the dictionary size. If the precompiled index is
  missing or damaged, the engine silently rebuilds it, so behavior
  never changes.
* **Cheap vocabulary updates**: adding or removing a word in your own
  vocabulary updates only that vocabulary's share of the search
  index, never the whole dictionary. The cost grows with your
  vocabulary, not with the built-in baseline, so loops of
  single-word additions stay fast against large dictionaries.
* **Fast repeated lookups**: spelling normalization and Urdu
  alphabetical ordering are cached after first use, and the fast
  edit-distance library loads once at startup, so repeated
  `suggest()` calls stay cheap.

## Documentation

The latest full documentation, installation guide, and API reference is available [**online**](https://romanalfaz.readthedocs.io/en/latest/).

## Installation

You can install `romanalfaz` directly from PyPI using `pip`.

### Standard Installation

Run the following command in your terminal:

```bash
pip install romanalfaz
```

### Recommended: Using a Virtual Environment

It is highly recommended to install Python packages inside a virtual environment to prevent dependency conflicts with your global system packages.

#### On macOS/Linux:
```bash
# Create a virtual environment
python3 -m venv venv

# Activate the virtual environment
source venv/bin/activate

# Install the package
pip install romanalfaz
```

#### On Windows:
```bash
# Create a virtual environment
python -m venv venv

# Activate the virtual environment
venv\Scripts\activate

# Install the package
pip install romanalfaz
```

### Adding to Project Dependencies

If you are using `romanalfaz` as part of a larger project, you can add it to your dependency tracking files:

* **requirements.txt**: Add `romanalfaz` to your file, then install using:
  ```bash
  pip install -r requirements.txt
  ```
* **Poetry**:
  ```bash
  poetry add romanalfaz
  ```
* **uv**:
  ```bash
  uv add romanalfaz
  ```
## Usage

The `romanalfaz` package provides the `RomanAlfaz` class as a centralized,
easy-to-use interface for text transliterations.

### Initialization and Input
* **Built-in Vocabulary**: Instantiating the class seeds the built-in baseline — the 5000-word vocabulary — as engine-private frozen state: it is never exposed through `vocabularies` (which lists custom vocabularies only), never mutated, and paid once at init. Pass `includeBuiltIn=False` to make the given list the engine's only source. The docs' Usage page carries the migration notes (*Migrating to built-in seeding*).
* **Word-Level Inputs**: The `RomanAlfaz.suggest()` function processes _single words only_. It is
your responsibility to tokenize sentences or larger paragraphs into individual words
before passing them to the function.

### Outputs and Edit Distance
The RomanAlfaz.suggest() function always returns a **3-tuple** representing three matching tiers:
1. Exact Matches,
2. One-Edit Distance Matches, and
3. Two-Edit Distance Matches

The `distance` parameter determines the maximum search depth. The function
will always include the lowest tiers as well and return results across
all matching levels up to your configured limit.

### Arabic-Script Suggestions

Suggestions default to roman-script input. The `script` argument routes the
lookup to the arabic-script dictionary instead:

```python
>>> from romanalfaz import RomanAlfaz, Script

>>> ra = RomanAlfaz()
>>> ra.suggest('کتاب', script=Script.ARABIC)[0]
[Suggestion(arabic='کتاب', encodedRoman='KTAB', frequency=4643)]
```

The arabic dictionary is keyed on normalized words, so positional variants,
tatweel, and diacritics still match, and each result carries the frequency
summed across the spellings that normalize alike. The `arabic` field is the
dictionary key itself rather than a stored spelling. `getExactMatches()` and
`getBestMatch()` take the same argument. Input in the other script matches
nothing and returns empty tiers.

### Word Segmentation (Arabic Script)

`RomanAlfaz.wordSegmentation()` inserts the missing spaces in run-together
arabic-script Urdu text, splitting it into the words the dictionary knows:

```python
>>> ra = RomanAlfaz()

>>> ra.wordSegmentation('میںنےکھایا')
'میں نے کھایا'
```

The result is your text with a space at every word boundary and nothing else
changed: positional variants, tatweel, diacritics, punctuation, digits, and
existing spacing are all preserved, because the phrase is normalized only to
locate the boundaries. It returns `None` when there is nothing to insert, so a
caller never has to compare the result against the input:

```python
>>> ra.wordSegmentation('میں نے') is None
True
```

The segmentation window defaults to the longest word in the dictionary, so a
long run with no dictionary coverage can stand unsplit. `maxSegmentLength`
overrides that bound:

```python
>>> from romanalfaz.engine import Vocabulary
>>> sparse = RomanAlfaz(vocabularies=[Vocabulary({'کتاب': 10})], includeBuiltIn=False)

# the window is 4, so the 7-character run is chopped
>>> sparse.wordSegmentation('اٹکجھڑپ')
'اٹک جھڑپ'

# raising the ceiling lets the run stand whole
>>> sparse.wordSegmentation('اٹکجھڑپ', maxSegmentLength=12) is None
True
```

### Interactive Examples

You can test the core functions interactively inside a Python shell. Open your terminal, run `python`, and follow the examples below:

```python
>>> from romanalfaz import RomanAlfaz

>>> ra = RomanAlfaz()

>>> ra.getBestMatch('kitab')
Suggestion(arabic='کتاب', encodedRoman='KTAB', frequency=4643)

>>> ra.getExactMatches('kitab')
[Suggestion(arabic='کتاب', encodedRoman='KTAB', frequency=4643),
 Suggestion(arabic='کتب', encodedRoman='KTB', frequency=666)]

>>> for w in 'kya haal he'.split():
...    d0, d1, d2 = ra.suggest(w, distance=2)
...    # Formated dump of the suggestions 
...    print(f"'{w}' ->")
...    print('  Exact matches:')
...    for item in d0:
...        print(f"    {item!r}")
...    print('  One-Edit matches:')
...    for item in d1:
...        print(f"    {item!r}")
...    print('  Two-Edit matches:')
...    for item in d2:
...        print(f"    {item!r}")
...
'kya' ->
  Exact matches:
    Suggestion(arabic='کیا', encodedRoman='KYA', frequency=108414)
  One-Edit matches:
    Suggestion(arabic='کی', encodedRoman='KY', frequency=575545)
    Suggestion(arabic='کہ', encodedRoman='KH', frequency=237419)
    Suggestion(arabic='یہ', encodedRoman='YH', frequency=128103)
    Suggestion(arabic='کیا', encodedRoman='KYA', frequency=108414)
    Suggestion(arabic='کئے', encodedRoman='KYE', frequency=14970)
    Suggestion(arabic='کیے', encodedRoman='KYE', frequency=4976)
  Two-Edit matches:
'haal' ->
  Exact matches:
    Suggestion(arabic='حال', encodedRoman='HAL', frequency=4893)
    Suggestion(arabic='ہال', encodedRoman='HAL', frequency=936)
    Suggestion(arabic='حائل', encodedRoman='HAYL', frequency=316)
  One-Edit matches:
    Suggestion(arabic='ہیں', encodedRoman='HYN', frequency=217948)
    Suggestion(arabic='ہی', encodedRoman='HY', frequency=48594)
    Suggestion(arabic='حاصل', encodedRoman='HASL', frequency=25881)
    Suggestion(arabic='میل', encodedRoman='MYL', frequency=14694)
    Suggestion(arabic='کھیل', encodedRoman='KHYL', frequency=12213)
  Two-Edit matches:
    Suggestion(arabic='حاصل', encodedRoman='HASL', frequency=25881)
    Suggestion(arabic='حالات', encodedRoman='HALAT', frequency=6537)
    Suggestion(arabic='حال', encodedRoman='HAL', frequency=4893)
    Suggestion(arabic='حامل', encodedRoman='HAML', frequency=2227)
    Suggestion(arabic='آل', encodedRoman='AAL', frequency=1014)
    Suggestion(arabic='ہال', encodedRoman='HAL', frequency=936)
'he' ->
  Exact matches:
    Suggestion(arabic='ہے', encodedRoman='HE', frequency=466908)
  One-Edit matches:
  Two-Edit matches:
```

## Vocabulary CLI

The `romanalfaz` command inspects and rewrites SymSpell vocabulary files
(`word$frequency` per line). Blank lines are reported as issues rather than
silently skipped. Every file command applies a normalization
method — `urdu-spell` by default — so words are compared and rewritten in
canonical form. The input file is never modified unless `--in-place` is passed
explicitly.

| Command | Purpose |
| --- | --- |
| `validate FILE` | Report blank and malformed lines, non-canonical spellings, words that normalize to empty or cannot be romanized, and duplicate canonical forms |
| `normalize FILE` | Rewrite in canonical form, summing the frequencies of entries that normalize to the same word; requires `-o`, `--in-place`, or `--preview` |
| `words FILE` | Print the canonical words in Urdu alphabetical order, without frequencies (`-o` writes them to a file) |
| `merge FIRST SECOND` | Union two files, summing the frequencies of shared words; requires `-o` |
| `subtract FIRST SECOND` | Remove the words of `SECOND` from `FIRST`; requires `-o` |
| `list` | Describe the available normalization methods, their scope, and their pipeline stages |

```bash
# Check the bundled vocabulary
romanalfaz validate src/romanalfaz/UrduWords5k.sym

# See what a rewrite would change, without writing anything
romanalfaz normalize words.sym --preview

# Write the canonical form to a new file
romanalfaz normalize words.sym -o words.canonical.sym

# Export the word list in Urdu alphabetical order
romanalfaz words words.sym -o words.txt

# Union two lists, then remove a blacklist
romanalfaz merge words.sym extra.sym -o merged.sym
romanalfaz subtract merged.sym blacklist.sym -o final.sym

# Show the registered normalization methods
romanalfaz list
```

The same interface is available as `python -m romanalfaz`. Select a method
with `--normalize METHOD`; `urdu-spell` is the only method registered for now.
Reports and exported data go to standard output, while status messages and
warnings go to standard error. Exit codes are `0` for success, `1` when
`validate` finds issues or an I/O error occurs, and `2` for a usage error.

