"""
tv2.py — Download and parse TV 2 (tv2.dk) articles to JSON Lines.

TV 2 uses JSON-LD (NewsArticle) on all article pages, so metadata
extraction is reliable. The article body is inside a component with
class names that include "article-body" or "tc-article".

Note: TV 2 does not have a hard paywall on news articles.

Usage:
    python -m downloaders.tv2 --url https://nyheder.tv2.dk/...
    python -m downloaders.tv2 --from-file data/urls_tv2.txt --out data/articles.jsonl
"""

from urllib.parse import urlparse

from ._common import build_article, run_downloader

SITE = "tv2"

# ---------------------------------------------------------------------------
# Site-specific CSS selectors
# TV 2 uses class names like "tc-article__body", "article-body", "richtext"
# JSON-LD covers headline / date / author reliably — selectors are fallbacks.
# ---------------------------------------------------------------------------

HEADLINE_SELECTORS = [
    "h1",
    '[class*="article-title"]',
    '[class*="tc-article__title"]',
    '[class*="headline"]',
]
INGRESS_SELECTORS = [
    '[class*="article-summary"]',
    '[class*="tc-article__summary"]',
    '[class*="lead"]',
    '[class*="ingress"]',
]
BODY_SELECTORS = [
    '[class*="tc-article__body"]',
    '[class*="article-body"]',
    '[class*="article__body"]',
    '[class*="richtext"]',
    "article",
]
AUTHOR_SELECTORS = [
    '[class*="tc-author"]',
    '[class*="byline"]',
    '[class*="author"]',
]


def section_from_url(url: str) -> str:
    """Derive section from TV 2 URL: nyheder.tv2.dk/politik/... -> 'politik'."""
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


if __name__ == "__main__":
    run_downloader(SITE, parse_article, default_out="data/articles.jsonl")
