"""
ekstrabladet.py — Download and parse Ekstra Bladet (ekstrabladet.dk) articles.

Ekstra Bladet uses JSON-LD on article pages. Some articles are behind
a paywall ("EKSTRA") — the parser will still extract whatever text is
accessible before the paywall barrier. No login or paywall bypass is
attempted.

Usage:
    python -m downloaders.ekstrabladet --url https://ekstrabladet.dk/...
    python -m downloaders.ekstrabladet --from-file data/urls_eb.txt --out data/articles.jsonl
"""

from urllib.parse import urlparse

from ._common import build_article, run_downloader

SITE = "ekstrabladet"

# ---------------------------------------------------------------------------
# Site-specific CSS selectors
# Ekstra Bladet uses class names like "article-body", "eb-article__body".
# Paywalled sections are typically in a div with class containing "locked"
# or "paywall" — we simply skip those paragraphs (they won't render as text).
# ---------------------------------------------------------------------------

HEADLINE_SELECTORS = [
    "h1",
    '[class*="article-title"]',
    '[class*="headline"]',
]
INGRESS_SELECTORS = [
    '[class*="article-lead"]',
    '[class*="article-summary"]',
    '[class*="ingress"]',
    '[class*="lead"]',
]
BODY_SELECTORS = [
    '[class*="article-body"]',
    '[class*="eb-article__body"]',
    '[class*="articleBody"]',
    "article",
]
AUTHOR_SELECTORS = [
    '[class*="byline"]',
    '[class*="author"]',
    '[class*="journalist"]',
]


def section_from_url(url: str) -> str:
    """Derive section from EB URL: ekstrabladet.dk/nyheder/... -> 'nyheder'."""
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
