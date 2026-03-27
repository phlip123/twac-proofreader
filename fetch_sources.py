#!/usr/bin/env python3
"""
TWAC Source Fetcher
===================
Fetches chapter text from GitBook and saves to source_text/ directory.
Since this environment cannot make HTTP requests from bash, this script
generates the URLs needed for manual fetching via web_fetch tool calls.

For automated use, run with --check to see which chapters are missing.
"""

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "config.json"
SOURCE_DIR = BASE_DIR / "source_text"

def check_coverage():
    """Report which chapters have source text and which are missing."""
    config = json.loads(CONFIG_PATH.read_text())
    base_url = config['gitbook_base']

    print("TWAC Source Text Coverage Report")
    print("=" * 60)

    available = []
    missing = []

    for ch in config['chapters']:
        source_file = SOURCE_DIR / f"{ch['id']}.txt"
        if source_file.exists():
            size = source_file.stat().st_size
            available.append((ch, size))
            print(f"  ✅ {ch['id']:25s} ({size:>6,} bytes)")
        else:
            slug = ch.get('gitbook_slug', '')
            if slug:
                url = f"{base_url}/{slug}"
            else:
                url = base_url
            missing.append((ch, url))
            print(f"  ❌ {ch['id']:25s}  → {url}")

    print(f"\n{'=' * 60}")
    print(f"Available: {len(available)}/{len(config['chapters'])}")
    print(f"Missing:   {len(missing)}/{len(config['chapters'])}")

    if missing:
        print(f"\nTo fetch missing chapters, use web_fetch on these URLs:")
        for ch, url in missing:
            print(f"  web_fetch: {url}")
            print(f"    → save as: source_text/{ch['id']}.txt")

    return available, missing


def generate_fetch_commands():
    """Generate copy-pasteable web_fetch commands for missing chapters."""
    config = json.loads(CONFIG_PATH.read_text())
    base_url = config['gitbook_base']

    for ch in config['chapters']:
        source_file = SOURCE_DIR / f"{ch['id']}.txt"
        if source_file.exists():
            continue
        slug = ch.get('gitbook_slug', '')
        if not slug:
            continue
        url = f"{base_url}/{slug}"
        print(f'# {ch["title"]}')
        print(f'web_fetch url="{url}" → source_text/{ch["id"]}.txt')
        print()


if __name__ == '__main__':
    import sys
    SOURCE_DIR.mkdir(exist_ok=True)

    if '--commands' in sys.argv:
        generate_fetch_commands()
    else:
        check_coverage()
