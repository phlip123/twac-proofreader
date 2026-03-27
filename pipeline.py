#!/usr/bin/env python3
"""
TWAC Proofreader Pipeline
=========================
Automated comparison of preprint PDF against GitBook source text,
plus standalone proofreading checks on both variants.

Usage:
    python3 pipeline.py [--chapter CHAPTER_ID] [--proofread-only]
"""

import json
import os
import re
import sys
import difflib
from pathlib import Path
from datetime import datetime
from collections import defaultdict

# ─── Configuration ────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
PDF_TEXT_DIR = BASE_DIR / "pdf_text"
SOURCE_TEXT_DIR = BASE_DIR / "source_text"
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


def clean_source_text(raw_text):
    """Clean GitBook/markdown source text for comparison."""
    # Remove GitBook chrome (navigation, logos, etc.)
    # Find the main content - usually after the last navigation block
    # Strategy: look for the main heading pattern and take everything after nav

    # Remove image markdown/HTML
    text = re.sub(r'!\[.*?\]\(.*?\)', '', raw_text)
    text = re.sub(r'<img[^>]*>', '', text)

    # Remove GitBook-specific artifacts
    text = re.sub(r'bars\[!\[Logo\].*?(?=\n#|\n\*\*|\nSince|\nAs a|\nHumanity)', '', text, flags=re.DOTALL)
    text = re.sub(r'search\s*circle-xmark.*?(?=\n#|\n\*\*|\nSince|\nAs a|\nHumanity)', '', text, flags=re.DOTALL)
    text = re.sub(r'`⌘Ctrl``k`', '', text)
    text = re.sub(r'chevron-(?:right|up|down)', '', text)
    text = re.sub(r'xmark', '', text)
    text = re.sub(r'block-quote.*?copyCopy', '', text, flags=re.DOTALL)
    text = re.sub(r'circle-xmark', '', text)

    # Remove navigation sidebars (lines with [Part X:...] links)
    lines = text.split('\n')
    content_lines = []
    in_nav = False
    for line in lines:
        stripped = line.strip()
        # Skip navigation-style links
        if re.match(r'\*\s*\[', stripped) and ('](/worldaftercapital' in stripped or '](https://worldaftercapital' in stripped):
            in_nav = True
            continue
        if in_nav and (stripped.startswith('+') or stripped.startswith('-') or stripped == ''):
            continue
        if in_nav and not stripped.startswith('*'):
            in_nav = False
        if not in_nav:
            content_lines.append(line)

    text = '\n'.join(content_lines)

    # Remove markdown headers markup but keep text
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)

    # Remove markdown link syntax, keep text
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)

    # Remove emphasis markers
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'\1', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'\*(.+?)\*', r'\1', text)

    # Remove GitBook page footer
    text = re.sub(r'Last updated.*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'gitbookPowered by GitBook', '', text)
    text = re.sub(r'Powered [Bb]y GitBook', '', text)
    text = re.sub(r'Export as PDF', '', text)
    text = re.sub(r'On this page', '', text)
    text = re.sub(r'Previous.*?Next.*?$', '', text, flags=re.MULTILINE)
    text = re.sub(r'hashtag', '', text)

    # Normalize whitespace and typography
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = text.replace('\u2018', "'").replace('\u2019', "'")
    text = text.replace('\u201c', '"').replace('\u201d', '"')
    text = text.replace('\u2013', '-').replace('\u2014', '—')
    text = text.replace('\u00a0', ' ')

    return text.strip()


# ─── Text Extraction ─────────────────────────────────────────────────────────

def load_pdf_chapter(chapter, pdf_text_dir):
    """Load and concatenate PDF text for a chapter's page range."""
    texts = []
    for p in range(chapter['pdf_page_start'], chapter['pdf_page_end'] + 1):
        page_file = pdf_text_dir / f"page_{p:03d}.txt"
        if page_file.exists():
            texts.append(page_file.read_text(encoding='utf-8'))
        else:
            texts.append(f"[MISSING PAGE {p}]")
    raw = '\n'.join(texts)
    return clean_pdf_text(raw, chapter.get('title', ''))


def load_source_chapter(chapter, source_text_dir):
    """Load source text for a chapter."""
    source_file = source_text_dir / f"{chapter['id']}.txt"
    if not source_file.exists():
        return None
    raw = source_file.read_text(encoding='utf-8')
    return clean_source_text(raw)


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
                    known_issues=None):
    """Generate a Markdown report from all findings."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    known_issues = known_issues or []

    lines = [
        f"# TWAC Proofreader Report",
        f"",
        f"**Generated:** {now}",
        f"**PDF:** `{config['pdf_path']}`",
        f"**Source:** {config['gitbook_base']}",
        f"**Total PDF pages:** {config['total_pdf_pages']}",
        f"**Chapters configured:** {len(config['chapters'])}",
        f"**Source files available:** {source_coverage['available']}/{source_coverage['total']}",
        f"",
        f"---",
        f"",
    ]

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

    # Source coverage
    lines.append("## Source Coverage\n")
    for ch in config['chapters']:
        source_file = SOURCE_TEXT_DIR / f"{ch['id']}.txt"
        status = "✅" if source_file.exists() else "❌ MISSING"
        lines.append(f"- **{ch['title']}** ({ch['gitbook_slug'] or 'preface'}): {status}")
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
                      if not (SOURCE_TEXT_DIR / f"{ch['id']}.txt").exists()
                      and ch['gitbook_slug']]
    if missing_source:
        lines.append("---\n")
        lines.append("## Missing Source Files\n")
        lines.append("The following chapters could not be compared because source text was not fetched:\n")
        for ch in missing_source:
            url = f"{config['gitbook_base']}/{ch['gitbook_slug']}"
            lines.append(f"- {ch['title']}: `{url}`")
        lines.append("")

    report_text = '\n'.join(lines)
    output_path.write_text(report_text, encoding='utf-8')
    return report_text


# ─── Main Pipeline ────────────────────────────────────────────────────────────

def run_pipeline(chapter_filter=None, proofread_only=False):
    """Execute the full proofreading pipeline."""
    print("=" * 60)
    print("TWAC Proofreader Pipeline")
    print("=" * 60)

    # Load config
    config = json.loads(CONFIG_PATH.read_text())
    chapters = config['chapters']
    if chapter_filter:
        chapters = [ch for ch in chapters if ch['id'] == chapter_filter]
        if not chapters:
            print(f"ERROR: Chapter '{chapter_filter}' not found in config.")
            sys.exit(1)

    print(f"\nProcessing {len(chapters)} chapters...")

    all_findings = []
    source_available = 0
    source_total = len([ch for ch in chapters if ch['gitbook_slug']])

    for ch in chapters:
        print(f"\n  [{ch['id']}] {ch['title']} (PDF pp. {ch['pdf_page_start']}-{ch['pdf_page_end']})")

        # 1. Load PDF text
        pdf_text = load_pdf_chapter(ch, PDF_TEXT_DIR)
        if not pdf_text or len(pdf_text) < 20:
            print(f"    ⚠ No/insufficient PDF text extracted")
            continue
        print(f"    PDF text: {len(pdf_text)} chars")

        # 2. Run proofreading on PDF text
        proof_findings = proofread_text(pdf_text, ch, "PDF")
        all_findings.extend(proof_findings)
        if proof_findings:
            print(f"    Proofreading (PDF): {len(proof_findings)} findings")

        # 3. Load source text and compare
        if not proofread_only:
            source_text = load_source_chapter(ch, SOURCE_TEXT_DIR)
            if source_text and len(source_text) > 50:
                source_available += 1
                print(f"    Source text: {len(source_text)} chars")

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
                if ch['gitbook_slug']:
                    print(f"    ⚠ No source text available for comparison")

    # Generate report
    OUTPUT_DIR.mkdir(exist_ok=True)
    report_path = OUTPUT_DIR / "proofreading_report.md"
    coverage = {'available': source_available, 'total': source_total}
    report = generate_report(all_findings, config, coverage, report_path,
                             known_issues=KNOWN_ISSUES)

    total_count = len(all_findings) + len(KNOWN_ISSUES)
    print(f"\n{'=' * 60}")
    print(f"COMPLETE: {total_count} total findings")
    print(f"  Errors: {sum(1 for f in all_findings if f.severity == 'ERROR')}")
    print(f"  Warnings: {sum(1 for f in all_findings if f.severity == 'WARNING')}")
    print(f"  Queries: {sum(1 for f in all_findings if f.severity == 'QUERY')}")
    print(f"  Info: {sum(1 for f in all_findings if f.severity == 'INFO')}")
    print(f"  Previously identified: {len(KNOWN_ISSUES)}")
    print(f"  Source coverage: {source_available}/{source_total} chapters")
    print(f"\nReport: {report_path}")
    print("=" * 60)

    return all_findings


if __name__ == '__main__':
    chapter_filter = None
    proofread_only = False

    for arg in sys.argv[1:]:
        if arg == '--proofread-only':
            proofread_only = True
        elif arg.startswith('--chapter='):
            chapter_filter = arg.split('=', 1)[1]

    run_pipeline(chapter_filter, proofread_only)
