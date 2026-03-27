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

# ─── Text Cleaning ───────────────────────────────────────────────────────────

RUNNING_HEADER_PATTERNS = [
    # Verso (left/even): "NN | THE WORLD AFTER CAPITAL"
    r'^\d{1,3}\s*\|?\s*THE WORLD AFTER CAPITAL\b',
    # Recto (right/odd): "CHAPTER TITLE | NN"
    r'^[A-Z][A-Z\s:]+\|\s*\d{1,3}\s*$',
    # Standalone page numbers at start of extracted text
    r'^\s*\d{1,3}\s*$',
    # Combined header line from spread extraction (e.g. "12 THE WORLD AFTER CAPITAL INTRODUCTION 13")
    r'^\d{1,3}\s+THE WORLD AFTER CAPITAL\b.*',
    # Combined form without leading number (e.g. "THE WORLD AFTER CAPITAL INTRODUCTION")
    r'^THE WORLD AFTER CAPITAL\s+[A-Z]',
    # Chapter title headers in ALL CAPS (recto headers without page number)
    r'^(?:PREFACE|ORIGINAL PREFACE|INTRODUCTION|DIGITAL TECH\s*NO\s*LOGY|KNOWLEDGE|OPTIMISM|CHOICES|HUMANISM|SCARCITY|HISTORY|PLAN OF ATTACK|NEEDS|POPULATION|CAPITAL|ATTENTION|MISALLOCATION|TRAPPED|LIMITS OF CAPITALISM|POWER OF KNOWLEDGE|ECONOMIC FREEDOM|INFORMATIONAL FREEDOM|PSYCHOLOGICAL FREEDOM|GROWING MINDFULNESS|FIGHTING THE CLIMATE CRISIS|DEFENDING DEMOCRACY|FOSTERING DECENTRALIZATION|IMPROVING LEARNING|PROMOTING AND LIVING HUMANISM|CONCLUSION|ACKNOWLEDGMENTS|APPENDIX|REFERENCES)\s*\|?\s*\d{0,3}\s*$',
]

def clean_pdf_text(raw_text, chapter_title=""):
    """Clean extracted PDF text: remove headers, rejoin hyphens, normalize."""
    lines = raw_text.split('\n')
    cleaned = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            cleaned.append('')
            continue

        # Remove running headers
        is_header = False
        for pat in RUNNING_HEADER_PATTERNS:
            if re.match(pat, stripped):
                is_header = True
                break

        # Also remove lines that are just page numbers
        if re.match(r'^\d{1,3}$', stripped):
            is_header = True

        # Remove lines that look like "NN CHAPTER_TITLE NN" (spread headers)
        if re.match(r'^\d{1,3}\s+[A-Z]{2,}.*\d{1,3}$', stripped):
            is_header = True

        if not is_header:
            cleaned.append(stripped)

    text = '\n'.join(cleaned)

    # Rejoin hyphenated line breaks (e.g., "cap-\nital" → "capital")
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)

    # Rejoin hyphenated words split with spaces (e.g., "per - son" → "person")
    text = re.sub(r'(\w)\s*-\s*\n\s*(\w)', r'\1\2', text)
    text = re.sub(r'(\w[a-z])\s+-\s+([a-z]\w)', r'\1\2', text)

    # Rejoin soft hyphens from PDF
    text = re.sub(r'(\w)\xad\s*(\w)', r'\1\2', text)

    # Rejoin InDesign discretionary hyphens (shy hyphens)
    text = re.sub(r'(\w)\u00ad\s*(\w)', r'\1\2', text)

    # Normalize whitespace
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)

    # Normalize quotes and dashes
    text = text.replace('\u2018', "'").replace('\u2019', "'")
    text = text.replace('\u201c', '"').replace('\u201d', '"')
    text = text.replace('\u2013', '-').replace('\u2014', '—')
    text = text.replace('\u00a0', ' ')  # non-breaking space

    return text.strip()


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
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = text.replace('\u2018', "'").replace('\u2019', "'")
    text = text.replace('\u201c', '"').replace('\u201d', '"')
    text = text.replace('\u2013', '-').replace('\u2014', '—')
    text = text.replace('\u00a0', ' ')

    return text.strip()


# ─── PDF Extraction & Caching ─────────────────────────────────────────────────

def sanitized_json_path(pdf_path, search_dirs):
    """Derive the sanitized-JSON filename from the PDF name and find it.

    For 'TWAC-2025_Auflage-2_110326.pdf' the expected artifact is
    'TWAC-2025_Auflage-2_110326-sanitized.json'.

    Searches each directory in search_dirs in order and returns the first
    match, or None if not found anywhere.
    """
    stem = Path(pdf_path).stem  # e.g. "TWAC-2025_Auflage-2_110326"
    filename = f"{stem}-sanitized.json"
    for d in search_dirs:
        candidate = Path(d) / filename
        if candidate.exists():
            return candidate
    return None


def extract_and_clean_pdf(pdf_path):
    """Extract text from every page of the PDF and clean it.

    Returns (meta_dict, pages_dict) where pages_dict is keyed by
    page number as a string, each value being {"cleaned": "..."}.
    """
    from pypdf import PdfReader

    pdf_path = Path(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    reader = PdfReader(str(pdf_path))

    pages = {}
    for i, page in enumerate(reader.pages, 1):
        raw = page.extract_text() or ""
        pages[str(i)] = {"cleaned": clean_pdf_text(raw)}

    meta = {
        "source_pdf": pdf_path.name,
        "source_pdf_sha256": sha,
        "total_pages": len(reader.pages),
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "extractor": "pypdf + clean_pdf_text",
    }
    return meta, pages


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
    meta, pages = extract_and_clean_pdf(pdf_path)

    # Save artifact
    OUTPUT_DIR.mkdir(exist_ok=True)
    stem = pdf_path.stem
    artifact_path = OUTPUT_DIR / f"{stem}-sanitized.json"
    with open(artifact_path, 'w', encoding='utf-8') as f:
        json.dump({"meta": meta, "pages": pages}, f, ensure_ascii=False)
    print(f"  💾 Saved cleaned text → {artifact_path}")
    print(f"     Add this file to the project to skip extraction next time.")

    return meta, pages


def load_pdf_chapter(chapter, cleaned_pages):
    """Assemble chapter text from pre-cleaned page dict."""
    parts = []
    for p in range(chapter['pdf_page_start'], chapter['pdf_page_end'] + 1):
        page_text = cleaned_pages.get(str(p), {}).get('cleaned', '')
        if page_text:
            parts.append(page_text)
    return '\n'.join(parts)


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


def verify_chapter_boundaries(chapters, cleaned_pages):
    """Check whether each chapter's heading text appears near its expected
    start page. Returns a list of (chapter_id, warning_string) tuples.

    This catches pagination drift when a new proof round adds or removes
    pages, shifting chapter boundaries relative to the config.
    """
    drift_warnings = []

    for ch in chapters:
        start_page = str(ch['pdf_page_start'])
        text = cleaned_pages.get(start_page, {}).get('cleaned', '')
        if not text:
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
            # Also check the next page (heading might land on the recto
            # side of the spread when start_page is the verso)
            next_page = str(int(start_page) + 1)
            next_text = cleaned_pages.get(next_page, {}).get('cleaned', '')
            found = any(c.lower() in next_text.lower() for c in candidates)

        if not found:
            drift_warnings.append((
                ch['id'],
                f"'{bare_title}' not found on PDF page {start_page} "
                f"(or {int(start_page)+1}). Chapter boundary may have "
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
        pdf_text = load_pdf_chapter(ch, cleaned_pages)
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


if __name__ == '__main__':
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

    run_pipeline(pdf_path=pdf_path, chapter_filter=chapter_filter,
                 proofread_only=proofread_only)
