# TWAC Proofreader

Automated pipeline to compare a preprint PDF against Markdown source
files and flag differences. Optionally runs rule-based proofreading
checks on both variants.

## Quick Start

```bash
python3 pipeline.py --pdf /path/to/TWAC-2025_Auflage-2_110326.pdf
```

This runs sentence-level comparison between the PDF and source for
all 37 chapters and writes a report. Add `--proofread` to also run
spelling, punctuation, and formatting checks.

## File Naming Convention

All files are keyed off the PDF filename stem:

```
TWAC-2025_Auflage-2_110326.pdf              ← input PDF
TWAC-2025_Auflage-2_110326.config.json      ← layout + chapter map
TWAC-2025_Auflage-2_110326.sanitized.json   ← cleaned text cache
TWAC-2025_Auflage-2_110326.report.md        ← output report
```

A new proof revision (e.g., `TWAC-2025_Auflage-3_250601.pdf`) gets its
own config and produces its own non-colliding outputs.

## Usage

```bash
# Comparison only (default)
python3 pipeline.py --pdf=PATH

# Comparison + proofreading
python3 pipeline.py --pdf=PATH --proofread

# Single chapter
python3 pipeline.py --pdf=PATH --chapter=introduction

# Combined
python3 pipeline.py --pdf=PATH --chapter=digital --proofread
```

## Setting Up a Config File

Each PDF needs a corresponding `.config.json` file. The pipeline
searches for it in: the project directory (`/mnt/project`), then the
output directory, then the script's own directory. Here's how to
create one.

### 1. Start from the template

Copy an existing config and rename it to match your PDF:

```bash
cp TWAC-2025_Auflage-2_110326.config.json  TWAC-2025_Auflage-3_250601.config.json
```

### 2. Set the source directory

The `source_dir` field tells the pipeline where to find the Markdown
source files:

```json
"source_dir": "/mnt/project"
```

### 3. Configure the page layout

The `layout` section describes the PDF's physical geometry. Measure
these values once (using pdfplumber or a PDF inspector) and they
remain constant for all proofs from the same InDesign template.

```json
"layout": {
  "spread_width": 765.354,
  "single_width": 382.677,
  "gutter_x": 382.677,
  "header": { "top_y_max": 48 },
  "verso":  { "body_x0": 59.5, "paragraph_indent": 14.2, "heading_indent": 8.5 },
  "recto":  { "body_x0": 425.2, "paragraph_indent": 14.2, "heading_indent": 8.5 },
  "page_map": { ... }
}
```

**Key measurements:**

- `gutter_x` — the x-coordinate that divides a spread into left
  (verso) and right (recto) columns. Usually half of `spread_width`.
- `body_x0` — the left edge of body text in each column. Measurable
  as the most common `x0` value across characters on body text pages.
- `paragraph_indent` — offset (in points) from `body_x0` for the
  first line of a new paragraph. Typically 10–15pt.
- `heading_indent` — offset for section headings. Typically smaller
  than `paragraph_indent`.
- `header.top_y_max` — lines with `top` coordinate ≤ this value are
  treated as running headers and stripped.

### 4. Map page layouts

The `page_map` classifies every PDF page by its layout type. Use
ranges for contiguous blocks:

```json
"page_map": {
  "1":       "single",
  "2":       "recto_only",
  "3":       "toc",
  "4":       "recto_only",
  "5-117":   "spread",
  "118-128": "spread_hanging",
  "129":     "verso_only",
  "130":     "single"
}
```

**Layout types:**

| Type | Description |
|------|-------------|
| `single` | Narrow single page (no column split). |
| `recto_only` | Spread-width but text only in the right column. |
| `verso_only` | Spread-width but text only in the left column. |
| `toc` | Spread-width, table of contents. Extracted raw (no indent detection). |
| `spread` | Standard two-column body text. Paragraph indents detected normally. |
| `spread_hanging` | Two-column text with hanging indent (e.g., References). Entry starts are outdented. |

### 5. Map chapters to pages

Each entry in the `chapters` array maps a chapter to its PDF page
range, book page range, and source Markdown file:

```json
{
  "id": "introduction",
  "title": "Introduction",
  "book_page_start": 12,
  "book_page_end": 16,
  "pdf_page_start": 7,
  "pdf_page_end": 9,
  "source_file": "02-README.md"
}
```

- `book_page_start/end` — the printed page numbers. These drive the
  column selection: even book pages map to the left (verso) column,
  odd book pages to the right (recto) column of the spread.
- `pdf_page_start/end` — the PDF page numbers (1-indexed).
- `source_file` — path relative to `source_dir`.
- `source_section` (optional) — H1 heading to extract when a file
  contains multiple sections (e.g., `"PREFACE TO SECOND EDITION"`
  within `01-Preface.md`).

### 6. Validate

Run the pipeline. It will report validation warnings if the chapter
map doesn't match the PDF:

```
⚠ [limits] 'Limits of Capitalism' not found on PDF page 47 (or 48).
```

This means the page boundaries need adjusting.

## Caching

The pipeline caches cleaned PDF text in `.sanitized.json`. On the
first run it extracts from the PDF using pdfplumber (~30s for 130
pages). On subsequent runs it loads the cache instantly after
verifying the SHA-256 hash matches the current PDF.

To persist the cache across sessions, add the `.sanitized.json` file
to the project's files. The pipeline checks the project directory
before the output directory.

## How It Works

**Comparison** (always runs): For each chapter, sentence-level
alignment between PDF text and Markdown source using
`difflib.SequenceMatcher`. Flags insertions, deletions, and
modifications with severity based on similarity ratio.

**Proofreading** (with `--proofread`): Rule-based checks on both
PDF and source text — repeated words, doubled punctuation, missing
spaces, unclosed parentheticals, tense shifts, capitalisation issues.

**Paragraph detection**: Uses character-level x-coordinates from
pdfplumber to identify first-line indents. In normal body text, an
indent of +14.2pt from the body margin signals a new paragraph. In
the References section, an *outdent* of -14.2pt signals a new entry
(hanging indent).

**Column splitting**: Each PDF spread is cropped at the gutter into
verso (left) and recto (right) book pages. Chapter text is assembled
by mapping book page numbers to exact columns, eliminating the
page-boundary bleed that would otherwise cause false positives when
two chapters share a spread.