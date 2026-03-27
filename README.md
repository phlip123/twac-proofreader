# TWAC Proofreader

Automated pipeline to compare the preprint PDF of *The World After Capital* (2nd edition, Piper Verlag) against the canonical Markdown source files, and to flag formatting, construction, and proofreading issues in both variants.

## Project Structure

```
twac-proofreader/
├── README.md           ← This file
├── config.json         ← Chapter-to-page mapping (37 chapters)
├── pipeline.py         ← Main pipeline script
├── pdf_text/           ← Extracted text from each PDF page (130 files)
│   ├── page_001.txt
│   └── ...
└── output/
    └── proofreading_report.md  ← Generated report
```

Source Markdown files are read directly from `/mnt/project` (the Claude
project files directory), configured via `source_dir` in `config.json`.
The mapping from chapter IDs to filenames is driven by `00-SUMMARY.md`.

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

## How It Works

The pipeline executes three passes for each of 37 chapters:

1. **PDF proofreading** — Rule-based checks on extracted PDF text:
   repeated words, doubled/missing punctuation, missing spaces,
   unclosed parentheticals and quotations, tense shifts, unexpected
   capitalisation.

2. **Source proofreading** — Same rules applied to the Markdown source.

3. **Diff comparison** — Sentence-level alignment between PDF and source,
   flagging insertions, deletions, and modifications with severity ratings
   based on the degree of change.

Findings are categorised by severity (ERROR, WARNING, QUERY, INFO) and
type (TYPO, FORMAT, TEXT_CHANGE, ADDITION, DELETION, TENSE, STYLE, LAYOUT).

The report also includes a "Previously Identified Issues" section
preserving findings from earlier manual proofreading sessions.

## Interpreting Results

- **ERROR** — Likely genuine typo or defect (e.g., "Data Data").
- **WARNING** — Probable issue worth checking (text differences, format).
- **QUERY** — Significant divergence between PDF and source; may be
  intentional revision or a boundary artefact from overlapping page ranges.
- **INFO** — Minor or stylistic; review at your discretion.

Note: chapters sharing a PDF page (e.g., the end of one chapter and start
of the next on the same spread) will produce some false-positive QUERY
findings where the diff engine picks up neighbouring chapter content.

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
