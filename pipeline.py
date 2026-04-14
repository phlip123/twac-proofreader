#!/usr/bin/env python3
"""
TWAC Proofreader Pipeline
=========================
Automated comparison of preprint PDF against Markdown source files,
plus optional standalone proofreading checks on both variants.

All filenames are derived from the PDF stem:
    TWAC-2025_Auflage-2_110326.pdf
      → TWAC-2025_Auflage-2_110326.config.json   (layout + chapter map)
      → TWAC-2025_Auflage-2_110326.sanitized.json (cleaned text cache)
      → TWAC-2025_Auflage-2_110326.report.md      (proofreading report)

Usage:
    python3 pipeline.py --pdf PATH [--chapter ID] [--proofread]
"""

import hashlib
import json
import re
import sys
import difflib
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict

# ─── Constants ────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "output"


# ─── Text Normalization ──────────────────────────────────────────────────────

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
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)
    text = re.sub(r'(\w[a-z])\s+-\s+([a-z]\w)', r'\1\2', text)
    text = re.sub(r'(\w)[\xad\u00ad]\s*(\w)', r'\1\2', text)
    return text


def clean_markdown_text(raw_text):
    """Clean raw Markdown source text for comparison with PDF."""
    text = raw_text
    text = re.sub(r'!\[.*?\]\(.*?\)', '', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'\1', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'(?<!\w)\*(.+?)\*(?!\w)', r'\1', text)
    text = re.sub(r'_(.+?)_', r'\1', text)
    text = re.sub(r'^>\s*', '', text, flags=re.MULTILINE)
    text = re.sub(r'^---+\s*$', '', text, flags=re.MULTILINE)
    text = _normalize_typography(text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


# ─── Config Loading ───────────────────────────────────────────────────────────

def expand_page_map(page_map_config):
    """Expand range keys like "5-117" into per-page entries."""
    result = {}
    for key, layout_type in page_map_config.items():
        if '-' in key:
            start, end = key.split('-')
            for p in range(int(start), int(end) + 1):
                result[p] = layout_type
        else:
            result[int(key)] = layout_type
    return result


def find_config(pdf_path, search_dirs):
    """Find the config file for a given PDF.

    Looks for <stem>.config.json in each search directory.
    """
    stem = Path(pdf_path).stem
    filename = f"{stem}.config.json"
    for d in search_dirs:
        candidate = Path(d) / filename
        if candidate.exists():
            return candidate
    return None


def load_config(pdf_path, source_dir='/mnt/project'):
    """Load and validate the config for a PDF."""
    pdf_path = Path(pdf_path)
    search_dirs = [Path(source_dir), OUTPUT_DIR, BASE_DIR]
    config_path = find_config(pdf_path, search_dirs)

    if not config_path:
        print(f"ERROR: No config found for {pdf_path.name}")
        print(f"  Expected: {pdf_path.stem}.config.json")
        print(f"  Searched: {', '.join(str(d) for d in search_dirs)}")
        sys.exit(1)

    config = json.loads(config_path.read_text(encoding='utf-8'))
    config['_config_path'] = str(config_path)
    config['_pdf_path'] = str(pdf_path)
    print(f"  Config: {config_path}")
    return config


# ─── Column Extraction (config-driven) ────────────────────────────────────────

RUNNING_HEADER_RE = re.compile(
    r'^\d{1,3}\s+THE WORLD AFTER CAPITAL$'
    r'|^THE WORLD AFTER CAPITAL$'
    r'|^[A-Z][A-Z\s:]+\d{1,3}$'
    r'|^\d{1,3}$'
)


def _extract_column(column_page, layout, side, indent_mode='normal'):
    """Extract paragraph-aware text from a single column.

    Args:
        column_page: pdfplumber cropped page object.
        layout: The layout section of the config.
        side: 'verso' or 'recto' — selects column geometry.
        indent_mode: 'normal' (indent = para start),
                     'hanging' (outdent = entry start),
                     'none' (no paragraph detection).
    """
    from collections import defaultdict

    chars = column_page.chars
    if not chars:
        return ""

    col_config = layout[side]
    body_x0 = col_config['body_x0']
    para_indent = col_config['paragraph_indent']
    header_y_max = layout['header']['top_y_max']

    # ── Group characters into lines by y-coordinate ──
    lines_by_top = defaultdict(list)
    for c in chars:
        lines_by_top[round(c['top'])].append(c)

    # ── Build indent map per char-line ──
    sorted_tops = sorted(lines_by_top.keys())
    indent_for_top = {}
    for top in sorted_tops:
        chs = sorted(lines_by_top[top], key=lambda c: c['x0'])
        indent_for_top[top] = chs[0]['x0'] - body_x0

    # ── Get clean text from extract_text() ──
    text = column_page.extract_text()
    if not text:
        return ""
    text_lines = text.split('\n')

    # ── Match text lines to char lines via content similarity ──
    indent_for_text_line = [0.0] * len(text_lines)
    top_for_text_line = [0] * len(text_lines)
    ti = 0
    for top in sorted_tops:
        if ti >= len(text_lines):
            break
        chs = sorted(lines_by_top[top], key=lambda c: c['x0'])
        char_preview = ''.join(c['text'] for c in chs[:8]).replace(' ', '')
        text_preview = text_lines[ti][:16].replace(' ', '')
        if char_preview and text_preview and char_preview[:5] in text_preview[:10]:
            indent_for_text_line[ti] = indent_for_top[top]
            top_for_text_line[ti] = top
            ti += 1

    # ── Assemble output with paragraph markers ──
    result_lines = []
    for i, line in enumerate(text_lines):
        stripped = line.strip()
        if not stripped:
            continue

        top = top_for_text_line[i]

        # Strip running headers (lines at top of page)
        if top > 0 and top <= header_y_max:
            if RUNNING_HEADER_RE.match(stripped):
                continue

        indent = indent_for_text_line[i]

        # ── Paragraph boundary detection ──
        is_para_break = False
        if indent_mode == 'normal':
            if 8 < indent < 25:
                is_para_break = True
        elif indent_mode == 'hanging':
            if indent < -8:
                is_para_break = True
        # indent_mode == 'none': never break

        # Large offsets (centred/display elements) always break
        if abs(indent) > 50 and i > 0:
            is_para_break = True

        if is_para_break and result_lines and result_lines[-1] != '':
            result_lines.append('')

        result_lines.append(stripped)

    raw = '\n'.join(result_lines)
    raw = _rejoin_hyphens(raw)
    raw = _normalize_typography(raw)
    raw = re.sub(r'\n{3,}', '\n\n', raw)
    return raw.strip()


def _extract_raw(column_page, layout):
    """Extract text without paragraph detection (for TOC pages etc.)."""
    header_y_max = layout['header']['top_y_max']
    from collections import defaultdict

    chars = column_page.chars
    if not chars:
        return ""

    lines_by_top = defaultdict(list)
    for c in chars:
        lines_by_top[round(c['top'])].append(c)

    text = column_page.extract_text()
    if not text:
        return ""

    # Strip running header lines
    text_lines = text.split('\n')
    sorted_tops = sorted(lines_by_top.keys())
    result = []
    ti = 0
    for top in sorted_tops:
        if ti >= len(text_lines):
            break
        chs = sorted(lines_by_top[top], key=lambda c: c['x0'])
        char_preview = ''.join(c['text'] for c in chs[:8]).replace(' ', '')
        text_preview = text_lines[ti][:16].replace(' ', '')
        if char_preview and text_preview and char_preview[:5] in text_preview[:10]:
            if top > header_y_max or not RUNNING_HEADER_RE.match(text_lines[ti].strip()):
                result.append(text_lines[ti])
            ti += 1

    raw = '\n'.join(result)
    raw = _normalize_typography(raw)
    return raw.strip()


# ─── PDF Extraction & Caching ─────────────────────────────────────────────────

def extract_and_clean_pdf(pdf_path, config):
    """Extract text from every page using config-driven layout geometry.

    Returns (meta_dict, pages_dict) where pages_dict is keyed by PDF page
    number as a string, each value being {"left": "...", "right": "..."}.
    """
    import pdfplumber

    pdf_path = Path(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    layout = config['layout']
    gutter = layout['gutter_x']
    page_map = expand_page_map(layout['page_map'])

    pdf = pdfplumber.open(str(pdf_path))
    pages = {}

    for i, page in enumerate(pdf.pages, 1):
        page_type = page_map.get(i, 'spread')

        if page_type == 'single':
            col_text = _extract_column(page, layout, 'verso', indent_mode='normal')
            pages[str(i)] = {"left": col_text, "right": ""}

        elif page_type == 'recto_only':
            right = page.crop((gutter, 0, page.width, page.height))
            pages[str(i)] = {
                "left": "",
                "right": _extract_column(right, layout, 'recto'),
            }

        elif page_type == 'verso_only':
            left = page.crop((0, 0, gutter, page.height))
            pages[str(i)] = {
                "left": _extract_column(left, layout, 'verso'),
                "right": "",
            }

        elif page_type == 'toc':
            left = page.crop((0, 0, gutter, page.height))
            right = page.crop((gutter, 0, page.width, page.height))
            pages[str(i)] = {
                "left": _extract_raw(left, layout),
                "right": _extract_raw(right, layout),
            }

        elif page_type == 'spread_hanging':
            left = page.crop((0, 0, gutter, page.height))
            right = page.crop((gutter, 0, page.width, page.height))
            pages[str(i)] = {
                "left": _extract_column(left, layout, 'verso', indent_mode='hanging'),
                "right": _extract_column(right, layout, 'recto', indent_mode='hanging'),
            }

        else:  # 'spread' (default)
            left = page.crop((0, 0, gutter, page.height))
            right = page.crop((gutter, 0, page.width, page.height))
            pages[str(i)] = {
                "left": _extract_column(left, layout, 'verso'),
                "right": _extract_column(right, layout, 'recto'),
            }

    pdf.close()

    meta = {
        "source_pdf": pdf_path.name,
        "source_pdf_sha256": sha,
        "total_pages": len(pdf.pages),
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "extractor": "pdfplumber column-split + config-driven indent detection",
    }
    return meta, pages


def _sanitized_path(pdf_path, search_dirs):
    """Find <stem>.sanitized.json in search directories."""
    stem = Path(pdf_path).stem
    filename = f"{stem}.sanitized.json"
    for d in search_dirs:
        candidate = Path(d) / filename
        if candidate.exists():
            return candidate
    return None


def ensure_cleaned_text(config):
    """Return (meta, pages) from cache or fresh extraction.

    Search order: source_dir, OUTPUT_DIR.
    Validates SHA-256 hash before using cache.
    """
    pdf_path = Path(config['_pdf_path'])
    source_dir = Path(config.get('source_dir', '/mnt/project'))

    cached = _sanitized_path(pdf_path, [source_dir, OUTPUT_DIR])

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
            print(f"  ⚠ Cache hash mismatch — re-extracting")

    print(f"  Extracting text from {pdf_path.name}...")
    meta, pages = extract_and_clean_pdf(pdf_path, config)

    OUTPUT_DIR.mkdir(exist_ok=True)
    artifact_path = OUTPUT_DIR / f"{pdf_path.stem}.sanitized.json"
    with open(artifact_path, 'w', encoding='utf-8') as f:
        json.dump({"meta": meta, "pages": pages}, f, ensure_ascii=False)
    print(f"  💾 Saved → {artifact_path}")

    return meta, pages


# ─── Chapter Loading ──────────────────────────────────────────────────────────

def load_pdf_chapter(chapter, cleaned_pages):
    """Assemble chapter text from pre-cleaned page columns.

    Maps book page numbers to exact left/right columns:
        even book page → left column of PDF page (bp // 2) + 1
        odd book page  → right column of PDF page (bp // 2) + 1
    """
    parts = []
    for bp in range(chapter['book_page_start'], chapter['book_page_end'] + 1):
        pdf_page = (bp // 2) + 1
        column = 'left' if bp % 2 == 0 else 'right'
        page_data = cleaned_pages.get(str(pdf_page), {})
        col_text = page_data.get(column, '')
        if col_text:
            parts.append(col_text)
    return '\n\n'.join(parts)


def load_source_chapter(chapter, source_dir):
    """Load source Markdown text for a chapter.

    Supports source_section for files containing multiple H1 sections.
    """
    source_file = source_dir / chapter.get('source_file', '')
    if not source_file.exists():
        return None

    raw = source_file.read_text(encoding='utf-8')

    section = chapter.get('source_section')
    if section:
        pattern = re.compile(r'^#\s+' + re.escape(section) + r'\s*$', re.MULTILINE)
        m = pattern.search(raw)
        if m:
            start = m.start()
            next_h1 = re.search(r'^#\s+', raw[m.end():], re.MULTILINE)
            end = m.end() + next_h1.start() if next_h1 else len(raw)
            raw = raw[start:end]

    return clean_markdown_text(raw)


# ─── Validation ───────────────────────────────────────────────────────────────

def _get_full_page_text(cleaned_pages, pdf_page):
    """Concatenate left+right text for a PDF page."""
    page_data = cleaned_pages.get(str(pdf_page), {})
    return f"{page_data.get('left', '')}\n{page_data.get('right', '')}"


def validate_page_count(meta, config):
    """Check actual page count against chapter map. Returns warning strings."""
    warnings = []
    actual = meta['total_pages']

    max_configured = 0
    for ch in config['chapters']:
        max_configured = max(max_configured, ch['pdf_page_end'])

    if max_configured > actual:
        warnings.append(
            f"Chapter map references PDF page {max_configured} but the PDF "
            f"only has {actual} pages.")
    elif max_configured < actual:
        gap = actual - max_configured
        warnings.append(
            f"PDF has {actual} pages but chapter map covers to "
            f"page {max_configured} ({gap} unmapped page(s)).")

    return warnings


def verify_chapter_boundaries(chapters, cleaned_pages):
    """Check heading text appears at expected start pages.
    Returns list of (chapter_id, warning) tuples.
    """
    drift_warnings = []

    for ch in chapters:
        start_page = ch['pdf_page_start']
        text = _get_full_page_text(cleaned_pages, start_page)
        if not text.strip():
            drift_warnings.append((ch['id'],
                f"PDF page {start_page} has no text — expected '{ch['title']}'."))
            continue

        title = ch['title']
        bare_title = re.sub(r'^\d+\.\s*', '', title)
        candidates = [bare_title]
        if title.startswith('Part '):
            candidates.append(title.split(':')[0])
        section = ch.get('source_section')
        if section:
            candidates.append(section)

        text_lower = text.lower()
        found = any(c.lower() in text_lower for c in candidates)

        if not found:
            next_text = _get_full_page_text(cleaned_pages, start_page + 1)
            found = any(c.lower() in next_text.lower() for c in candidates)

        if not found:
            drift_warnings.append((ch['id'],
                f"'{bare_title}' not found on PDF page {start_page} "
                f"(or {start_page + 1}). Check page map."))

    return drift_warnings


# ─── Sentence Splitting ──────────────────────────────────────────────────────

def split_sentences(text):
    """Split text into sentences for comparison."""
    text = re.sub(r'\n+', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z"\(])', text)

    abbrevs = r'(?:Mr|Mrs|Ms|Dr|Prof|Inc|Ltd|Jr|Sr|vs|etc|e\.g|i\.e|al|Fig|Vol|No|pp|ed|Rev|St|Corp|Dept|Univ|approx|ca|cf|est)'
    merged = []
    buffer = ""
    for part in parts:
        if buffer:
            part = buffer + " " + part
            buffer = ""
        if re.search(abbrevs + r'\.\s*$', part):
            buffer = part
        else:
            merged.append(part.strip())
    if buffer:
        merged.append(buffer.strip())

    return [s for s in merged if len(s) > 5]


# ─── Diff Engine ──────────────────────────────────────────────────────────────

class DiffFinding:
    def __init__(self, category, severity, chapter_id, chapter_title,
                 pdf_page=None, description="", pdf_text="", source_text=""):
        self.category = category
        self.severity = severity
        self.chapter_id = chapter_id
        self.chapter_title = chapter_title
        self.pdf_page = pdf_page
        self.description = description
        self.pdf_text = pdf_text[:200] if pdf_text else ""
        self.source_text = source_text[:200] if source_text else ""


def _describe_sentence_diff(pdf_s, src_s):
    """Generate a concise word-level diff description."""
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
    return "; ".join(changes[:3]) if len(changes) <= 3 else f"{len(changes)} word-level differences found."


def compare_texts(pdf_text, source_text, chapter):
    """Compare PDF and source at sentence level."""
    findings = []
    pdf_sents = split_sentences(pdf_text)
    src_sents = split_sentences(source_text)

    if not pdf_sents or not src_sents:
        findings.append(DiffFinding('COMPARISON', 'WARNING',
            chapter['id'], chapter['title'],
            description="Insufficient text for comparison."))
        return findings

    matcher = difflib.SequenceMatcher(None, pdf_sents, src_sents)

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            continue
        if tag == 'replace':
            for idx in range(max(i2 - i1, j2 - j1)):
                pdf_s = pdf_sents[i1 + idx] if (i1 + idx) < i2 else ""
                src_s = src_sents[j1 + idx] if (j1 + idx) < j2 else ""
                if pdf_s and src_s:
                    ratio = difflib.SequenceMatcher(None, pdf_s.lower(), src_s.lower()).ratio()
                    if ratio > 0.85:
                        sev, cat = 'INFO', 'MINOR_CHANGE'
                    elif ratio > 0.5:
                        sev, cat = 'WARNING', 'TEXT_CHANGE'
                    else:
                        sev, cat = 'QUERY', 'MAJOR_CHANGE'
                    findings.append(DiffFinding(cat, sev,
                        chapter['id'], chapter['title'],
                        description=_describe_sentence_diff(pdf_s, src_s),
                        pdf_text=pdf_s, source_text=src_s))
        elif tag == 'insert':
            for j in range(j1, j2):
                findings.append(DiffFinding('DELETION', 'WARNING',
                    chapter['id'], chapter['title'],
                    description="Text in source not found in PDF.",
                    source_text=src_sents[j]))
        elif tag == 'delete':
            for i in range(i1, i2):
                findings.append(DiffFinding('ADDITION', 'WARNING',
                    chapter['id'], chapter['title'],
                    description="Text in PDF not found in source.",
                    pdf_text=pdf_sents[i]))

    return findings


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
        'pattern': r'(?<!/)(?<!\.)(?<![_=&])\.\.(?!\.)(?!/)(?![_=&])|,,|;;|::(?!//)|[!?]{2,}',
        'description': 'Doubled punctuation: "{match}"',
        'severity': 'ERROR',
        'category': 'TYPO',
        'exceptions': ['http', 'www', '.com', '.org', '://', 'dq=', '&', '._', '_T'],
    },
    {
        'id': 'UNCLOSED_PAREN',
        'pattern': r'\([^)]{200,}',
        'description': 'Very long unclosed parenthetical',
        'severity': 'WARNING',
        'category': 'FORMAT',
    },
    {
        'id': 'UNCLOSED_QUOTE',
        'pattern': r'"[^"]{500,}',
        'description': 'Very long unclosed quotation',
        'severity': 'WARNING',
        'category': 'FORMAT',
    },
    {
        'id': 'CAPITAL_AFTER_COMMA',
        'pattern': r',\s+(?!The |A |An |In |On |At |As |If |It |But |And |Or |For |So |No |Not |One |Some |This |That |These |Those |We |I |He |She |They |You |My |His |Her |Its |Our |Their |Dr |Mr |Mrs |Ms |Prof |Part |Chapter |Section |Figure |Table |According |However |Moreover |Furthermore |Instead |Although |Because |While |Where |When |Since |During |After |Before |Between |Through |Within |Without |About |Under |Over |Into |From |With |Against |Along |Among |Beyond |Toward |Until )[A-Z][a-z]{4,}(?!\s+[A-Z])',
        'description': 'Unexpected capital letter after comma',
        'severity': 'INFO',
        'category': 'FORMAT',
    },
    {
        'id': 'MISSING_SPACE_AFTER_PERIOD',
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
        'description': 'Spaces around em-dash (check house style)',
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
                       'PART', 'CONTENTS', 'THE', 'PREFACE', 'ORIGINAL',
                       'LAYING', 'FOUNDATION', 'CAPITAL', 'ATTENTION',
                       'SCARCE', 'ENHANCING', 'FREEDOM', 'TAKING', 'ACTION',
                       'REA', 'CON', 'PProgress'],
    },
    {
        'id': 'TENSE_SHIFT',
        'pattern': r'(?:we|I|they|he|she|it)\s+(?:was|were|had)\s+\w+.*?(?:we|I|they|he|she|it)\s+(?:is|are|has|have)\s+',
        'description': 'Possible tense shift',
        'severity': 'INFO',
        'category': 'TENSE',
    },
]


def proofread_text(text, chapter, source_label="PDF"):
    """Run proofreading rules against text."""
    findings = []

    for rule in PROOFREADING_RULES:
        pattern = rule['pattern']
        exceptions = rule.get('exceptions', [])

        for m in re.finditer(pattern, text, re.IGNORECASE if rule['id'] == 'TENSE_SHIFT' else 0):
            match_text = m.group(0)

            ctx_start = max(0, m.start() - 40)
            ctx_end = min(len(text), m.end() + 40)
            context = text[ctx_start:ctx_end].replace('\n', ' ')

            narrow_start = max(0, m.start() - 10)
            narrow_end = min(len(text), m.end() + 10)
            narrow_context = text[narrow_start:narrow_end].replace('\n', ' ')

            skip = False
            for exc in exceptions:
                if exc.lower() in match_text.lower() or exc.lower() in narrow_context.lower():
                    skip = True
                    break
            if skip:
                continue

            desc = rule['description'].replace('{match}', match_text[:50])
            findings.append(DiffFinding(
                rule['category'], rule['severity'],
                chapter['id'], chapter['title'],
                description=f"[{source_label}] {desc}",
                pdf_text=f"...{context}..." if source_label == "PDF" else "",
                source_text=f"...{context}..." if source_label == "Source" else "",
            ))

    return findings


# ─── Report Generator ────────────────────────────────────────────────────────

def generate_report(all_findings, config, source_coverage, output_path,
                    pdf_meta=None, drift_warnings=None):
    """Generate a Markdown report from all findings."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    drift_warnings = drift_warnings or []

    pdf_name = pdf_meta['source_pdf'] if pdf_meta else '?'
    total_pages = pdf_meta['total_pages'] if pdf_meta else '?'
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

    if drift_warnings:
        lines.append(f"**⚠ {len(drift_warnings)} validation warning(s)** — see below.")
        lines.append("")

    lines.extend(["---", ""])

    # Summary
    by_severity = defaultdict(int)
    by_category = defaultdict(int)
    for f in all_findings:
        by_severity[f.severity] += 1
        by_category[f.category] += 1

    lines.append("## Summary\n")
    lines.append("| Severity | Count |")
    lines.append("|----------|-------|")
    for sev in ['ERROR', 'WARNING', 'QUERY', 'INFO']:
        if by_severity[sev]:
            lines.append(f"| {sev} | {by_severity[sev]} |")
    lines.append("")

    lines.append("| Category | Count |")
    lines.append("|----------|-------|")
    for cat in sorted(by_category.keys()):
        lines.append(f"| {cat} | {by_category[cat]} |")
    lines.append("")

    # Validation warnings
    if drift_warnings:
        lines.append("## Validation Warnings\n")
        for i, w in enumerate(drift_warnings, 1):
            lines.append(f"{i}. ⚠ {w}")
        lines.append("")

    # Source coverage
    source_dir_path = Path(source_dir)
    lines.append("## Source Coverage\n")
    for ch in config['chapters']:
        sf = ch.get('source_file', '')
        source_path = source_dir_path / sf if sf else None
        exists = source_path and source_path.exists()
        status = "✅" if exists else "❌ MISSING"
        lines.append(f"- **{ch['title']}** (`{sf or '(none)'}`): {status}")
    lines.append("")

    # Findings by chapter
    lines.extend(["---", ""])
    lines.append("## Findings by Chapter\n")

    by_chapter = defaultdict(list)
    for f in all_findings:
        by_chapter[f.chapter_id].append(f)

    sev_order = {'ERROR': 0, 'WARNING': 1, 'QUERY': 2, 'INFO': 3}

    for ch in config['chapters']:
        ch_findings = by_chapter.get(ch['id'], [])
        if not ch_findings:
            continue

        lines.append(f"### {ch['title']}")
        lines.append(f"*PDF pages {ch['pdf_page_start']}–{ch['pdf_page_end']} "
                      f"(book pp. {ch['book_page_start']}–{ch['book_page_end']})*\n")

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

    # Missing source files
    missing_source = [ch for ch in config['chapters']
                      if ch.get('source_file')
                      and not (source_dir_path / ch['source_file']).exists()]
    if missing_source:
        lines.extend(["---", ""])
        lines.append("## Missing Source Files\n")
        for ch in missing_source:
            lines.append(f"- {ch['title']}: `{ch['source_file']}`")
        lines.append("")

    report_text = '\n'.join(lines)
    output_path.write_text(report_text, encoding='utf-8')
    return report_text


# ─── Main Pipeline ────────────────────────────────────────────────────────────

def run_pipeline(pdf_path=None, chapter_filter=None, do_proofread=False):
    """Execute the proofreading pipeline.

    Steps:
      1. Load config and ensure cleaned PDF text (cached or fresh).
      2. Validate page count and chapter boundaries.
      3. Run sentence-level diff comparison (PDF vs source).
      4. Optionally (--proofread) run rule-based proofreading on both.
      5. Generate report.
    """
    print("=" * 60)
    print("TWAC Proofreader Pipeline")
    print("=" * 60)

    if not pdf_path:
        print("ERROR: --pdf argument is required.")
        print("Usage: python3 pipeline.py --pdf=PATH [--chapter=ID] [--proofread]")
        sys.exit(1)

    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        print(f"ERROR: PDF not found: {pdf_path}")
        sys.exit(1)

    pdf_stem = pdf_path.stem
    print(f"\nPDF: {pdf_path.name}")

    # ── Load config ──

    config = load_config(pdf_path)
    source_dir = Path(config.get('source_dir', '/mnt/project'))
    config['_pdf_path'] = str(pdf_path)

    chapters = config['chapters']
    if chapter_filter:
        chapters = [ch for ch in chapters if ch['id'] == chapter_filter]
        if not chapters:
            print(f"ERROR: Chapter '{chapter_filter}' not found in config.")
            sys.exit(1)

    mode = "comparison + proofreading" if do_proofread else "comparison only"
    print(f"Chapters: {len(chapters)}, mode: {mode}")

    # ── Step 1: ensure cleaned PDF text ──

    meta, cleaned_pages = ensure_cleaned_text(config)

    # ── Step 2: validate ──

    all_drift_warnings = []

    for w in validate_page_count(meta, config):
        print(f"  ⚠ {w}")
        all_drift_warnings.append(w)

    for ch_id, w in verify_chapter_boundaries(chapters, cleaned_pages):
        print(f"  ⚠ [{ch_id}] {w}")
        all_drift_warnings.append(f"[{ch_id}] {w}")

    if not all_drift_warnings:
        print(f"  ✅ Chapter map validated — all {len(chapters)} boundaries confirmed.")

    # ── Step 3: comparison (always runs) ──

    all_findings = []
    source_available = 0
    source_total = len([ch for ch in chapters if ch.get('source_file')])

    for ch in chapters:
        print(f"\n  [{ch['id']}] {ch['title']} (PDF pp. {ch['pdf_page_start']}-{ch['pdf_page_end']})")

        pdf_text = load_pdf_chapter(ch, cleaned_pages)
        if not pdf_text or len(pdf_text) < 20:
            print(f"    ⚠ No/insufficient PDF text")
            continue
        print(f"    PDF: {len(pdf_text)} chars")

        source_text = load_source_chapter(ch, source_dir)
        if source_text and len(source_text) > 50:
            source_available += 1
            print(f"    Source: {len(source_text)} chars ({ch.get('source_file', '?')})")

            diff_findings = compare_texts(pdf_text, source_text, ch)
            all_findings.extend(diff_findings)
            if diff_findings:
                print(f"    Comparison: {len(diff_findings)} differences")
        else:
            if ch.get('source_file'):
                print(f"    ⚠ No source text for comparison")

    # ── Step 4: proofreading (only with --proofread) ──

    if do_proofread:
        print(f"\n  Running proofreading pass...")
        for ch in chapters:
            pdf_text = load_pdf_chapter(ch, cleaned_pages)
            if not pdf_text or len(pdf_text) < 20:
                continue

            pdf_findings = proofread_text(pdf_text, ch, "PDF")
            all_findings.extend(pdf_findings)

            source_text = load_source_chapter(ch, source_dir)
            if source_text and len(source_text) > 50:
                src_findings = proofread_text(source_text, ch, "Source")
                all_findings.extend(src_findings)

            total_ch = len(pdf_findings) + (len(src_findings) if source_text else 0)
            if total_ch:
                print(f"    [{ch['id']}] {total_ch} proofreading findings")

    # ── Generate report ──

    OUTPUT_DIR.mkdir(exist_ok=True)
    report_path = OUTPUT_DIR / f"{pdf_stem}.report.md"
    coverage = {'available': source_available, 'total': source_total}
    generate_report(all_findings, config, coverage, report_path,
                    pdf_meta=meta, drift_warnings=all_drift_warnings)

    total_count = len(all_findings)
    print(f"\n{'=' * 60}")
    print(f"COMPLETE: {total_count} findings")
    print(f"  Errors: {sum(1 for f in all_findings if f.severity == 'ERROR')}")
    print(f"  Warnings: {sum(1 for f in all_findings if f.severity == 'WARNING')}")
    print(f"  Queries: {sum(1 for f in all_findings if f.severity == 'QUERY')}")
    print(f"  Info: {sum(1 for f in all_findings if f.severity == 'INFO')}")
    print(f"  Validation warnings: {len(all_drift_warnings)}")
    print(f"  Source coverage: {source_available}/{source_total} chapters")
    if do_proofread:
        print(f"  Proofreading: enabled")
    print(f"\nReport: {report_path}")
    print("=" * 60)

    return all_findings


# ─── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    pdf_path = None
    chapter_filter = None
    do_proofread = False

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith('--pdf='):
            pdf_path = arg.split('=', 1)[1]
        elif arg == '--pdf' and i + 1 < len(args):
            i += 1
            pdf_path = args[i]
        elif arg.startswith('--chapter='):
            chapter_filter = arg.split('=', 1)[1]
        elif arg == '--chapter' and i + 1 < len(args):
            i += 1
            chapter_filter = args[i]
        elif arg == '--proofread':
            do_proofread = True
        i += 1

    run_pipeline(pdf_path=pdf_path, chapter_filter=chapter_filter,
                 do_proofread=do_proofread)