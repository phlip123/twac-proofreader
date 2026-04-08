#!/usr/bin/env python3
"""
TWAC Proofreader Pipeline
=========================
Automated comparison of preprint PDF against Markdown source files,
plus standalone proofreading checks on both variants.

Source Markdown files are read from /mnt/project (or config.json's
source_dir). The PDF to proofread can be supplied at runtime or
defaults to the pdf_path in config.json.

All output filenames are derived from the PDF stem:
    TWAC-2025_Auflage-2_110326.pdf
      → TWAC-2025_Auflage-2_110326-sanitized.json  (cleaned text cache)
      → TWAC-2025_Auflage-2_110326-report.md        (proofreading report)

Usage:
    python3 pipeline.py [--pdf PATH] [--chapter CHAPTER_ID] [--proofread-only]
"""

import hashlib
import json
import os
import re
import sys
import difflib
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict

# ─── Configuration ────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
OUTPUT_DIR = BASE_DIR / "output"

# ─── Text Cleaning & Normalization ────────────────────────────────────────────

# Running header patterns (matched against individual column lines)
RUNNING_HEADER_RE = re.compile(
    r'^\d{1,3}\s+THE WORLD AFTER CAPITAL$'      # verso: "12 THE WORLD AFTER CAPITAL"
    r'|^THE WORLD AFTER CAPITAL$'                # verso variant
    r'|^[A-Z][A-Z\s:]+\d{1,3}$'                 # recto: "INTRODUCTION 13"
    r'|^\d{1,3}$'                                # bare page number
)


def _normalize_typography(text):
    """Normalize quotes, dashes, and whitespace to plain ASCII equivalents."""
    text = text.replace('\u2018', "'").replace('\u2019', "'")
    text = text.replace('\u201c', '"').replace('\u201d', '"')
    text = text.replace('\u2013', '-').replace('\u2014', '—')
    text = text.replace('\u00a0', ' ')
    text = re.sub(r'[ \t]+', ' ', text)
    return text


def _rejoin_hyphens(text):
    """Rejoin words split by end-of-line hyphens."""
    # word-\n  continuation  →  wordcontinuation
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)
    # word - continuation (spaced hyphen from extraction artifacts)
    text = re.sub(r'(\w[a-z])\s+-\s+([a-z]\w)', r'\1\2', text)
    # soft hyphens
    text = re.sub(r'(\w)[\xad\u00ad]\s*(\w)', r'\1\2', text)
    return text


def clean_markdown_text(raw_text):
    """Clean raw Markdown source text for comparison with PDF."""
    text = raw_text

    # Remove image markdown/HTML
    text = re.sub(r'!\[.*?\]\(.*?\)', '', text)
    text = re.sub(r'<img[^>]*>', '', text)

    # Remove HTML tags but keep content
    text = re.sub(r'<[^>]+>', '', text)

    # Remove markdown headers markup but keep text
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)

    # Remove markdown link syntax, keep text
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)

    # Remove emphasis markers (order matters: bold-italic first)
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'\1', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'(?<!\w)\*(.+?)\*(?!\w)', r'\1', text)
    text = re.sub(r'_(.+?)_', r'\1', text)

    # Remove blockquote markers
    text = re.sub(r'^>\s*', '', text, flags=re.MULTILINE)

    # Remove horizontal rules
    text = re.sub(r'^---+\s*$', '', text, flags=re.MULTILINE)

    # Normalize whitespace and typography
    text = _normalize_typography(text)
    text = re.sub(r'\n{3,}', '\n\n', text)

    return text.strip()


# ─── pdfplumber Column Extraction ─────────────────────────────────────────────

def _find_gutter(pdf):
    """Find the x-coordinate of the gutter between left and right columns.

    Samples body text pages to find the consistent gutter position.
    Falls back to page.width / 2 if detection fails.
    """
    # Sample character x-positions from several body text pages
    # (pages in the middle of the book are most reliable)
    page_width = pdf.pages[0].width
    sample_pages = [p for p in range(10, min(50, len(pdf.pages)))]
    if not sample_pages:
        return page_width / 2

    all_x0 = []
    for idx in sample_pages[:10]:
        for c in pdf.pages[idx].chars:
            all_x0.append(round(c['x0']))

    if not all_x0:
        return page_width / 2

    # Find the largest gap in x-positions
    x_vals = sorted(set(all_x0))
    max_gap = 0
    split_x = page_width / 2
    for i in range(1, len(x_vals)):
        gap = x_vals[i] - x_vals[i - 1]
        if gap > max_gap:
            max_gap = gap
            split_x = (x_vals[i - 1] + x_vals[i]) / 2

    # Sanity check: gutter should be near the middle of the page
    if abs(split_x - page_width / 2) > page_width * 0.2:
        return page_width / 2

    return split_x


def _detect_pdf_layout(pdf, spread_width_threshold=500):
    """Detect whether pages are single book pages or spread pages.

    Returns a tuple (layout_mode, median_width):
      - layout_mode = "single_page" when median width is below threshold
      - layout_mode = "spread" when median width is above/equal threshold
    """
    widths = [p.width for p in pdf.pages if p.width]
    if not widths:
        return "spread", 0.0

    sorted_widths = sorted(widths)
    median_width = sorted_widths[len(sorted_widths) // 2]
    mode = "single_page" if median_width < spread_width_threshold else "spread"
    return mode, median_width


def _collect_pypdf_dimensions(pdf_path, sample_size=3):
    """Collect page dimensions from pypdf for cross-library diagnostics."""
    try:
        from pypdf import PdfReader
    except Exception:
        return {"available": False, "reason": "pypdf import failed", "samples": []}

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as exc:
        return {"available": False, "reason": f"pypdf open failed: {exc}", "samples": []}

    samples = []
    for i, page in enumerate(reader.pages[:sample_size], 1):
        media = page.mediabox
        crop = page.cropbox
        samples.append({
            "page": i,
            "mediabox_width": float(media.width),
            "mediabox_height": float(media.height),
            "cropbox_width": float(crop.width),
            "cropbox_height": float(crop.height),
        })

    return {"available": True, "reason": None, "samples": samples}


def _extract_column(column_page, hanging_indent=False):
    """Extract paragraph-aware text from a single column (half-spread).

    Uses character-level x0 positions to detect paragraph boundaries:
      - Normal mode: lines indented +10–20pt from body margin = paragraph start
      - Hanging-indent mode (References): lines outdented -10–20pt = new entry

    Returns cleaned text with \\n\\n between paragraphs.
    """
    from collections import defaultdict, Counter

    chars = column_page.chars
    if not chars:
        return ""

    # ── Group characters into lines by y-coordinate ──
    lines_by_top = defaultdict(list)
    for c in chars:
        lines_by_top[round(c['top'])].append(c)

    # ── Determine body margin (most common first-char x0) ──
    x0_per_line = {}
    for top in sorted(lines_by_top.keys()):
        chs = sorted(lines_by_top[top], key=lambda c: c['x0'])
        x0_per_line[top] = round(chs[0]['x0'], 1)

    x0_counts = Counter(x0_per_line.values())
    body_x0 = x0_counts.most_common(1)[0][0]

    # ── Get clean text lines from extract_text() ──
    text = column_page.extract_text()
    if not text:
        return ""
    text_lines = text.split('\n')

    # ── Build indent map keyed by char-line top ──
    sorted_tops = sorted(lines_by_top.keys())

    # ── Match text lines to char lines via content similarity ──
    # (handles the off-by-one issue when extract_text merges header lines)
    indent_for_text_line = [0.0] * len(text_lines)
    ti = 0
    for top in sorted_tops:
        if ti >= len(text_lines):
            break
        indent = x0_per_line[top] - body_x0
        # Check if this char-line's first few chars match the text line
        chs = sorted(lines_by_top[top], key=lambda c: c['x0'])
        char_preview = ''.join(c['text'] for c in chs[:8]).replace(' ', '')
        text_preview = text_lines[ti][:16].replace(' ', '')
        if char_preview and text_preview and char_preview[:5] in text_preview[:10]:
            indent_for_text_line[ti] = indent
            ti += 1
        else:
            # Char line didn't match — possibly a merged header; skip it
            pass

    # ── Strip running headers (first line if it matches pattern) ──
    result_lines = []
    for i, line in enumerate(text_lines):
        stripped = line.strip()
        if not stripped:
            continue

        # Running header detection
        if i < 2 and RUNNING_HEADER_RE.match(stripped):
            continue

        indent = indent_for_text_line[i] if i < len(indent_for_text_line) else 0.0

        # ── Paragraph boundary detection ──
        is_para_break = False
        if hanging_indent:
            # References: entry starts are OUTDENTED (indent < -8)
            if indent < -8:
                is_para_break = True
        else:
            # Normal body text: paragraph starts are INDENTED (+10 to +20)
            if 8 < indent < 25:
                is_para_break = True

        # Large offsets (>50pt) are centred/display elements — also break
        if abs(indent) > 50 and i > 0:
            is_para_break = True

        if is_para_break and result_lines and result_lines[-1] != '':
            result_lines.append('')  # blank line = paragraph separator

        result_lines.append(stripped)

    # Rejoin into text, then clean
    raw = '\n'.join(result_lines)
    raw = _rejoin_hyphens(raw)
    raw = _normalize_typography(raw)
    # Collapse runs of blank lines to exactly one (paragraph break)
    raw = re.sub(r'\n{3,}', '\n\n', raw)
    return raw.strip()


def extract_and_clean_pdf(pdf_path, config=None):
    """Extract text from every page of the PDF using pdfplumber.

    Spread PDFs are split into left/right columns. Single-page PDFs are
    extracted as a single text block per page.
    Paragraph boundaries are detected via first-line indent analysis.
    The References section uses hanging-indent detection (reversed logic).

    Returns (meta_dict, pages_dict) where pages_dict is keyed by PDF page
    number as a string:
      - spread mode: {"left": "...", "right": "..."}
      - single-page mode: {"text": "..."}
    """
    try:
        import pdfplumber
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Missing dependency: pdfplumber. "
            "Install it with `python3 -m pip install pdfplumber` "
            "or restore/use a matching cached *-sanitized.json artifact in output/. "
            "If install fails with proxy errors (e.g., 'Tunnel connection failed: 403'), "
            "use an approved internal package mirror or a pre-downloaded wheelhouse."
        ) from exc

    pdf_path = Path(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    # Determine which PDF pages use hanging indent (References)
    hanging_pages = set()
    if config:
        for ch in config.get('chapters', []):
            if ch['id'] == 'references':
                for p in range(ch['pdf_page_start'], ch['pdf_page_end'] + 1):
                    hanging_pages.add(p)

    pdf = pdfplumber.open(str(pdf_path))
    layout_mode, median_width = _detect_pdf_layout(pdf)
    gutter = _find_gutter(pdf) if layout_mode == "spread" else None
    pages = {}

    for i, page in enumerate(pdf.pages, 1):
        hanging = i in hanging_pages
        if layout_mode == "spread":
            left_crop = page.crop((0, 0, gutter, page.height))
            right_crop = page.crop((gutter, 0, page.width, page.height))

            left_text = _extract_column(left_crop, hanging_indent=hanging)
            right_text = _extract_column(right_crop, hanging_indent=hanging)
            pages[str(i)] = {
                "left": left_text,
                "right": right_text,
            }
        else:
            full_text = _extract_column(page, hanging_indent=hanging)
            pages[str(i)] = {"text": full_text}

    total_pages = len(pdf.pages)
    pypdf_dims = _collect_pypdf_dimensions(pdf_path)
    pdf.close()

    meta = {
        "source_pdf": pdf_path.name,
        "source_pdf_sha256": sha,
        "total_pages": total_pages,
        "layout_mode": layout_mode,
        "median_page_width": median_width,
        "spread_width_threshold": 500,
        "detected_gutter_x": gutter,
        "pypdf_dimensions": pypdf_dims,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "extractor": "pdfplumber adaptive layout + indent paragraph detection",
    }
    return meta, pages


# ─── Caching ──────────────────────────────────────────────────────────────────

def sanitized_json_path(pdf_path, search_dirs):
    """Derive the sanitized-JSON filename from the PDF name and find it.

    For 'TWAC-2025_Auflage-2_110326.pdf' the expected artifact is
    'TWAC-2025_Auflage-2_110326-sanitized.json'.

    Searches each directory in search_dirs in order and returns the first
    match, or None if not found anywhere.
    """
    stem = Path(pdf_path).stem
    filename = f"{stem}-sanitized.json"
    for d in search_dirs:
        candidate = Path(d) / filename
        if candidate.exists():
            return candidate
    return None


def ensure_cleaned_text(config):
    """Return (meta, pages) from a cached sanitized-JSON or fresh extraction.

    Search order for the cache file:
      1. source_dir (project files — survives across sessions)
      2. OUTPUT_DIR (local output — survives within a session)
    If found and the SHA-256 matches the current PDF, use it.
    Otherwise extract fresh and save to OUTPUT_DIR.
    """
    pdf_path = Path(config['pdf_path'])
    source_dir = Path(config.get('source_dir', '/mnt/project'))

    cached = sanitized_json_path(pdf_path, [source_dir, OUTPUT_DIR])

    if cached:
        data = json.loads(cached.read_text(encoding='utf-8'))
        current_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if data['meta']['source_pdf_sha256'] == current_hash:
            n = data['meta']['total_pages']
            ts = data['meta']['extracted_at']
            print(f"  ✅ Loaded cached cleaned text from {cached}")
            print(f"     ({n} pages, extracted {ts})")
            return data['meta'], data['pages']
        else:
            print(f"  ⚠ Cached text at {cached} has hash mismatch — re-extracting")

    # Extract fresh
    print(f"  Extracting text from {pdf_path.name}...")
    meta, pages = extract_and_clean_pdf(pdf_path, config)

    # Save artifact
    OUTPUT_DIR.mkdir(exist_ok=True)
    stem = pdf_path.stem
    artifact_path = OUTPUT_DIR / f"{stem}-sanitized.json"
    with open(artifact_path, 'w', encoding='utf-8') as f:
        json.dump({"meta": meta, "pages": pages}, f, ensure_ascii=False)
    print(f"  💾 Saved cleaned text → {artifact_path}")
    print(f"     Add this file to the project to skip extraction next time.")

    return meta, pages


# ─── Chapter Loading (book-page-to-column mapping) ───────────────────────────

def load_pdf_chapter(chapter, cleaned_pages, meta=None, config=None):
    """Assemble chapter text from pre-cleaned page columns.

    Spread mode:
        book_page N -> PDF page (N // 2) + 1
        even N -> left column, odd N -> right column

    Single-page mode:
        book_page N -> PDF page N - book_to_pdf_offset
        where offset is derived from chapter config pairs.
    """
    layout_mode = (meta or {}).get('layout_mode', 'spread')
    book_to_pdf_offset = None
    if layout_mode == 'single_page' and config:
        offsets = []
        for ch in config.get('chapters', []):
            offsets.append(ch['book_page_start'] - ch['pdf_page_start'])
        if offsets:
            # Use the most common offset across chapter map.
            counts = defaultdict(int)
            for off in offsets:
                counts[off] += 1
            book_to_pdf_offset = max(counts.items(), key=lambda kv: kv[1])[0]

    parts = []
    for bp in range(chapter['book_page_start'], chapter['book_page_end'] + 1):
        if layout_mode == 'single_page':
            if book_to_pdf_offset is None:
                continue
            pdf_page = bp - book_to_pdf_offset
            page_data = cleaned_pages.get(str(pdf_page), {})
            page_text = page_data.get('text', '')
            if page_text:
                parts.append(page_text)
        else:
            pdf_page = (bp // 2) + 1
            column = 'left' if bp % 2 == 0 else 'right'
            page_data = cleaned_pages.get(str(pdf_page), {})
            col_text = page_data.get(column, '')
            if col_text:
                parts.append(col_text)
    return '\n\n'.join(parts)


# ─── Validation ───────────────────────────────────────────────────────────────

def validate_page_count(meta, config):
    """Compare actual PDF page count against the config's chapter map.

    Returns a list of warning strings (empty if everything matches).
    """
    warnings = []
    actual = meta['total_pages']

    # Find the highest page referenced in the chapter map
    max_configured = 0
    for ch in config['chapters']:
        max_configured = max(max_configured, ch['pdf_page_end'])

    config_total = config.get('total_pdf_pages')
    if config_total and config_total != actual:
        warnings.append(
            f"Config says total_pdf_pages={config_total} but PDF has "
            f"{actual} pages."
        )
    if max_configured > actual:
        warnings.append(
            f"Chapter map references PDF page {max_configured} but the PDF "
            f"only has {actual} pages. The chapter map needs updating."
        )
    elif max_configured < actual:
        gap = actual - max_configured
        warnings.append(
            f"PDF has {actual} pages but the chapter map only covers up to "
            f"page {max_configured} ({gap} unmapped page(s) at the end)."
        )

    return warnings


def _get_full_page_text(cleaned_pages, pdf_page):
    """Get concatenated left+right text for a PDF page (for validation)."""
    page_data = cleaned_pages.get(str(pdf_page), {})
    if 'text' in page_data:
        return page_data.get('text', '')
    left = page_data.get('left', '')
    right = page_data.get('right', '')
    return f"{left}\n{right}"


def verify_chapter_boundaries(chapters, cleaned_pages):
    """Check whether each chapter's heading text appears near its expected
    start page. Returns a list of (chapter_id, warning_string) tuples.

    This catches pagination drift when a new proof round adds or removes
    pages, shifting chapter boundaries relative to the config.
    """
    drift_warnings = []

    for ch in chapters:
        start_page = ch['pdf_page_start']
        text = _get_full_page_text(cleaned_pages, start_page)
        if not text.strip():
            drift_warnings.append((
                ch['id'],
                f"PDF page {start_page} has no text — expected start of "
                f"'{ch['title']}'."
            ))
            continue

        # Build candidate heading strings to search for
        candidates = []

        # The chapter title itself (e.g. "Knowledge", "Economic Freedom")
        title = ch['title']
        # Strip leading numbering like "1. " or "16. "
        bare_title = re.sub(r'^\d+\.\s*', '', title)
        candidates.append(bare_title)

        # For part intro pages, look for "PART I" etc.
        if title.startswith('Part '):
            candidates.append(title.split(':')[0])  # "Part I", "Part IV"

        # Also try the source_section value if present
        section = ch.get('source_section')
        if section:
            candidates.append(section)

        # Check if any candidate appears in the page text (case-insensitive)
        text_lower = text.lower()
        found = any(c.lower() in text_lower for c in candidates)

        if not found:
            # Also check the next page
            next_text = _get_full_page_text(cleaned_pages, start_page + 1)
            found = any(c.lower() in next_text.lower() for c in candidates)

        if not found:
            drift_warnings.append((
                ch['id'],
                f"'{bare_title}' not found on PDF page {start_page} "
                f"(or {start_page + 1}). Chapter boundary may have "
                f"shifted — check page map."
            ))

    return drift_warnings


def load_source_chapter(chapter, source_dir):
    """Load source Markdown text for a chapter from the project files.

    If the chapter config includes a 'source_section' key, only the text
    under that heading (up to the next H1) is returned. This handles
    files like 01-Preface.md which contain multiple top-level sections.
    """
    source_file = source_dir / chapter.get('source_file', '')
    if not source_file.exists():
        return None

    raw = source_file.read_text(encoding='utf-8')

    # If a specific section is requested, extract only that section
    section = chapter.get('source_section')
    if section:
        # Find the heading line for this section
        pattern = re.compile(
            r'^#\s+' + re.escape(section) + r'\s*$',
            re.MULTILINE
        )
        m = pattern.search(raw)
        if m:
            start = m.start()
            # Find the next H1 heading (or end of file)
            next_h1 = re.search(r'^#\s+', raw[m.end():], re.MULTILINE)
            if next_h1:
                end = m.end() + next_h1.start()
            else:
                end = len(raw)
            raw = raw[start:end]

    return clean_markdown_text(raw)


# ─── Sentence Splitting ──────────────────────────────────────────────────────

def split_sentences(text):
    """Split text into sentences for comparison."""
    # Split on sentence-ending punctuation followed by space or newline
    # Be careful with abbreviations, citations, etc.
    text = re.sub(r'\n+', ' ', text)  # join paragraphs for sentence splitting
    text = re.sub(r'\s+', ' ', text)

    # Simple sentence splitter that handles common abbreviations
    abbrevs = r'(?:Mr|Mrs|Ms|Dr|Prof|Inc|Ltd|Jr|Sr|vs|etc|e\.g|i\.e|al|Fig|Vol|No|pp|ed|Rev|St|Corp|Dept|Univ|approx|ca|cf|est)'
    # Split on period/question/exclamation followed by space and uppercase
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z"\(])', text)

    # Rejoin sentences that were split on abbreviations
    merged = []
    buffer = ""
    for part in parts:
        if buffer:
            part = buffer + " " + part
            buffer = ""
        # Check if this ends with an abbreviation
        if re.search(abbrevs + r'\.\s*$', part):
            buffer = part
        else:
            merged.append(part.strip())
    if buffer:
        merged.append(buffer.strip())

    return [s for s in merged if len(s) > 5]  # skip tiny fragments


# ─── Diff Engine ──────────────────────────────────────────────────────────────

class DiffFinding:
    def __init__(self, category, severity, chapter_id, chapter_title,
                 pdf_page=None, description="", pdf_text="", source_text=""):
        self.category = category      # TEXT_CHANGE, ADDITION, DELETION, TYPO, FORMAT, TENSE, STYLE
        self.severity = severity      # ERROR, WARNING, INFO, QUERY
        self.chapter_id = chapter_id
        self.chapter_title = chapter_title
        self.pdf_page = pdf_page
        self.description = description
        self.pdf_text = pdf_text[:200] if pdf_text else ""
        self.source_text = source_text[:200] if source_text else ""

    def to_dict(self):
        d = {
            'category': self.category,
            'severity': self.severity,
            'chapter': self.chapter_title,
            'description': self.description,
        }
        if self.pdf_page:
            d['pdf_page'] = self.pdf_page
        if self.pdf_text:
            d['pdf_text'] = self.pdf_text
        if self.source_text:
            d['source_text'] = self.source_text
        return d


def compare_texts(pdf_text, source_text, chapter):
    """Compare PDF and source text at sentence level, return findings."""
    findings = []

    pdf_sents = split_sentences(pdf_text)
    src_sents = split_sentences(source_text)

    if not pdf_sents or not src_sents:
        findings.append(DiffFinding(
            'COMPARISON', 'WARNING', chapter['id'], chapter['title'],
            description="Could not extract enough text for comparison."
        ))
        return findings

    # Use SequenceMatcher on sentences
    matcher = difflib.SequenceMatcher(None, pdf_sents, src_sents)
    opcodes = matcher.get_opcodes()

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'equal':
            continue

        if tag == 'replace':
            for idx in range(max(i2 - i1, j2 - j1)):
                pdf_s = pdf_sents[i1 + idx] if (i1 + idx) < i2 else ""
                src_s = src_sents[j1 + idx] if (j1 + idx) < j2 else ""
                if pdf_s and src_s:
                    # Check if it's a minor vs major change
                    ratio = difflib.SequenceMatcher(None, pdf_s.lower(), src_s.lower()).ratio()
                    if ratio > 0.85:
                        severity = 'INFO'
                        cat = 'MINOR_CHANGE'
                    elif ratio > 0.5:
                        severity = 'WARNING'
                        cat = 'TEXT_CHANGE'
                    else:
                        severity = 'QUERY'
                        cat = 'MAJOR_CHANGE'

                    # Generate a human-readable diff description
                    desc = _describe_sentence_diff(pdf_s, src_s)
                    findings.append(DiffFinding(
                        cat, severity, chapter['id'], chapter['title'],
                        description=desc, pdf_text=pdf_s, source_text=src_s
                    ))

        elif tag == 'insert':
            for j in range(j1, j2):
                findings.append(DiffFinding(
                    'DELETION', 'WARNING', chapter['id'], chapter['title'],
                    description="Text in online source not found in PDF.",
                    source_text=src_sents[j]
                ))

        elif tag == 'delete':
            for i in range(i1, i2):
                findings.append(DiffFinding(
                    'ADDITION', 'WARNING', chapter['id'], chapter['title'],
                    description="Text in PDF not found in online source.",
                    pdf_text=pdf_sents[i]
                ))

    return findings


def _describe_sentence_diff(pdf_s, src_s):
    """Generate a concise description of how two sentences differ."""
    # Word-level diff
    pdf_words = pdf_s.split()
    src_words = src_s.split()
    sm = difflib.SequenceMatcher(None, pdf_words, src_words)

    changes = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'replace':
            changes.append(f'"{" ".join(pdf_words[i1:i2])}" (PDF) vs "{" ".join(src_words[j1:j2])}" (source)')
        elif tag == 'insert':
            changes.append(f'source has extra: "{" ".join(src_words[j1:j2])}"')
        elif tag == 'delete':
            changes.append(f'PDF has extra: "{" ".join(pdf_words[i1:i2])}"')

    if len(changes) <= 3:
        return "; ".join(changes)
    else:
        return f"{len(changes)} word-level differences found."


# ─── Proofreading Engine ─────────────────────────────────────────────────────

PROOFREADING_RULES = [
    {
        'id': 'DOUBLE_WORD',
        'pattern': r'\b(\w{3,})\s+\1\b',
        'description': 'Repeated word: "{match}"',
        'severity': 'ERROR',
        'category': 'TYPO',
        'exceptions': ['CAPITAL', 'Knowledge', 'Attention', 'Freedom',
                       'Capitalism', 'Scarcity', 'Capital', 'Humanism',
                       'Democracy', 'Conclusion', 'Population', 'Needs',
                       'History', 'Learning', 'Misallocation', 'Trapped',
                       'THE', 'WORLD', 'AFTER', 'PART',
                       'that', 'the', 'had', 'has'],
    },
    {
        'id': 'DOUBLE_SPACE',
        'pattern': r'[^\n] {2,}[^\n]',
        'description': 'Double space detected',
        'severity': 'WARNING',
        'category': 'FORMAT',
    },
    {
        'id': 'SPACE_BEFORE_PUNCT',
        'pattern': r'\w +[,;:!?]',
        'description': 'Space before punctuation',
        'severity': 'WARNING',
        'category': 'TYPO',
    },
    {
        'id': 'DOUBLE_PUNCT',
        # Exclude URLs/query strings that naturally contain ".." sequences
        'pattern': r'(?<!/)(?<!\.)(?<![_=&])\.\.(?!\.)(?!/)(?![_=&])|,,|;;|::(?!//)|[!?]{2,}',
        'description': 'Doubled punctuation: "{match}"',
        'severity': 'ERROR',
        'category': 'TYPO',
        'exceptions': ['http', 'www', '.com', '.org', '://', 'dq=', '&', '._', '_T'],
    },
    {
        'id': 'UNCLOSED_PAREN',
        'pattern': r'\([^)]{200,}',
        'description': 'Very long unclosed parenthetical (possible missing close-paren)',
        'severity': 'WARNING',
        'category': 'FORMAT',
    },
    {
        'id': 'UNCLOSED_QUOTE',
        'pattern': r'"[^"]{500,}',
        'description': 'Very long unclosed quotation (possible missing close-quote)',
        'severity': 'WARNING',
        'category': 'FORMAT',
    },
    # ORPHAN_PAREN disabled — unreliable on page-level PDF extraction
    # since opening parens frequently appear on the preceding page.
    {
        'id': 'CAPITAL_AFTER_COMMA',
        # Only flag capitals after comma when NOT a proper noun / known pattern
        'pattern': r',\s+(?!The |A |An |In |On |At |As |If |It |But |And |Or |For |So |No |Not |One |Some |This |That |These |Those |We |I |He |She |They |You |My |His |Her |Its |Our |Their |Dr |Mr |Mrs |Ms |Prof |Part |Chapter |Section |Figure |Table |According |However |Moreover |Furthermore |Instead |Although |Because |While |Where |When |Since |During |After |Before |Between |Through |Within |Without |About |Under |Over |Into |From |With |Against |Along |Among |Beyond |Toward |Until )[A-Z][a-z]{4,}(?!\s+[A-Z])',
        'description': 'Unexpected capital letter after comma (possible sentence break error)',
        'severity': 'INFO',
        'category': 'FORMAT',
    },
    {
        'id': 'MISSING_SPACE_AFTER_PERIOD',
        # Match end-of-sentence period directly touching start of new sentence
        # Exclude: URLs, domain names (e.g. Inc.Com, Markets.Businessinsider)
        'pattern': r'(?<!\bwww)(?<!\bhttp)(?<!\binc)(?<!\bcorp)(?<!\bltd)(?<!\betc)(?<!\.\w)[a-z]\.(?=[A-Z][a-z]{2,})',
        'description': 'Missing space after period',
        'severity': 'ERROR',
        'category': 'TYPO',
        'exceptions': ['.Com', '.Org', '.Net', '.Edu', '.Gov', '.Io', '.Co',
                       'Inc.', 'Markets.', 'Books.', 'Docs.', 'News.',
                       'Blog.', 'Apps.', 'Mail.', 'Drive.', 'Play.'],
    },
    {
        'id': 'EM_DASH_SPACE',
        'pattern': r'\s—\s',
        'description': 'Spaces around em-dash (may be intentional; check house style)',
        'severity': 'INFO',
        'category': 'STYLE',
    },
    {
        'id': 'REPEATED_CAPITAL',
        'pattern': r'[A-Z]{2}[a-z]',
        'description': 'Possible double-capital typo: "{match}"',
        'severity': 'WARNING',
        'category': 'TYPO',
        'exceptions': ['GDP', 'DNA', 'CEO', 'USA', 'HIV', 'AIDS', 'COVID', 'IOT',
                       'CDO', 'UBI', 'ICU', 'LED', 'IPO', 'ISP', 'API', 'CDN',
                       'FOX', 'EMV', 'PDF', 'PhD', 'NHS', 'UNESCO', 'WiFi',
                       'ACM', 'IEEE', 'ISBN', 'DOI', 'OECD', 'WHO', 'IMF',
                       'McDonald', 'iPhone', 'YouTube', 'GitHub', 'OpenAI',
                       'DeepMind', 'McKinsey', 'McCar', 'McGr', 'SPac',
                       'PART', 'PART I', 'PART V', 'CONTENTS', 'THE',
                       'PREFACE', 'ORIGINAL', 'LAYING', 'FOUNDATION',
                       'CAPITAL', 'ATTENTION', 'SCARCE', 'ENHANCING',
                       'FREEDOM', 'TAKING', 'ACTION', 'REA', 'CON',
                       'PProgress'],  # include known typo for detection
    },
    {
        'id': 'TENSE_SHIFT',
        'pattern': r'(?:we|I|they|he|she|it)\s+(?:was|were|had)\s+\w+.*?(?:we|I|they|he|she|it)\s+(?:is|are|has|have)\s+',
        'description': 'Possible tense shift within passage',
        'severity': 'INFO',
        'category': 'TENSE',
    },
]


def proofread_text(text, chapter, source_label="PDF"):
    """Run proofreading rules against text, return findings."""
    findings = []

    for rule in PROOFREADING_RULES:
        pattern = rule['pattern']
        exceptions = rule.get('exceptions', [])

        for m in re.finditer(pattern, text, re.IGNORECASE if rule['id'] == 'TENSE_SHIFT' else 0):
            match_text = m.group(0)

            # Get broad context for display
            ctx_start = max(0, m.start() - 40)
            ctx_end = min(len(text), m.end() + 40)
            context = text[ctx_start:ctx_end].replace('\n', ' ')

            # Get narrow context for exception checking (match + 10 chars each side)
            narrow_start = max(0, m.start() - 10)
            narrow_end = min(len(text), m.end() + 10)
            narrow_context = text[narrow_start:narrow_end].replace('\n', ' ')

            # Check exceptions against match text and narrow context
            skip = False
            for exc in exceptions:
                if exc.lower() in match_text.lower() or exc.lower() in narrow_context.lower():
                    skip = True
                    break
            if skip:
                continue

            desc = rule['description'].replace('{match}', match_text[:50])

            finding = DiffFinding(
                rule['category'], rule['severity'],
                chapter['id'], chapter['title'],
                description=f"[{source_label}] {desc}",
                pdf_text=f"...{context}..." if source_label == "PDF" else "",
                source_text=f"...{context}..." if source_label == "Source" else ""
            )
            findings.append(finding)

    return findings


# Known issues from earlier proofreading sessions (Chat 1 & Chat 2)
KNOWN_ISSUES = [
    {
        'pdf_page': 3,
        'category': 'FORMAT',
        'severity': 'QUERY',
        'description': 'TOC numbering: the online edition does not assign sequential section numbering; the PDF adds "1. Knowledge", "2. Optimism", etc.',
    },
    {
        'pdf_page': 5,
        'category': 'TEXT_CHANGE',
        'severity': 'QUERY',
        'description': 'Preface to 2nd Edition: online edition reads "I am excited to be issuing this second edition with Piper Verlag in Germany (initially in German and then also in English)." — PDF text differs (check wording).',
    },
    {
        'pdf_page': 8,
        'category': 'FORMAT',
        'severity': 'WARNING',
        'description': 'The Beginning of Infinity: online edition italicises this book title; check PDF matches.',
    },
    {
        'pdf_page': 15,
        'category': 'FORMAT',
        'severity': 'QUERY',
        'description': 'Part introductory pages (part-x/README.md equivalents): should these appear darker / differently styled?',
    },
    {
        'pdf_page': 20,
        'category': 'TYPO',
        'severity': 'ERROR',
        'description': '"PProgress" — double capital P (Humanism chapter).',
    },
    {
        'pdf_page': 21,
        'category': 'TYPO',
        'severity': 'WARNING',
        'description': 'Incorrect space after em-dash.',
    },
    {
        'pdf_page': 22,
        'category': 'TYPO',
        'severity': 'ERROR',
        'description': 'Incorrect paragraph break (History chapter).',
    },
    {
        'pdf_page': 25,
        'category': 'FORMAT',
        'severity': 'WARNING',
        'description': 'Consistency: all other internal references write Part numbers as words; this page uses numerals.',
    },
    {
        'pdf_page_range': '86-87',
        'category': 'LAYOUT',
        'severity': 'INFO',
        'description': 'Spread pp.170-171/172-173: right-hand page of first spread runs short. Accepted as lesser evil vs. splitting citation "(Vosoughi et al., 2018)" across page turn or orphaning "FREEDOM TO CREATE" heading.',
    },
]


# ─── Report Generator ────────────────────────────────────────────────────────

def generate_report(all_findings, config, source_coverage, output_path,
                    known_issues=None, pdf_meta=None, drift_warnings=None):
    """Generate a Markdown report from all findings."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    known_issues = known_issues or []
    drift_warnings = drift_warnings or []

    # Use runtime metadata if available, fall back to config
    pdf_name = pdf_meta['source_pdf'] if pdf_meta else config.get('pdf_path', '?')
    total_pages = pdf_meta['total_pages'] if pdf_meta else config.get('total_pdf_pages', '?')
    source_dir = config.get('source_dir', '/mnt/project')

    lines = [
        f"# TWAC Proofreader Report",
        f"",
        f"**Generated:** {now}",
        f"**PDF:** `{pdf_name}`",
        f"**Source:** `{source_dir}`",
        f"**Total PDF pages:** {total_pages}",
        f"**Chapters configured:** {len(config['chapters'])}",
        f"**Source files available:** {source_coverage['available']}/{source_coverage['total']}",
        f"",
    ]

    # Page count / drift warnings
    if drift_warnings:
        lines.append(f"**⚠ {len(drift_warnings)} validation warning(s)** — see below.")
        lines.append("")

    lines.extend(["---", ""])

    # Summary statistics
    by_severity = defaultdict(int)
    by_category = defaultdict(int)
    for f in all_findings:
        by_severity[f.severity] += 1
        by_category[f.category] += 1

    lines.append("## Summary\n")
    lines.append(f"| Severity | Count |")
    lines.append(f"|----------|-------|")
    for sev in ['ERROR', 'WARNING', 'QUERY', 'INFO']:
        if by_severity[sev]:
            lines.append(f"| {sev} | {by_severity[sev]} |")
    lines.append("")

    lines.append(f"| Category | Count |")
    lines.append(f"|----------|-------|")
    for cat in sorted(by_category.keys()):
        lines.append(f"| {cat} | {by_category[cat]} |")
    lines.append("")

    # Validation warnings (page count mismatch, chapter boundary drift)
    if drift_warnings:
        lines.append("## Validation Warnings\n")
        lines.append("The following issues were detected when validating the chapter "
                      "map against the current PDF. These may indicate that the "
                      "chapter-to-page mapping in `config.json` needs updating.\n")
        for i, w in enumerate(drift_warnings, 1):
            lines.append(f"{i}. ⚠ {w}")
        lines.append("")

    # Source coverage
    source_dir = Path(config.get('source_dir', '/mnt/project'))
    lines.append("## Source Coverage\n")
    for ch in config['chapters']:
        sf = ch.get('source_file', '')
        source_path = source_dir / sf if sf else None
        exists = source_path and source_path.exists()
        status = "✅" if exists else "❌ MISSING"
        label = sf or '(none)'
        lines.append(f"- **{ch['title']}** (`{label}`): {status}")
    lines.append("")

    # Findings by chapter
    lines.append("---\n")
    lines.append("## Findings by Chapter\n")

    # Group findings by chapter
    by_chapter = defaultdict(list)
    for f in all_findings:
        by_chapter[f.chapter_id].append(f)

    for ch in config['chapters']:
        ch_findings = by_chapter.get(ch['id'], [])
        if not ch_findings:
            continue

        lines.append(f"### {ch['title']}")
        lines.append(f"*PDF pages {ch['pdf_page_start']}–{ch['pdf_page_end']} "
                      f"(book pp. {ch['book_page_start']}–{ch['book_page_end']})*\n")

        # Sort by severity
        sev_order = {'ERROR': 0, 'WARNING': 1, 'QUERY': 2, 'INFO': 3}
        ch_findings.sort(key=lambda f: sev_order.get(f.severity, 9))

        for i, finding in enumerate(ch_findings, 1):
            icon = {'ERROR': '🔴', 'WARNING': '🟡', 'QUERY': '🔵', 'INFO': '⚪'}.get(finding.severity, '⚪')
            lines.append(f"**{i}. {icon} [{finding.severity}] {finding.category}**")
            lines.append(f"{finding.description}")
            if finding.pdf_text:
                lines.append(f"> **PDF:** {finding.pdf_text}")
            if finding.source_text:
                lines.append(f"> **Source:** {finding.source_text}")
            lines.append("")

    # Previously identified issues (from earlier proofreading sessions)
    if known_issues:
        lines.append("---\n")
        lines.append("## Previously Identified Issues\n")
        lines.append("These issues were identified in earlier proofreading sessions and are included here for completeness.\n")

        sev_order = {'ERROR': 0, 'WARNING': 1, 'QUERY': 2, 'INFO': 3}
        sorted_ki = sorted(known_issues, key=lambda ki: sev_order.get(ki['severity'], 9))

        for i, ki in enumerate(sorted_ki, 1):
            icon = {'ERROR': '🔴', 'WARNING': '🟡', 'QUERY': '🔵', 'INFO': '⚪'}.get(ki['severity'], '⚪')
            page_ref = ki.get('pdf_page') or ki.get('pdf_page_range', '?')
            lines.append(f"**{i}. {icon} [{ki['severity']}] {ki['category']}** — PDF page {page_ref}")
            lines.append(f"{ki['description']}")
            lines.append("")

    # Missing chapters section
    missing_source = [ch for ch in config['chapters']
                      if ch.get('source_file')
                      and not (source_dir / ch['source_file']).exists()]
    if missing_source:
        lines.append("---\n")
        lines.append("## Missing Source Files\n")
        lines.append("The following chapters could not be compared because their source file was not found:\n")
        for ch in missing_source:
            lines.append(f"- {ch['title']}: `{ch['source_file']}`")
        lines.append("")

    report_text = '\n'.join(lines)
    output_path.write_text(report_text, encoding='utf-8')
    return report_text


# ─── Main Pipeline ────────────────────────────────────────────────────────────

def run_pipeline(pdf_path=None, chapter_filter=None, proofread_only=False):
    """Execute the full proofreading pipeline.

    Args:
        pdf_path: Path to the PDF to proofread. If None, uses config's
                  pdf_path as a fallback.
        chapter_filter: If set, only process this chapter ID.
        proofread_only: If True, skip source comparison.
    """
    print("=" * 60)
    print("TWAC Proofreader Pipeline")
    print("=" * 60)

    # Load config (template — chapter map and source locations)
    config = json.loads(CONFIG_PATH.read_text())
    source_dir = Path(config.get('source_dir', '/mnt/project'))

    # Resolve PDF path: CLI arg overrides config
    if pdf_path:
        config['pdf_path'] = str(pdf_path)
    pdf_path = Path(config['pdf_path'])
    if not pdf_path.exists():
        print(f"ERROR: PDF not found: {pdf_path}")
        sys.exit(1)
    pdf_stem = pdf_path.stem

    chapters = config['chapters']
    if chapter_filter:
        chapters = [ch for ch in chapters if ch['id'] == chapter_filter]
        if not chapters:
            print(f"ERROR: Chapter '{chapter_filter}' not found in config.")
            sys.exit(1)

    print(f"\nPDF: {pdf_path.name}")
    print(f"Source directory: {source_dir}")
    print(f"Chapters: {len(chapters)}")

    # ── Step 1: ensure cleaned PDF text (cached or fresh extraction) ──

    meta, cleaned_pages = ensure_cleaned_text(config)

    # ── Step 2: validate page count against chapter map ──

    all_drift_warnings = []

    page_warnings = validate_page_count(meta, config)
    for w in page_warnings:
        print(f"  ⚠ {w}")
    all_drift_warnings.extend(page_warnings)

    # ── Step 3: verify chapter boundaries ──

    boundary_warnings = verify_chapter_boundaries(chapters, cleaned_pages)
    for ch_id, w in boundary_warnings:
        print(f"  ⚠ [{ch_id}] {w}")
        all_drift_warnings.append(f"[{ch_id}] {w}")

    if not all_drift_warnings:
        print(f"  ✅ Chapter map validated — all {len(chapters)} boundaries confirmed.")

    # ── Step 4: run proofreading and comparison ──

    all_findings = []
    source_available = 0
    source_total = len([ch for ch in chapters if ch.get('source_file')])

    for ch in chapters:
        print(f"\n  [{ch['id']}] {ch['title']} (PDF pp. {ch['pdf_page_start']}-{ch['pdf_page_end']})")

        # Load PDF text from pre-cleaned pages
        pdf_text = load_pdf_chapter(ch, cleaned_pages, meta=meta, config=config)
        if not pdf_text or len(pdf_text) < 20:
            print(f"    ⚠ No/insufficient PDF text extracted")
            continue
        print(f"    PDF text: {len(pdf_text)} chars")

        # Run proofreading on PDF text
        proof_findings = proofread_text(pdf_text, ch, "PDF")
        all_findings.extend(proof_findings)
        if proof_findings:
            print(f"    Proofreading (PDF): {len(proof_findings)} findings")

        # Load source text and compare
        if not proofread_only:
            source_text = load_source_chapter(ch, source_dir)
            if source_text and len(source_text) > 50:
                source_available += 1
                print(f"    Source text: {len(source_text)} chars ({ch.get('source_file', '?')})")

                # Run proofreading on source text too
                src_proof = proofread_text(source_text, ch, "Source")
                all_findings.extend(src_proof)
                if src_proof:
                    print(f"    Proofreading (Source): {len(src_proof)} findings")

                # Run comparison
                diff_findings = compare_texts(pdf_text, source_text, ch)
                all_findings.extend(diff_findings)
                if diff_findings:
                    print(f"    Comparison: {len(diff_findings)} differences")
            else:
                if ch.get('source_file'):
                    print(f"    ⚠ No source text available for comparison")

    # ── Generate report (filename derived from PDF stem) ──

    OUTPUT_DIR.mkdir(exist_ok=True)
    report_path = OUTPUT_DIR / f"{pdf_stem}-report.md"
    coverage = {'available': source_available, 'total': source_total}
    report = generate_report(
        all_findings, config, coverage, report_path,
        known_issues=KNOWN_ISSUES,
        pdf_meta=meta,
        drift_warnings=all_drift_warnings,
    )

    total_count = len(all_findings) + len(KNOWN_ISSUES)
    print(f"\n{'=' * 60}")
    print(f"COMPLETE: {total_count} total findings")
    print(f"  Errors: {sum(1 for f in all_findings if f.severity == 'ERROR')}")
    print(f"  Warnings: {sum(1 for f in all_findings if f.severity == 'WARNING')}")
    print(f"  Queries: {sum(1 for f in all_findings if f.severity == 'QUERY')}")
    print(f"  Info: {sum(1 for f in all_findings if f.severity == 'INFO')}")
    print(f"  Previously identified: {len(KNOWN_ISSUES)}")
    print(f"  Validation warnings: {len(all_drift_warnings)}")
    print(f"  Source coverage: {source_available}/{source_total} chapters")
    print(f"\nReport: {report_path}")
    print("=" * 60)

    return all_findings


def main():
    chapter_filter = None
    proofread_only = False
    pdf_path = None

    for arg in sys.argv[1:]:
        if arg == '--proofread-only':
            proofread_only = True
        elif arg.startswith('--chapter='):
            chapter_filter = arg.split('=', 1)[1]
        elif arg.startswith('--pdf='):
            pdf_path = arg.split('=', 1)[1]
        elif arg.startswith('--pdf'):
            # Handle --pdf /path/to/file (space-separated)
            idx = sys.argv.index(arg)
            if idx + 1 < len(sys.argv):
                pdf_path = sys.argv[idx + 1]

    try:
        run_pipeline(pdf_path=pdf_path, chapter_filter=chapter_filter,
                     proofread_only=proofread_only)
    except RuntimeError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()

