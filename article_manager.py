#!/usr/bin/env python3
"""
Article Manager - Guest Posting Content Generation System

Usage:
    python article_manager.py --month April --year 2026
    python article_manager.py --month June --year 2026 --client "Rocky Rinker"
    python article_manager.py --month June --year 2026 --force
    python article_manager.py --month June --year 2026 --sync
    python article_manager.py --month June --year 2026 --dry-run
"""

import argparse
import csv
import os
import re
import sys
from pathlib import Path
from datetime import datetime

try:
    import anthropic
except ImportError:
    print("ERROR: anthropic package not installed. Run: pip install anthropic")
    sys.exit(1)

ARTICLES_DIR = Path("articles")
DATA_DIR = Path("data")
ALLOCATION_CSV = DATA_DIR / "allocation.csv"
KEYWORDS_CSV = DATA_DIR / "keywords.csv"

MODEL = "claude-opus-4-8"

SYSTEM_PROMPT = """You are a professional content writer producing guest posting articles for client brands.

FORBIDDEN PUNCTUATION — never use any of these anywhere in the article body:
- Em dashes (—)
- Hyphens (-) anywhere in the text, even in compound words. Write "well known" not "well-known".
- Colons (:) anywhere in body text
- Semicolons (;) anywhere in body text

VOICE AND TONE:
- Active voice only. No passive constructions.
- Address the reader directly as "you"
- Confident, direct, and conversational
- Specific, practical, and grounded
- No fluff, no filler, no padding
- No clichés or overused phrases
- No exaggerated claims or guarantees
- No scare tactics

LENGTH: Every article must reach at least 700 words. Count carefully before finishing.

PARAGRAPH RULES:
- Every paragraph must be between 3 and 6 lines long
- Paragraphs must flow naturally into each other
- No forced or artificially short paragraph breaks

FORMATTING:
- Bold the article title using **Title Here**
- Bold every subheading using **Subheading Here**
- Do NOT bold, italicize, or underline any text inside paragraph bodies
- Hyperlinks use markdown format: [anchor text](URL)

KEYWORD RULES (critical):
- Each keyword appears EXACTLY ONCE in the entire article — no more, no less
- Keywords must appear in the exact sequential order given
- Each keyword is used as a hyperlink in the format [keyword](URL)
- Never rephrase, abbreviate, or alter a keyword

ARTICLE STRUCTURE (follow exactly):
1. **Bold Article Title**
2. [Stock Image Placeholder]
3. Introduction paragraph — contains ONLY the first keyword as a hyperlink. No other keywords appear here.
4. Body — each middle keyword (all except the first and last) gets its own bold subheading section. The keyword appears as a hyperlink in the FIRST paragraph under that subheading only. Write 2 to 3 solid paragraphs per subheading section.
5. Final paragraph — contains ONLY the last keyword as a hyperlink. No other keywords appear here.

CONTENT STANDARDS:
- Explain what to expect, what to watch for, and what to do
- Use ranges and contributing factors rather than absolutes
- Write for real people first, search engines second
- Keep all content accurate and brand safe"""


def load_keywords():
    if not KEYWORDS_CSV.exists():
        print(f"ERROR: Keywords file not found at {KEYWORDS_CSV}")
        sys.exit(1)
    keywords = {}
    with open(KEYWORDS_CSV, newline='', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            client = row['Client'].strip()
            keyword = row['Keyword'].strip()
            url = row['URL'].strip()
            if not client or not keyword:
                continue
            keywords.setdefault(client, []).append({'keyword': keyword, 'url': url})
    return keywords


def load_allocation(month, year):
    if not ALLOCATION_CSV.exists():
        print(f"ERROR: Allocation file not found at {ALLOCATION_CSV}")
        sys.exit(1)
    allocation = []
    with open(ALLOCATION_CSV, newline='', encoding='utf-8') as f:
        for row in csv.DictReader(f):
            if (row['Month'].strip().lower() == month.lower()
                    and str(row['Year']).strip() == str(year)):
                allocation.append({
                    'client': row['Client'].strip(),
                    'writer': row['Writer'].strip(),
                    'count': int(row['Count'].strip()),
                })
    return allocation


def find_client_keywords(client_name, keywords_db):
    name = client_name.lower().strip()
    for db_client, kws in keywords_db.items():
        if db_client.lower().strip() == name:
            return kws
    for db_client, kws in keywords_db.items():
        if name in db_client.lower() or db_client.lower() in name:
            return kws
    return None


def safe_client_name(client):
    return re.sub(r'[^\w\s]', '', client).strip().replace(' ', '_')


def article_path(client, year, month, num):
    folder = ARTICLES_DIR / safe_client_name(client) / str(year) / month
    filename = f"{client} {month} Article {num}.txt"
    return folder / filename


def structure_description(n):
    if n == 2:
        return (
            "2 keywords total:\n"
            "  Keyword 1 in the introduction paragraph\n"
            "  Keyword 2 in the final paragraph"
        )
    mid = "\n".join(
        f"  Keyword {i} under its own bold subheading (first paragraph of that section only)"
        for i in range(2, n)
    )
    return (
        f"{n} keywords total:\n"
        f"  Keyword 1 in the introduction paragraph\n"
        f"{mid}\n"
        f"  Keyword {n} in the final paragraph"
    )


def validate(content, keywords):
    errors = []
    word_count = len(content.split())
    if word_count < 700:
        errors.append(f"Word count {word_count} is below the 700 minimum")
    for char, label in [('—', 'em dash'), (';', 'semicolon'), (':', 'colon')]:
        if char in content:
            errors.append(f"Forbidden punctuation found: {label} ({char!r})")
    body = re.sub(r'\[.*?\]\(.*?\)', 'LINK', content)
    if '-' in body:
        errors.append("Forbidden punctuation found: hyphen (-) in non-URL text")
    for kw_data in keywords:
        kw = kw_data['keyword']
        count = content.lower().count(kw.lower())
        if count == 0:
            errors.append(f"Missing keyword: '{kw}'")
        elif count > 1:
            errors.append(f"Keyword appears {count}x (must be exactly once): '{kw}'")
    return errors


def generate_article(client, keywords, article_num, claude):
    kw_lines = "\n".join(
        f"  Keyword {i}: {kw['keyword']}  ->  {kw['url']}"
        for i, kw in enumerate(keywords, 1)
    )
    structure = structure_description(len(keywords))

    prompt = f"""Write a guest posting article for the client: {client}

Article number: {article_num} — choose a unique topic that fits this client naturally and that differs from other articles in the series.

Keywords to use (each exactly once, in order, as a hyperlink):
{kw_lines}

Placement structure:
{structure}

Write the full article now. Start with the bold title. Remember: zero hyphens, colons, semicolons, or em dashes anywhere in the body. Reach at least 700 words."""

    response = claude.messages.create(
        model=MODEL,
        max_tokens=2500,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text


def main():
    parser = argparse.ArgumentParser(
        description="Article Manager: Generate monthly guest posting articles via Claude API"
    )
    parser.add_argument('--month', required=True, help='Target month name (e.g. April, June)')
    parser.add_argument('--year', required=True, type=int, help='Target year (e.g. 2026)')
    parser.add_argument('--client', help='Limit generation to one specific client')
    parser.add_argument('--force', action='store_true', help='Overwrite existing article files')
    parser.add_argument('--sync', action='store_true', help='Show sync summary for Google Drive upload')
    parser.add_argument('--dry-run', action='store_true', help='Preview allocation without generating files')
    args = parser.parse_args()

    print(f"\nArticle Manager")
    print(f"System date  : {datetime.now().strftime('%B %d, %Y')}")
    print(f"Target month : {args.month} {args.year}")
    print("-" * 60)

    keywords_db = load_keywords()
    allocation = load_allocation(args.month, args.year)

    if not allocation:
        print(f"\nERROR: No allocation found for {args.month} {args.year}")
        print(f"Verify entries in {ALLOCATION_CSV}")
        sys.exit(1)

    if args.client:
        allocation = [a for a in allocation if a['client'].lower() == args.client.lower()]
        if not allocation:
            print(f"\nERROR: '{args.client}' has no allocation for {args.month} {args.year}")
            sys.exit(1)

    total = sum(a['count'] for a in allocation)
    print(f"\nAllocation for {args.month} {args.year}:")
    for entry in allocation:
        kws = find_client_keywords(entry['client'], keywords_db)
        kw_info = f"{len(kws)} keywords" if kws else "NO KEYWORDS FOUND"
        print(f"  {entry['client']}: {entry['count']} article(s)  |  {kw_info}  |  Writer: {entry['writer']}")
    print(f"  TOTAL: {total} articles\n")

    if args.dry_run:
        print("Dry run complete. No files written.")
        return

    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY environment variable is not set.")
        print("       Export it with: export ANTHROPIC_API_KEY=your_key_here")
        sys.exit(1)

    claude = anthropic.Anthropic(api_key=api_key)
    generated, skipped, failed = [], [], []

    # Group allocation by client so article numbering is sequential
    # across multiple writer rows for the same client.
    from collections import defaultdict
    client_counts = defaultdict(int)
    for entry in allocation:
        client_counts[entry['client']] += entry['count']

    # Track the next article number to assign per client
    client_next_num = {}

    for entry in allocation:
        client = entry['client']
        count = entry['count']

        kws = find_client_keywords(client, keywords_db)
        if not kws:
            print(f"\nSKIP {client}: no keywords found in {KEYWORDS_CSV}")
            skipped.append(client)
            continue

        print(f"\n{'=' * 60}")
        print(f"Client  : {client}")
        print(f"Articles: {count} (this batch)  |  Total for month: {client_counts[client]}")
        print(f"Keywords: {[k['keyword'] for k in kws]}")

        # Initialize start number for this client if not yet set
        if client not in client_next_num:
            # Find the highest existing article number to continue from
            folder = ARTICLES_DIR / safe_client_name(client) / str(args.year) / args.month
            existing = 0
            if folder.exists():
                for f in folder.iterdir():
                    m = re.search(r'Article (\d+)', f.name)
                    if m:
                        existing = max(existing, int(m.group(1)))
            client_next_num[client] = existing + 1

        for _ in range(count):
            num = client_next_num[client]
            client_next_num[client] += 1
            path = article_path(client, args.year, args.month, num)

            if path.exists() and not args.force:
                print(f"  [{num}/{count}] SKIP (exists) : {path.name}")
                skipped.append(str(path))
                continue

            print(f"  [{num}/{count}] Generating   : {client} {args.month} Article {num} ...", end='', flush=True)

            try:
                content = generate_article(client, kws, num, claude)
                if not content:
                    print(" EMPTY RESPONSE")
                    failed.append(str(path))
                    continue

                errors = validate(content, kws)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding='utf-8')

                words = len(content.split())
                status = f" DONE ({words} words)"
                if errors:
                    status += f" [{len(errors)} warning(s)]"
                print(status)
                for err in errors:
                    print(f"      WARNING: {err}")

                generated.append(str(path))

            except Exception as exc:
                print(f" ERROR: {exc}")
                failed.append(str(path))

    print(f"\n{'=' * 60}")
    print(f"Results  Generated: {len(generated)}  |  Skipped: {len(skipped)}  |  Failed: {len(failed)}")

    if failed:
        print("\nFailed:")
        for item in failed:
            print(f"  {item}")

    if args.sync:
        print(f"\nGoogle Drive sync summary")
        print(f"Upload folder structure: articles/{{Client}}/{{Year}}/{{Month}}/{{filename}}")
        if generated:
            print(f"\nFiles ready to upload ({len(generated)}):")
            for item in generated:
                print(f"  {item}")
        else:
            print("No new files to upload.")


if __name__ == '__main__':
    main()
