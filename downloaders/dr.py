"""
dr.py — Download and parse DR (dr.dk) articles to JSON Lines.

Combines the logic from src_DR/collect_urls.py, src_DR/fetch.py and
src_DR/parse_dr_article.py into a single file.

Supports four collection modes:
  --rss          Collect URLs from DR's RSS feeds (defined in config.yml)
  --seed URL     Crawl a DR section overview page to collect article links
  --from-file    Read URLs from a text file (one per line)
  --url          Single article URL

Usage:
    python -m downloaders.dr --rss --out data/articles.jsonl
    python -m downloaders.dr --seed https://www.dr.dk/nyheder/indland
    python -m downloaders.dr --from-file data/urls_dr.txt --out data/articles.jsonl
    python -m downloaders.dr --url https://www.dr.dk/nyheder/... --out data/articles.jsonl
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse, urljoin
from xml.etree import ElementTree

import requests
import yaml

from ._common import build_article
from ._fetch import RateLimitedFetcher, article_id

SITE = "dr"

# ---------------------------------------------------------------------------
# Site-specific CSS selectors (fallback when JSON-LD is incomplete)
# ---------------------------------------------------------------------------

HEADLINE_SELECTORS = ["h1", '[class*="title"]', '[class*="headline"]']
INGRESS_SELECTORS  = ['[class*="ingress"]', '[class*="lead"]', '[class*="summary"]']
BODY_SELECTORS     = ['[class*="article-body"]', '[class*="articleBody"]', '[class*="body-text"]', "article"]
AUTHOR_SELECTORS   = ['[class*="byline"]', '[class*="author"]']


def section_from_url(url: str) -> str:
    """Derive section from DR URL path: /nyheder/indland/... -> 'indland'."""
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) >= 2:
        return parts[1]
    return "ukendt"


def parse_article(html: str, url: str) -> dict:
    return build_article(
        html, url, SITE,
        section_from_url=section_from_url,
        headline_selectors=HEADLINE_SELECTORS,
        ingress_selectors=INGRESS_SELECTORS,
        body_selectors=BODY_SELECTORS,
        author_selectors=AUTHOR_SELECTORS,
    )


# ---------------------------------------------------------------------------
# RSS collection (DR-specific)
# ---------------------------------------------------------------------------

DEFAULT_RSS_FEEDS = [
    "https://www.dr.dk/nyheder/service/feeds/allenyheder",
    "https://www.dr.dk/nyheder/service/feeds/indland",
    "https://www.dr.dk/nyheder/service/feeds/udland",
    "https://www.dr.dk/nyheder/service/feeds/politik",
]


def _is_dr_article(url: str) -> bool:
    parsed = urlparse(url)
    if "dr.dk" not in parsed.netloc:
        return False
    parts = [p for p in parsed.path.split("/") if p]
    return len(parts) >= 3


def collect_from_rss(feed_urls: list, user_agent: str) -> list:
    """
    Fetch each RSS feed URL and return a list of article links.
    DR uses standard RSS 2.0 with <link> tags inside <item> blocks.
    """
    session = requests.Session()
    session.headers["User-Agent"] = user_agent
    found = []
    for feed_url in feed_urls:
        print(f"  [rss] {feed_url}")
        try:
            resp = session.get(feed_url, timeout=15)
            resp.raise_for_status()
            root = ElementTree.fromstring(resp.content)
            # RSS 2.0 format
            for item in root.iter("item"):
                link = item.findtext("link")
                if link and _is_dr_article(link.strip()):
                    found.append(link.strip())
            # Atom format (fallback)
            for entry in root.iter("{http://www.w3.org/2005/Atom}entry"):
                link_el = entry.find("{http://www.w3.org/2005/Atom}link")
                if link_el is not None:
                    href = link_el.get("href", "")
                    if _is_dr_article(href):
                        found.append(href)
        except Exception as exc:
            print(f"    WARNING: could not fetch feed: {exc}")
    return found


def collect_from_seed(seed_url: str, user_agent: str) -> list:
    """
    Crawl a DR section page and collect article links from the HTML.
    Note: DR loads some pages with JavaScript — if 0 results come back,
    switch to --rss mode instead.
    """
    from bs4 import BeautifulSoup
    session = requests.Session()
    session.headers["User-Agent"] = user_agent
    resp = session.get(seed_url, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    base = f"{urlparse(seed_url).scheme}://{urlparse(seed_url).netloc}"
    found = []
    for a in soup.find_all("a", href=True):
        full = urljoin(base, a["href"])
        if _is_dr_article(full):
            found.append(full)
    if not found:
        print("  WARNING: 0 links found on seed page. The page may require JavaScript.")
        print("  Consider using --rss instead.")
    return found


# ---------------------------------------------------------------------------
# Config — same keys as src_DR/config.yml
# ---------------------------------------------------------------------------

def _load_config() -> dict:
    try:
        return yaml.safe_load(open("config.yml")) or {}
    except FileNotFoundError:
        return {}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    cfg        = _load_config()
    user_agent = cfg.get("user_agent", "Academic research bot - representativity study (contact: shirin@ogtal.dk)")

    parser = argparse.ArgumentParser(description="Download and parse DR articles to JSON Lines")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rss",       action="store_true", default=True,
                      help="Collect from RSS feeds in config.yml (default)")
    mode.add_argument("--seed",      metavar="URL",
                      help="Collect from a DR section overview page")
    mode.add_argument("--from-file", dest="from_file", metavar="PATH",
                      help="Load from a hand-made URL list instead of fetching")
    mode.add_argument("--url",       help="Single article URL")
    parser.add_argument("--out",   default="data/articles.jsonl")
    parser.add_argument("--cache", default=cfg.get("raw_html_dir", "data/raw_html_dr"))
    parser.add_argument("--rate",  type=float, default=cfg.get("rate_limit_seconds", 1.0))
    args = parser.parse_args()

    print("[dr] Starting URL collection ...")

    if args.from_file:
        with open(args.from_file) as f:
            found = [line.strip() for line in f if line.strip() and not line.startswith("#")]
        print(f"  Loaded {len(found)} URLs from {args.from_file}")
    elif args.seed:
        found = collect_from_seed(args.seed, user_agent)
        print(f"  Found {len(found)} URLs from seed page")
    elif args.url:
        found = [args.url.strip()]
    else:
        feeds = cfg.get("rss_feeds", DEFAULT_RSS_FEEDS)
        if not feeds:
            print("ERROR: No rss_feeds defined in config.yml")
            sys.exit(1)
        found = collect_from_rss(feeds, user_agent)
        print(f"  Found {len(found)} URLs from RSS feeds")

    # Skip already-parsed
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    already_parsed = set()
    if out_path.exists():
        with open(out_path) as f:
            for line in f:
                try:
                    already_parsed.add(json.loads(line)["article_id"])
                except Exception:
                    pass

    fetcher = RateLimitedFetcher(
        rate_limit=args.rate,
        max_retries=cfg.get("max_retries", 3),
        backoff_factor=cfg.get("backoff_factor", 2.0),
        cache_dir=args.cache,
        user_agent=user_agent,
    )

    new_count = 0
    with open(out_path, "a", encoding="utf-8") as out_f:
        for i, url in enumerate(found):
            aid = article_id(url)
            if aid in already_parsed:
                print(f"[{i+1}/{len(found)}] (already parsed) {url}")
                continue
            print(f"[{i+1}/{len(found)}] {url}")
            try:
                html    = fetcher.fetch(url)
                article = parse_article(html, url)
                out_f.write(json.dumps(article, ensure_ascii=False) + "\n")
                new_count += 1
            except Exception as exc:
                print(f"  ERROR: {exc}")

    print(f"\n[dr] Done — {new_count} new articles written to {out_path}")
