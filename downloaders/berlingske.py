"""
berlingske.py — Download and parse Berlingske (berlingske.dk) articles.

Berlingske renders article content with JavaScript and has a subscription
paywall. This scraper uses Playwright (headless browser) to load the fully
rendered page, so the full article text is accessible when you are logged in.

Export your browser cookies to data/cookies_berlingske.json for full access.
Use the Cookie-Editor browser extension to export as JSON.

Usage:
    python -m downloaders.berlingske --url https://www.berlingske.dk/...
    python -m downloaders.berlingske --from-file data/urls_berlingske.txt --out data/articles.jsonl
"""

import json
import time
from pathlib import Path
from urllib.parse import urlparse

from ._common import build_article, article_id

SITE = "berlingske"
COOKIES_FILE = "data/Cookies_berlingske.json"

# ---------------------------------------------------------------------------
# Site-specific CSS selectors
# ---------------------------------------------------------------------------

HEADLINE_SELECTORS = [
    "h1",
    '[class*="article__title"]',
    '[class*="article-title"]',
    '[class*="headline"]',
]
INGRESS_SELECTORS = [
    '[class*="article__summary"]',
    '[class*="article-summary"]',
    '[class*="article__lead"]',
    '[class*="ingress"]',
]
BODY_SELECTORS = [
    '[class*="article__body"]',
    '[class*="article-body"]',
    '[class*="articleBody"]',
    "article",
]
AUTHOR_SELECTORS = [
    '[class*="byline"]',
    '[class*="author"]',
    '[class*="journalist"]',
]


def section_from_url(url: str) -> str:
    """Derive section from Berlingske URL: berlingske.dk/politik/... -> 'politik'."""
    parts = [p for p in urlparse(url).path.split("/") if p]
    if parts:
        return parts[0]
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
# Playwright fetcher — loads full rendered HTML with cookies
# ---------------------------------------------------------------------------

def fetch_with_playwright(url: str, cookies: list, rate: float = 2.0) -> str:
    """
    Use a headless Chromium browser to fetch a fully rendered page.
    Injects cookies before navigation so the page loads as a logged-in user.
    Returns the full rendered HTML as a string.
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0.0.0 Safari/537.36"
        )

        # Inject cookies before loading the page
        if cookies:
            context.add_cookies(cookies)

        page = context.new_page()
        page.goto(url, wait_until="networkidle", timeout=30000)

        # Wait a moment for any lazy-loaded content to appear
        time.sleep(2)

        html = page.content()
        browser.close()

        time.sleep(rate)
        return html


def _load_cookies(cookies_path: Path) -> list:
    """Load cookies from JSON file and format them for Playwright."""
    raw = json.loads(cookies_path.read_text())
    playwright_cookies = []
    for c in raw:
        cookie = {
            "name":   c["name"],
            "value":  c["value"],
            "domain": c.get("domain", ".berlingske.dk"),
            "path":   c.get("path", "/"),
        }
        playwright_cookies.append(cookie)
    return playwright_cookies


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Download and parse Berlingske articles to JSON Lines")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--url",       help="Single article URL")
    group.add_argument("--from-file", dest="from_file", help="Text file with one URL per line")
    parser.add_argument("--out",     default="data/articles.jsonl")
    parser.add_argument("--cache",   default="data/raw_html_berlingske")
    parser.add_argument("--rate",    type=float, default=2.0,
                        help="Seconds to wait between requests (default: 2.0)")
    parser.add_argument("--cookies", default=COOKIES_FILE,
                        help="Path to JSON cookie file for subscriber access")
    args = parser.parse_args()

    if args.url:
        urls = [args.url.strip()]
    else:
        with open(args.from_file) as f:
            urls = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    # Load cookies
    cookies_path = Path(args.cookies)
    cookies = []
    if cookies_path.exists():
        try:
            cookies = _load_cookies(cookies_path)
            print(f"[berlingske] Loaded {len(cookies)} cookies from {cookies_path}")
        except Exception as exc:
            print(f"[berlingske] WARNING: could not load cookies: {exc}")
    else:
        print("[berlingske] No cookie file found — paywall articles will have limited text.")
        print(f"  (Place subscriber cookies in {COOKIES_FILE} for full access)")

    # Skip already-parsed articles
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

    # Cache directory for rendered HTML
    cache_dir = Path(args.cache)
    cache_dir.mkdir(parents=True, exist_ok=True)

    new_count = 0
    with open(out_path, "a", encoding="utf-8") as out_f:
        for i, url in enumerate(urls):
            aid = article_id(url)
            if aid in already_parsed:
                print(f"[{i+1}/{len(urls)}] (already parsed) {url}")
                continue

            print(f"[{i+1}/{len(urls)}] {url}")
            cache_path = cache_dir / f"{aid}.html"

            try:
                # Use cached HTML if available
                if cache_path.exists():
                    print("  (using cached HTML)")
                    html = cache_path.read_text(encoding="utf-8")
                else:
                    print("  fetching with Playwright ...")
                    html = fetch_with_playwright(url, cookies, rate=args.rate)
                    cache_path.write_text(html, encoding="utf-8")

                article = parse_article(html, url)
                out_f.write(json.dumps(article, ensure_ascii=False) + "\n")
                new_count += 1
            except Exception as exc:
                print(f"  ERROR: {exc}")

    print(f"\n[berlingske] Done — {new_count} new articles written to {out_path}")
