# TWAC Proofreader

Automated pipeline to compare the preprint PDF of *The World After Capital* (2nd edition, Piper Verlag) against the canonical Markdown source files, and to flag formatting, construction, and proofreading issues in both variants.

## Project Structure

```
twac-proofreader/
├── README.md
├── pyproject.toml        ← Project metadata and dependencies
├── config.json           ← Chapter-to-page mapping (37 chapters)
├── pipeline.py           ← Main pipeline script (packaged as a module)
├── input/                ← Optional: local PDF input directory
├── output/               ← Generated reports and cached artifacts
└── source_text/          ← Extracted or reference text sources
```


The Markdown source files are read from the directory configured in
`config.json` (`source_dir`). Chapter-to-filename mapping is driven by
`00-SUMMARY.md`.

## Installation

This project uses a modern Python packaging layout via `pyproject.toml`.

### 1. Create and activate a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install the project in editable mode

```bash
pip install -e .
```

This installs all required dependencies (e.g., pdfplumber, PyPDF2,
rich, tqdm) and exposes the CLI entry point:
```bash
twac-proofreader
```

If you prefer running the script directly:
```bash
python pipeline.py
```

### Troubleshooting Dependency Installation

If installing dependencies fails with an error such as:
```
Tunnel connection failed: 403 Forbidden
```
your environment may be blocking direct access to PyPI.

Try one of the following:
```bash
# 1) Use your approved internal Python package mirror
pip install --index-url <YOUR_INTERNAL_PYPI_SIMPLE_URL> pdfplumber

# 2) Use a local wheelhouse provided by your environment/admin
pip install --no-index --find-links /path/to/wheels pdfplumber
```

If neither is available, keep using the cached `output/*-sanitized.json` artifact
so the pipeline can run without fresh PDF extraction.

## Usage

### Run the full pipeline
```bash
twac-proofreader
```
or
```bash
python pipeline.py
```

### Run proofreading only (skip source comparison)
```bash
twac-proofreader --proofread-only
```

### Run a single chapter
```bash
twac-proofreader --chapter=introduction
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
