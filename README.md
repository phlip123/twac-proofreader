# TWAC Proofreader

Automated pipeline to compare the preprint PDF of *The World After Capital* (2nd edition, Piper Verlag) against the canonical Markdown source on GitBook/GitHub, and to flag formatting, construction, and proofreading issues in both variants.

## Project Structure

```
twac-proofreader/
├── README.md              ← This file
├── config.json            ← Chapter-to-page mapping (37 chapters)
├── pipeline.py            ← Main pipeline script
├── fetch_sources.py       ← Utility to check/fetch GitBook source text
├── pdf_text/              ← Extracted text from each PDF page (130 files)
│   ├── page_001.txt
│   └── ...
├── source_text/           ← GitBook/GitHub source text per chapter
│   ├── preface-2nd.txt
│   ├── preface-original.txt
│   ├── introduction.txt
│   └── ... (populate by fetching remaining chapters)
└── output/
    └── proofreading_report.md  ← Generated report
```

## Usage

### Run the full pipeline
```bash
python3 pipeline.py
```

### Run proofreading only (skip source comparison)
```bash
python3 pipeline.py --proofread-only
```

### Run a single chapter
```bash
python3 pipeline.py --chapter=introduction
```

### Check source coverage
```bash
python3 fetch_sources.py
```

## How It Works

The pipeline executes three passes for each chapter:

1. **PDF proofreading** — Rule-based checks on extracted PDF text:
   - Repeated words (e.g., "Data Data")
   - Doubled/missing punctuation
   - Missing spaces after periods
   - Space before punctuation
   - Unclosed parentheticals and quotations
   - Tense shifts within passages
   - Unexpected capitalisation

2. **Source proofreading** — Same rules applied to the GitBook source text.

3. **Diff comparison** — Sentence-level alignment between PDF and source,
   flagging insertions, deletions, and modifications with severity ratings
   based on the degree of change.

Findings are categorised by severity (ERROR, WARNING, QUERY, INFO) and
type (TYPO, FORMAT, TEXT_CHANGE, ADDITION, DELETION, TENSE, STYLE, LAYOUT).

## Populating Source Text

The pipeline needs GitBook source text for comparison. Currently 3 of 35
chapters with GitBook slugs have been fetched. To populate the rest:

1. Run `python3 fetch_sources.py` to see which are missing.
2. Fetch each URL listed and save the body text to `source_text/<id>.txt`.
3. Re-run the pipeline.

If you have access to the GitHub repo locally, you can copy the `.md` files
directly (strip GitBook-specific YAML front matter if present):

```bash
# Example: from a local clone of WorldAfterCapital/WorldAfterCapital
cp Preface.md       source_text/preface-2nd.txt
cp README.md        source_text/introduction.txt
cp Digital.md       source_text/digital.txt
cp part-one/knowledge.md  source_text/knowledge.txt
# etc.
```

## Extending Rules

Add new proofreading rules to the `PROOFREADING_RULES` list in `pipeline.py`.
Each rule needs:
- `id`: unique identifier
- `pattern`: Python regex
- `description`: human-readable (use `{match}` for the matched text)
- `severity`: ERROR, WARNING, or INFO
- `category`: TYPO, FORMAT, TENSE, STYLE, etc.
- `exceptions` (optional): list of strings; if any appears in the match
  or its narrow context (±10 chars), the finding is suppressed.

## Known Limitations

- PDF text extraction via `pypdf` doesn't preserve page layout perfectly;
  running headers are stripped heuristically and may occasionally leak.
- Hyphenated line breaks are rejoined, but compound hyphenated terms
  (e.g., "well-known") may occasionally be incorrectly merged.
- Source comparison quality depends on the completeness of fetched source.
- The diff engine operates at sentence level; sub-sentence changes may
  be grouped together.
