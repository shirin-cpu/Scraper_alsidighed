"""
_common.py — Shared parsing helpers used by all site-specific downloaders.

All site parsers (dr.py, tv2.py, …) import from here so that the core
logic lives in one place.  Each site file only needs to define:

  SITE              str        e.g. "dr", "tv2"
  HEADLINE_SELECTORS list[str]  CSS selectors tried in order
  INGRESS_SELECTORS  list[str]
  BODY_SELECTORS     list[str]
  AUTHOR_SELECTORS   list[str]
  section_from_url(url) -> str

… and then call build_article(html, url, site, ...) to get the standard dict.
"""

import hashlib
import json
import re
from datetime import datetime
from urllib.parse import urlparse

from bs4 import BeautifulSoup


# ---------------------------------------------------------------------------
# Identifier
# ---------------------------------------------------------------------------

def article_id(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# JSON-LD extraction  (primary method — works on all modern Danish news sites)
# ---------------------------------------------------------------------------

_ARTICLE_TYPES = {"NewsArticle", "Article", "ReportageNewsArticle"}


def extract_json_ld(soup: BeautifulSoup) -> dict:
    """Return the first NewsArticle-type JSON-LD block, or {}."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                for item in data:
                    if item.get("@type") in _ARTICLE_TYPES:
                        return item
            elif data.get("@type") in _ARTICLE_TYPES:
                return data
        except (json.JSONDecodeError, AttributeError):
            continue
    return {}


def authors_from_ld(ld: dict) -> list:
    """Extract author name(s) from JSON-LD — handles str, dict, or list."""
    raw = ld.get("author", [])
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, dict):
        return [raw.get("name", "")]
    if isinstance(raw, list):
        names = []
        for a in raw:
            if isinstance(a, str):
                names.append(a)
            elif isinstance(a, dict):
                names.append(a.get("name", ""))
        return [n for n in names if n]
    return []


# ---------------------------------------------------------------------------
# DOM fallback helpers
# ---------------------------------------------------------------------------

def first_text(soup: BeautifulSoup, selectors: list) -> str:
    """Return text of first element matched by any selector, or ''."""
    for sel in selectors:
        el = soup.select_one(sel)
        if el:
            return clean_text(el.get_text())
    return ""


def extract_paragraphs(soup: BeautifulSoup, body_selectors: list) -> list:
    """
    Return article body as a list of paragraph strings.
    Tries each body selector; falls back to all <p> tags on the page.
    Skips very short strings (captions, labels).
    """
    for sel in body_selectors:
        container = soup.select_one(sel)
        if container:
            paras = [clean_text(p.get_text()) for p in container.find_all("p")]
            paras = [p for p in paras if len(p) > 30]
            if paras:
                return paras
    # Last resort
    return [clean_text(p.get_text()) for p in soup.find_all("p") if len(p.get_text()) > 30]


# ---------------------------------------------------------------------------
# Main builder — called by every site module
# ---------------------------------------------------------------------------

def build_article(
    html: str,
    url: str,
    site: str,
    section_from_url,           # callable(url) -> str
    headline_selectors: list,
    ingress_selectors: list,
    body_selectors: list,
    author_selectors: list,
) -> dict:
    """
    Parse HTML into the shared article schema.
    Returns a dict ready to be written as a JSON Lines row.
    """
    soup = BeautifulSoup(html, "html.parser")
    ld   = extract_json_ld(soup)

    headline = ld.get("headline") or first_text(soup, headline_selectors)

    published_at = ld.get("datePublished", "")
    updated_at   = ld.get("dateModified", "")

    authors = authors_from_ld(ld)
    if not authors:
        raw = first_text(soup, author_selectors)
        if raw:
            authors = [raw]

    ingress = ld.get("description") or first_text(soup, ingress_selectors)

    paragraphs = extract_paragraphs(soup, body_selectors)
    text_clean = "\n\n".join(paragraphs)

    return {
        "article_id":   article_id(url),
        "source":       site,
        "url":          url,
        "headline":     clean_text(headline or ""),
        "published_at": published_at,
        "updated_at":   updated_at,
        "authors":      authors,
        "section":      section_from_url(url),
        "ingress":      clean_text(ingress or ""),
        "paragraphs":   paragraphs,
        "text_clean":   text_clean,
        "parsed_at":    datetime.utcnow().isoformat(),
    }


# ---------------------------------------------------------------------------
# Shared CLI runner — each site calls this from its __main__ block
# ---------------------------------------------------------------------------

import argparse
import json as _json
from pathlib import Path
from ._fetch import RateLimitedFetcher, article_id as _aid


def run_downloader(site: str, parse_fn, default_out: str = "data/articles.jsonl"):
    """
    Generic CLI for a site downloader.

    Usage:
        python -m downloaders.<site> --url <url>
        python -m downloaders.<site> --from-file data/urls_<site>.txt
        python -m downloaders.<site> --from-file data/urls_<site>.txt --out data/articles.jsonl
    """
    parser = argparse.ArgumentParser(description=f"Download and parse {site} articles to JSON Lines")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--url",       help="Single article URL to fetch and parse")
    group.add_argument("--from-file", dest="from_file",
                       help="Text file with one article URL per line")
    parser.add_argument("--out",      default=default_out,
                        help=f"Output .jsonl file (default: {default_out})")
    parser.add_argument("--cache",    default=f"data/raw_html_{site}",
                        help="Directory for cached HTML files")
    parser.add_argument("--rate",     type=float, default=1.0,
                        help="Seconds between requests (default: 1.0)")
    args = parser.parse_args()

    # Collect URLs
    if args.url:
        urls = [args.url.strip()]
    else:
        with open(args.from_file) as f:
            urls = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    # Skip already-parsed articles
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    already_parsed = set()
    if out_path.exists():
        with open(out_path) as f:
            for line in f:
                try:
                    already_parsed.add(_json.loads(line)["article_id"])
                except Exception:
                    pass

    fetcher = RateLimitedFetcher(
        rate_limit=args.rate,
        cache_dir=args.cache,
        user_agent="Academic research bot - representativity study (contact: shirin@ogtal.dk)",
    )

    new_count = 0
    with open(out_path, "a", encoding="utf-8") as out_f:
        for i, url in enumerate(urls):
            aid = _aid(url)
            if aid in already_parsed:
                print(f"[{i+1}/{len(urls)}] (already parsed) {url}")
                continue

            print(f"[{i+1}/{len(urls)}] {url}")
            try:
                html    = fetcher.fetch(url)
                article = parse_fn(html, url)
                out_f.write(_json.dumps(article, ensure_ascii=False) + "\n")
                new_count += 1
            except Exception as exc:
                print(f"  ERROR: {exc}")

    print(f"\n[{site}] Done — {new_count} new articles written to {out_path}")
