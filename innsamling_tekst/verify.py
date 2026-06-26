"""
verify.py — Sjekk at innsamlede lenker leder til ekte artikler.

Henter tittel, ingress, forfatter, dato/tid, tekst og billeder fra et utvalg
lenker, og lagrer dem til verify_stats.csv i gjeldende run-mappe.

Live-seksjoner hoppes over automatisk — disse krever en egen scraper.

Bruk:
    python verify.py                        # 5 URLer per avis fra data/test_links.csv
    python verify.py --n 3                  # 3 URLer per avis
    python verify.py --sites dr tv2         # Kun utvalgte aviser
    python verify.py --url https://...      # Sjekk én enkelt URL
    python verify.py --file data/merged_urls_13.4.csv
"""

import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

COPENHAGEN = ZoneInfo("Europe/Copenhagen")

import requests
import yaml
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent.parent))
from stats_links import get_run_folder, create_run_folder

CSV_FIELDS = [
    "timestamp", "site", "url", "title", "published_at", "author",
    "ingress", "full_text", "billeder", "tekst_lengde", "betalingsmur", "status", "feil",
]

COOKIE_FILES = {
    "politiken":           "data/cookies_politiken.json",
    "berlingske":          "data/cookies_berlingske.json",
    "information":         "data/cookies_information.json",
    "jyllands-posten":     "data/cookies_jyllands-posten.json",
    "bt":                  "data/cookies_bt.json",
    "kristeligt-dagblad":  "data/cookies_kristeligt-dagblad.json",
    "ekstrabladet":        "data/cookies_ekstrabladet.json",
}

NEEDS_PLAYWRIGHT = {"politiken", "berlingske", "jyllands-posten", "kristeligt-dagblad", "ekstrabladet", "weekendavisen", "information", "bt"}

# URLs containing these patterns are skipped
SKIP_PATTERNS = [
    "eavis.", "e-avis.", "/dagensavis", "/eavis-redirect",
    "casino.", "butik.", "nyhedsbreve.", "abonnement.",
    "/lyd/", "/stories/", "/nyhedsbreve/", "/mine-sider/",
]

# Section index pages: URLs whose path ENDS with one of these (no article ID after).
# JP section pages like /debat/kronik are not articles — they list author names.
# Must use endswith matching so real articles (/debat/kronik/ECE123...) still pass.
_SECTION_SUFFIXES = [
    "/debat/kronik",
    "/debat/kroniken",
    "/debat/kommentar",
    "/debat/kommentarer",
    "/debat/ledere",
    "/debat/laeserbreve",
    "/debat/debatindlaeg",
    "/debat/klummer",
    "/debat/dagenstegning",
    "/mad/opskrifter/morgenmad",
    "/mad/opskrifter/aftensmad",
    "/mad/opskrifter/tilbehoer",
    "/mad/opskrifter/frokost",
    "/mad/opskrifter/soedt-og-bagvaerk",
    "/mad/opskrifter/salater",
    "/mad/opskrifter/drikke",
    "/kultur/boger/boganmeldelser/krimi",
    "/kultur/boger/boganmeldelser/skonlitteratur_boger",
    "/danmark/politik/folketinget/parti_faer",
    "/nyheder/viden",
    "/nyheder/viden/teknologi",
    "/nyheder/viden/natur",
    "/nyheder/viden/sundhed",
    "/nyheder/samfund/vejret",
    "/nyheder/politik/folketingsvalg",
    "/sporten/fodbold/superliga",
    "/sporten/fodbold/landsholdet",
]
LIVE_PATTERNS = [
    "/live", "liveblog", "live-blog", "direkte", "/sport/live",
    "seneste-nyt", "seneste-sport", "seneste-og-vigtigste",
    "focusId=", "foelg-", "/tema/",
]


def _is_section_page(url: str) -> bool:
    """True if URL is a section/category index page rather than an individual article."""
    path = urlparse(url).path.rstrip("/")
    return any(path.endswith(s) for s in _SECTION_SUFFIXES)


def _is_live_blog(soup: BeautifulSoup) -> bool:
    """True if the page is a live blog, detected via four independent signals:

    1. JSON-LD @type == LiveBlogPosting       (schema.org standard)
    2. Live-update CSS selectors              (same as fetch_live_articles.py)
    3. Title starts with "LIVE"               (Danish/Nordic editorial convention)
    4. "liveblog" in title, ingress or h1     (explicit label in content)
    """
    import re

    # 1. JSON-LD
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = next((d for d in data if d.get("@type")), {})
            if data.get("@type") == "LiveBlogPosting":
                return True
        except Exception:
            continue

    # 2. CSS selectors for live-update containers
    _LIVE_SELECTORS = [
        '[class*="LiveBlog"]', '[class*="liveblog"]', '[class*="live-blog"]',
        '[class*="live-update"]', '[class*="live-item"]', '[class*="liveUpdate"]',
        '[class*="live_update"]', '[class*="liveticker"]', '[class*="live-entry"]',
        '[class*="ticker"]',
    ]
    for sel in _LIVE_SELECTORS:
        containers = soup.select(sel)
        if any(len(c.get_text().split()) > 3 for c in containers):
            return True

    # 3 & 4. Text signals in title, og:title, og:description, h1, h2, h3, h4
    _text_sources = []
    for tag in [
        soup.find("title"),
        soup.find("meta", property="og:title"),
        soup.find("meta", property="og:description"),
        soup.find("meta", attrs={"name": "twitter:title"}),
        *soup.find_all(["h1", "h2", "h3", "h4"]),
    ]:
        if tag:
            _text_sources.append(tag.string or tag.get("content", "") or tag.get_text())

    for text in _text_sources:
        if not text:
            continue
        # Signal 3: title starts with "LIVE" (e.g. "LIVE: Følg valget her")
        if re.match(r"live[\s:–-]", text, re.IGNORECASE):
            return True
        # Signal 4: "liveblog" appears anywhere in title/ingress/h1
        if re.search(r"\bliveblog", text, re.IGNORECASE):
            return True

    return False


# ---------------------------------------------------------------------------
# Cookies
# ---------------------------------------------------------------------------

def load_cookies(site: str) -> dict:
    cookie_path = Path(COOKIE_FILES.get(site, ""))
    if not cookie_path.exists():
        return {}
    try:
        raw = json.loads(cookie_path.read_text(encoding="utf-8"))
        return {c["name"]: c["value"] for c in raw if "name" in c and "value" in c}
    except Exception as exc:
        print(f"  [cookies] Kunne ikke laste {cookie_path}: {exc}")
        return {}


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

def fetch_article(url: str, session: requests.Session, rate: float = 1.0) -> BeautifulSoup:
    time.sleep(rate)
    resp = session.get(url, timeout=25)
    resp.raise_for_status()
    return BeautifulSoup(resp.content, "html.parser")


def _check_paywall_from_soup(soup: BeautifulSoup) -> bool:
    """Detect paywall from a soup fetched WITHOUT session (unauthenticated view)."""
    _NEWS_TYPES = {"NewsArticle", "Article", "ReportageNewsArticle"}

    # JSON-LD isAccessibleForFree: false — only trust if article also has limited content.
    # KD and Information incorrectly set this on open articles that show full text to anonymous users.
    _iaf_paywalled = False
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, dict) and "@graph" in data:
                data = next((d for d in data["@graph"] if d.get("@type") in _NEWS_TYPES), {})
            elif isinstance(data, list):
                data = next((d for d in data if d.get("@type") in _NEWS_TYPES), {})
            iaf = data.get("isAccessibleForFree", None)
            if iaf is False or str(iaf).lower() == "false":
                _iaf_paywalled = True
        except Exception:
            continue
    if _iaf_paywalled:
        _article_sels = ['[class*="article-body"]', '[class*="article__body"]',
                         '[class*="articleBody"]', '[class*="body-text"]',
                         '[class*="article-content"]', 'article']
        _has_content = any(
            (c := soup.select_one(s)) is not None and len(c.get_text().split()) > 100
            for s in _article_sels
        )
        if not _has_content:
            return True

    tier = soup.find("meta", property="article:content_tier")
    if tier and tier.get("content", "").lower() == "locked":
        return True
    cx = soup.find("meta", attrs={"name": "cXenseParse:pay"})
    if cx and cx.get("content", "").lower() in {"paid", "locked", "subscription"}:
        return True
    if (soup.find(id="paywall")
            or soup.select_one("article.premium")
            or soup.select_one('[class*="premium--faded"]')
            or soup.select_one('[class*="article--premium"]')):
        return True
    # Piano-based paywalls: JS strips the article body for non-subscribers.
    # BT shows ~34-word teaser, so threshold raised to 50. JP caught by "for abonnenter".
    for sel in ['[class*="article-body"]', '[class*="article__body"]',
                '[class*="articleBody"]', '[class*="body-text"]',
                '[class*="article-content"]', 'article']:
        container = soup.select_one(sel)
        if container:
            txt = container.get_text()
            if len(txt.split()) < 50:
                return True
            if "for abonnenter" in txt.lower():
                return True
            break
    return False


def fetch_article_playwright(url: str, site: str, rate: float = 1.0,
                             check_paywall: bool = False):
    """
    Fetch using headless Chromium with session for content.
    If check_paywall=True, also fetches without session in the same browser launch
    to reliably detect JS-rendered paywalls. Returns (soup, is_paywalled) in that case.
    """
    from playwright.sync_api import sync_playwright
    try:
        from playwright_stealth import Stealth
        _stealth = Stealth(navigator_languages_override=("da-DK", "da"))
    except ImportError:
        _stealth = None

    # JP session cookies are host-only for jyllands-posten.dk (no www)
    if site == "jyllands-posten" and url.startswith("https://www."):
        url = url.replace("https://www.", "https://", 1)

    time.sleep(rate)

    session_path = Path(f"data/session_{site}.json")
    cookie_path  = Path(COOKIE_FILES.get(site, ""))

    _UA = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
    _LAUNCH_ARGS = [
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars",
        "--no-first-run",
        "--no-service-autorun",
        "--password-store=basic",
        "--disable-dev-shm-usage",
    ]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=_LAUNCH_ARGS)

        ctx_kwargs = dict(
            user_agent=_UA,
            locale="da-DK",
            timezone_id="Europe/Copenhagen",
            viewport={"width": 1920, "height": 1080},
        )

        if session_path.exists():
            # Full session saved via save_session.py — includes HttpOnly cookies
            context = browser.new_context(storage_state=str(session_path), **ctx_kwargs)
        else:
            # Fallback: use exported cookies
            cookies = []
            if cookie_path.exists():
                try:
                    cookies = json.loads(cookie_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            valid_same_site = {"Strict", "Lax", "None"}
            for c in cookies:
                if c.get("sameSite") not in valid_same_site:
                    c["sameSite"] = "None"
                if c.get("domain", "").lstrip(".") in url and not c["domain"].startswith("."):
                    c["domain"] = "." + c["domain"]
            context = browser.new_context(**ctx_kwargs)
            if cookies:
                context.add_cookies(cookies)

        page = context.new_page()
        if _stealth:
            _stealth.apply_stealth_sync(page)
        else:
            context.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
                "Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});"
                "Object.defineProperty(navigator,'languages',{get:()=>['da-DK','da','en-US','en']});"
                "window.chrome={runtime:{}};"
            )

        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
        except Exception:
            # networkidle can time out on pages with persistent ads/trackers;
            # grab whatever content is already loaded
            pass
        html = page.content()

        # Paywall check: load same URL without session in the same browser instance.
        # Uses domcontentloaded (faster) — we only need meta tags and JSON-LD, not full render.
        is_paywalled = None
        if check_paywall:
            ctx_pub = browser.new_context(**ctx_kwargs)
            page_pub = ctx_pub.new_page()
            try:
                page_pub.goto(url, wait_until="networkidle", timeout=20000)
            except Exception:
                pass
            is_paywalled = _check_paywall_from_soup(
                BeautifulSoup(page_pub.content(), "html.parser")
            )
            ctx_pub.close()
            # isPremium: false in the authenticated page overrides Piano anonymous detection.
            # This catches free registration-wall articles (e.g. Politiken) that look paywalled
            # to anonymous users but are actually open with a free account.
            if is_paywalled:
                _m = re.search(r'"isPremium"\s*:\s*(true|false)', html, re.IGNORECASE)
                if _m and _m.group(1).lower() == "false":
                    is_paywalled = False

        browser.close()

    soup = BeautifulSoup(html, "html.parser")
    if check_paywall:
        return soup, is_paywalled
    return soup


# ---------------------------------------------------------------------------
# Extract helpers
# ---------------------------------------------------------------------------

def _to_danish_time(iso_str: str) -> str:
    """Convert ISO 8601 UTC timestamp to Danish local time (CET/CEST)."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(COPENHAGEN).strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        return iso_str


def _extract_author(ld: dict) -> str:
    raw = ld.get("author", "")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return raw.get("name", "")
    if isinstance(raw, list):
        names = []
        for a in raw:
            if isinstance(a, str):
                names.append(a)
            elif isinstance(a, dict):
                names.append(a.get("name", ""))
        return ", ".join(n for n in names if n)
    return ""


def _extract_images(ld: dict, soup: BeautifulSoup, article_container=None) -> str:
    """Return all article image URLs as a ' | '-separated string.

    Sources checked in order:
      1. JSON-LD image field (single URL, dict, or list)
      2. og:image meta tag
      3. <figure><img> elements inside the article body
    """
    seen: set = set()
    images: list = []

    def _add(url: str):
        url = url.strip()
        if url and url not in seen:
            seen.add(url)
            images.append(url)

    # JSON-LD
    img = ld.get("image", "")
    if isinstance(img, str):
        _add(img)
    elif isinstance(img, dict):
        _add(img.get("url", ""))
    elif isinstance(img, list):
        for item in img:
            if isinstance(item, str):
                _add(item)
            elif isinstance(item, dict):
                _add(item.get("url", ""))

    # og:image fallback
    og = soup.find("meta", property="og:image")
    if og:
        _add(og.get("content", ""))

    # Article body figures
    scope = article_container if article_container else soup
    for fig in scope.find_all("figure"):
        img_tag = fig.find("img")
        if img_tag:
            src = img_tag.get("src") or img_tag.get("data-src") or ""
            if src and not src.startswith("data:"):
                _add(src)

    return " | ".join(images)


# ---------------------------------------------------------------------------
# Extract content
# ---------------------------------------------------------------------------

def extract_content(soup: BeautifulSoup) -> dict:
    result = {
        "title":        "",
        "ingress":      "",
        "full_text":    "",
        "author":       "",
        "published_at": "",
        "billeder":     "",
        "paywall":      False,
    }

    # JSON-LD (primary source)
    _NEWS_TYPES = {"NewsArticle", "Article", "ReportageNewsArticle"}
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, dict) and "@graph" in data:
                data = next(
                    (d for d in data["@graph"] if d.get("@type") in _NEWS_TYPES), {}
                )
            elif isinstance(data, list):
                data = next(
                    (d for d in data if d.get("@type") in _NEWS_TYPES), {}
                )
            if data.get("@type") in _NEWS_TYPES:
                result["title"]        = data.get("headline", "")
                result["ingress"]      = data.get("description", "")
                result["published_at"] = _to_danish_time(data.get("datePublished", ""))
                result["author"]       = _extract_author(data)
                # Publisher orgs are set by CMS on wire stories — clear so DOM selectors
                # can find the real journalist name further down.
                _PUB_ORGS_LC = {"berlingske media a/s", "berlingske media",
                                 "dk mediehus a/s", "jp/politikens hus a/s"}
                if result["author"].lower() in _PUB_ORGS_LC:
                    result["author"] = ""
                result["billeder"]     = _extract_images(data, soup)
                # isAccessibleForFree: false means subscription-only content
                iaf = data.get("isAccessibleForFree", None)
                if iaf is False or str(iaf).lower() == "false":
                    result["paywall"] = True
                break
        except Exception:
            continue

    # Open Graph fallbacks
    if not result["title"]:
        og = soup.find("meta", property="og:title")
        if og:
            result["title"] = og.get("content", "")
    if not result["ingress"]:
        og = soup.find("meta", property="og:description")
        if og:
            result["ingress"] = og.get("content", "")
    if not result["billeder"]:
        result["billeder"] = _extract_images({}, soup)
    if not result["published_at"]:
        tag = soup.find("meta", property="article:published_time")
        if tag:
            result["published_at"] = _to_danish_time(tag.get("content", ""))
    if not result["published_at"]:
        tag = soup.find("time", datetime=True)
        if tag and tag.get("datetime"):
            result["published_at"] = _to_danish_time(tag["datetime"])
    if not result["author"]:
        tag = soup.find("meta", property="article:author")
        if tag:
            result["author"] = tag.get("content", "")
    if not result["author"]:
        # "/person/" is used by Politiken; others use /journalist/, /forfatter/, etc.
        for href_part in ["/journalist/", "/forfatter/", "/author/", "/skribent/", "/person/", "/kilde/"]:
            tag = soup.find("a", href=lambda h: h and href_part in h)
            if tag:
                result["author"] = tag.get_text().strip().split("\n")[0].strip()
                break
    if not result["author"]:
        # DR: dre-byline__contribution-name contains "Af " prefix + one or more author <a> links.
        # Extract each link separately to get comma-separated names without the "Af" prefix.
        tag = soup.select_one('[class*="byline__contribution-name"], [class*="dre-byline__contribution"]')
        if tag:
            authors = [a.get_text().strip() for a in tag.find_all("a") if a.get_text().strip()]
            if authors:
                result["author"] = ", ".join(authors)
            else:
                raw = tag.get_text().strip()
                result["author"] = re.sub(r'^Af\s+', '', raw).split("\n")[0].strip()
    if not result["author"]:
        # Information uses div.article__byline or a.typo__author for the article's own author.
        # Must be checked before the generic div.byline fallback which also appears in sidebars.
        tag = soup.select_one('div.article__byline, a.typo__author')
        if tag:
            result["author"] = tag.get_text().strip().split("\n")[0].strip()
    if not result["author"]:
        # Generic byline/author class selectors (catches KD and others)
        tag = soup.select_one(
            '[class*="byline"] [rel="author"], [rel="author"], '
            '[class*="author-name"], [class*="article__author"], '
            '[class*="byline__name"], [class*="byline__author"]'
        )
        if tag:
            result["author"] = tag.get_text().strip().split("\n")[0].strip()

    if not result["author"]:
        # Microdata — multiple authors (Berlingske, Ekstrabladet use itemprop="author")
        tags = soup.select('[itemprop="author"] [itemprop="name"]')
        if tags:
            result["author"] = ", ".join(
                t.get_text().strip().split("\n")[0].strip() for t in tags
            )

    if not result["author"]:
        # JP: byline is in <address>; inner <span> contains just the name
        addr = soup.find("address")
        if addr:
            span = addr.find("span")
            result["author"] = (span or addr).get_text().strip().split("\n")[0].strip()

    if not result["author"]:
        # TV2: <span class="tc_byline__author__text"> wraps <strong>Name</strong>
        tags = soup.select('[class*="tc_byline__author__text"] strong')
        if tags:
            result["author"] = ", ".join(t.get_text().strip() for t in tags)

    # Ritzau wire detection — also overrides publisher-org placeholders that CMS microdata
    # sets on wire stories (e.g. Berlingske writes "Berlingske Media A/S" in itemprop).
    _PUBLISHER_ORGS = {
        "berlingske media a/s", "berlingske media", "dk mediehus a/s",
        "jp/politikens hus a/s", "tv 2 / danmark a/s",
    }
    if isinstance(result["author"], list):
        result["author"] = ", ".join(str(a) for a in result["author"] if a)
    _ritzau_candidate = (
        not result["author"]
        or result["author"].lower() in _PUBLISHER_ORGS
        or bool(re.search(r'\britzau\b', result["author"], re.IGNORECASE))
    )
    if _ritzau_candidate:
        _has_ritzau_link = soup.find("a", href=lambda h: h and "ritzau" in h.lower())
        _text = soup.get_text()
        # Also check specifically within byline/author elements for plain "Ritzau" mentions
        _byline_text = " ".join(t.get_text() for t in soup.select('[class*="byline"], [class*="author"]'))
        if (_has_ritzau_link
                or re.search(r'/ritzau/', _text, re.IGNORECASE)
                or re.search(r'©\s*ritzau', _text, re.IGNORECASE)
                or re.search(r'kilde[:\s]+ritzau', _text, re.IGNORECASE)
                or re.search(r'\baf\s+ritzau\b', _text, re.IGNORECASE)
                or re.search(r'\britzau\b', _byline_text, re.IGNORECASE)
                or soup.find(string=re.compile(r'^\s*ritzau\s*$', re.IGNORECASE))):
            result["author"] = "Ritzau"

    if not result["author"]:
        result["author"] = "n/a"

    # <title> tag fallback
    if not result["title"] and soup.title:
        result["title"] = soup.title.string or ""

    # Full text — paragraphs and subheadings with more than 1 word.
    # Exclude <p> elements that sit inside <a> tags (byline author links
    # on e.g. Politiken use <p> inside <a href="/person/..."> inside the article body).
    article_container = None
    for sel in ['[class*="article-body"]', '[class*="article__body"]',
                '[class*="articleBody"]', '[class*="body-text"]',
                '[class*="article-content"]', "article"]:
        container = soup.select_one(sel)
        if container:
            blocks = [
                el.get_text().strip()
                for el in container.find_all(["p", "h2", "h3", "h4"])
                if len(el.get_text().split()) > 1
                and not el.find_parent("a")   # skip author names wrapped in anchor tags
            ]
            if blocks:
                result["full_text"] = "\n\n".join(blocks)
                article_container = container
                break

    # Berlingske: teksten sitter i <p class="ArticleBody_paragraphNode__...">
    if not result["full_text"]:
        paras = soup.select('p[class*="ArticleBody_paragraphNode"]')
        if paras:
            blocks = [p.get_text().strip() for p in paras if len(p.get_text().split()) > 1]
            if blocks:
                result["full_text"] = "\n\n".join(blocks)

    # Strip cookie consent boilerplate that leaks in as first paragraph (Politiken)
    if result["full_text"] and result["full_text"].startswith("Nogle af de data"):
        paras = result["full_text"].split("\n\n")
        result["full_text"] = "\n\n".join(paras[1:])

    # Politiken opinion genres: "Leder afMarcus Rubin" or "Kronik af X" as first paragraph.
    # Extract the author name if we don't have one yet, then strip the genre header.
    if result["full_text"]:
        _paras = result["full_text"].split("\n\n")
        _m = re.match(
            r'^(Leder|Kronik|Kommentar|Analyse|Essay|Klumme)\s*af\s*(.+)$',
            _paras[0].strip(), re.IGNORECASE
        )
        if _m:
            _genre_author = _m.group(2).strip()
            if result["author"] in {"", "n/a"} and _genre_author:
                result["author"] = _genre_author
            _paras = _paras[1:]
            # Drop next paragraph if it is a bare job title (≤3 words, no sentence-ending punctuation)
            if _paras and len(_paras[0].split()) <= 3 and not re.search(r'[.!?]', _paras[0]):
                _paras = _paras[1:]
            result["full_text"] = "\n\n".join(_paras)

    # Remove ingress duplication: some sites (TV2) include the ingress as the first
    # paragraph of the article body — strip it so it doesn't appear twice.
    if result["ingress"] and result["full_text"]:
        _first = result["full_text"].split("\n\n")[0].strip()
        _ing   = " ".join(result["ingress"].split()).lower()[:120]
        _fst   = " ".join(_first.split()).lower()[:120]
        if _fst == _ing:
            paras = result["full_text"].split("\n\n")
            result["full_text"] = "\n\n".join(paras[1:])

    # Collect article body images now that we have the container
    if article_container and result["billeder"]:
        result["billeder"] = _extract_images({}, soup, article_container)

    # Remove generic share/logo placeholder images (not actual article content)
    if result["billeder"]:
        _GENERIC_SUFFIXES = ("/share.jpg", "/share.png", "/logo.png", "/logo.jpg", "/default.jpg")
        _img_urls = [
            u for u in result["billeder"].split(" | ")
            if not any(urlparse(u).path.lower().endswith(s) for s in _GENERIC_SUFFIXES)
        ]
        result["billeder"] = " | ".join(_img_urls)

    # Paywall — checked in priority order:
    # 1. JSON-LD isAccessibleForFree: false  (schema.org standard — set above)
    # 2. HTML paywall elements               (Information and similar Drupal sites)
    # 3. Text signals                        (last resort for sites without structured markup)
    if not result["paywall"]:
        result["paywall"] = bool(
            soup.find(id="paywall")
            or soup.select_one("article.premium")
            or soup.select_one('[class*="premium--faded"]')
            or soup.select_one('[class*="paywall"]')
        )
    # article:content_tier — set by CMS regardless of login status
    if not result["paywall"]:
        tier = soup.find("meta", property="article:content_tier")
        if tier and tier.get("content", "").lower() in {"locked", "metered"}:
            result["paywall"] = True
    # cXenseParse:pay — used by many Danish news sites (BT, Berlingske, etc.)
    if not result["paywall"]:
        cx = soup.find("meta", attrs={"name": "cXenseParse:pay"})
        if cx and cx.get("content", "").lower() in {"paid", "locked", "metered", "subscription"}:
            result["paywall"] = True
    # Piano JS-variabel: window.__pianoContentData = {"premium":true, ...}
    if not result["paywall"]:
        piano_script = soup.find("script", string=re.compile(r'__pianoContentData'))
        if piano_script and re.search(r'"premium"\s*:\s*true', piano_script.string or ""):
            result["paywall"] = True
    # Broader premium class patterns (BT/Berlingske, Piano-based sites)
    if not result["paywall"]:
        result["paywall"] = bool(
            soup.select_one('[class*="article--premium"], [class*="article--plus"], '
                            '[class*="article--locked"], [class*="plus-article"], '
                            '[class*="bt-plus"], [class*="content--locked"]')
        )
    if not result["paywall"]:
        paywall_signals = [
            "bliv abonnent", "køb adgang", "log ind for at læse",
            "subscribe to read", "dette er en låst artikel",
            "abonnementsartikel", "plus-artikel",
        ]
        # Only fire text signals if content appears truncated (<80 words retrieved).
        # When we have substantial article text the signals are likely sidebar CTAs
        # on open articles (false positives — e.g. Information, Politiken).
        _word_count = len(result["full_text"].split()) if result["full_text"] else 0
        if _word_count < 80:
            _scope = article_container if article_container else soup
            page_text = _scope.get_text().lower()
            result["paywall"] = any(s in page_text for s in paywall_signals)

    # Trim title and ingress
    for key in ["title", "ingress"]:
        result[key] = " ".join(result[key].split())[:300]

    # Clear ingress values that are navigation/CTA text rather than article summaries
    _JUNK_INGRESS = {"læs mere her", "læs mere", "read more", "se mere"}
    if result["ingress"].strip().lower() in _JUNK_INGRESS:
        result["ingress"] = ""

    # Fallback to meta name="description" if og:description was junk or missing
    if not result["ingress"]:
        tag = soup.find("meta", attrs={"name": "description"})
        if tag:
            val = tag.get("content", "").strip()
            if val and val.lower() not in _JUNK_INGRESS:
                result["ingress"] = val

    return result


# ---------------------------------------------------------------------------
# Print
# ---------------------------------------------------------------------------

def print_article_check(url: str, content: dict, index: int):
    width = 70
    print(f"\n  {'─' * width}")
    print(f"  [{index}] {url}")
    print(f"  {'─' * width}")
    print(f"  Tittel      : {content['title'] or '(ikke funnet)'}")
    if content["published_at"]:
        print(f"  Publisert   : {content['published_at']}")
    if content["author"]:
        print(f"  Forfatter   : {content['author']}")
    if content["ingress"]:
        print(f"  Ingress     : {content['ingress'][:200]}")
    if content["billeder"]:
        print(f"  Bilde       : {content['billeder']}")
    if content["full_text"]:
        words = len(content["full_text"].split())
        preview = content["full_text"][:300].replace("\n\n", " / ")
        print(f"  Tekst       : {words} ord")
        print(f"  Forhåndsvisning: {preview}...")
    elif content["paywall"]:
        print(f"  Innhold     : [Betalingsmur — legg til cookies for fullt innhold]")
    else:
        print(f"  Innhold     : (ikke funnet — siden kan kreve JavaScript-rendering)")


# ---------------------------------------------------------------------------
# Verify one site
# ---------------------------------------------------------------------------

def verify_site(site: str, rows: list, n: int, rate: float, user_agent: str, timestamp: str) -> list:
    session = requests.Session()
    session.headers["User-Agent"] = user_agent

    cookies = load_cookies(site)
    if cookies:
        session.cookies.update(cookies)
        print(f"  [cookies] Lastet inn cookies for {site}")
    elif site in COOKIE_FILES:
        print(f"  [cookies] Ingen cookies funnet for {site} — begrenset innhold vises.")
    if site in NEEDS_PLAYWRIGHT and not cookies:
        print(f"  [notat] {site} krever JavaScript-rendering for fullt innhold.")

    # Filter out e-paper, LIVE URLs, and section index pages
    filtered = [
        r for r in rows
        if not any(p in r["url"] for p in SKIP_PATTERNS + LIVE_PATTERNS)
        and not _is_section_page(r["url"])
    ]
    skipped = len(rows) - len(filtered)
    if skipped:
        print(f"  [filter] Hoppet over {skipped} lenke(r) (e-avis/live) for {site}")

    urls = filtered[:n]
    print(f"\nSjekker {len(urls)} lenke(r) fra {site} ...")

    csv_rows = []
    for i, row in enumerate(urls, 1):
        url = row["url"]
        try:
            if site in NEEDS_PLAYWRIGHT:
                soup, is_paywalled = fetch_article_playwright(url, site, rate=rate,
                                                              check_paywall=True)
            else:
                soup = fetch_article(url, session, rate=rate)
                is_paywalled = None

            if _is_live_blog(soup):
                print(f"\n  [{i}] LIVE-BLOGG (hoppes over): {url}")
                csv_rows.append({
                    "timestamp":    timestamp,
                    "site":         site,
                    "url":          url,
                    "title":        "",
                    "published_at": "",
                    "author":       "",
                    "ingress":      "",
                    "full_text":    "",
                    "billeder":     "",
                    "tekst_lengde": 0,
                    "betalingsmur": "nei",
                    "status":       "live_blog",
                    "feil":         "",
                })
                continue

            content = extract_content(soup)
            if is_paywalled is not None:
                content["paywall"] = is_paywalled

            print_article_check(url, content, i)
            csv_rows.append({
                "timestamp":    timestamp,
                "site":         site,
                "url":          url,
                "title":        content["title"][:150],
                "published_at": content["published_at"],
                "author":       content["author"],
                "ingress":      content["ingress"],
                "full_text":    content["full_text"],
                "billeder":     content["billeder"],
                "tekst_lengde": len(content["full_text"].split()) if content["full_text"] else 0,
                "betalingsmur": "ja" if content["paywall"] else "nei",
                "status":       "ok",
                "feil":         "",
            })
        except Exception as exc:
            print(f"\n  [{i}] FEIL: {url}\n       {exc}")
            csv_rows.append({
                "timestamp":    timestamp,
                "site":         site,
                "url":          url,
                "title":        "",
                "published_at": "",
                "author":       "",
                "ingress":      "",
                "full_text":    "",
                "billeder":     "",
                "tekst_lengde": 0,
                "betalingsmur": "nei",
                "status":       "feil",
                "feil":         str(exc),
            })

    return csv_rows


# ---------------------------------------------------------------------------
# Save CSV
# ---------------------------------------------------------------------------

def save_verify_csv(rows: list):
    path = get_run_folder() / "verify_stats.csv"
    write_header = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerows(rows)
    print(f"\n  [verify] Lagret til {path}")


# ---------------------------------------------------------------------------
# Callable entry point (used by scheduler_links.py)
# ---------------------------------------------------------------------------

def run_verify(links_csv: Path, n: int = 5, rate: float = 1.0, user_agent: str = "Academic research bot"):
    """
    Verify up to n URLs per site from links_csv (default 5, minimum aimed for 3).
    Live URLs are skipped automatically.
    Saves verify_stats.csv to the active run folder.
    Called automatically by scheduler_links.py after each cycle.
    """
    if not Path(links_csv).exists():
        print(f"  [verify] Finner ikke {links_csv} — hopper over verifisering.")
        return

    with open(links_csv, newline="", encoding="utf-8") as f:
        all_rows = list(csv.DictReader(f))

    by_site: dict = {}
    for row in all_rows:
        by_site.setdefault(row["site"], []).append(row)

    timestamp    = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    all_csv_rows = []

    print(f"\n{'=' * 60}\n  VERIFISERING — opptil {n} lenker per avis (live hoppes over)\n{'=' * 60}")

    for site, rows in by_site.items():
        print(f"\n{'=' * 60}\n  {site.upper()}\n{'=' * 60}")
        all_csv_rows += verify_site(site, rows, n, rate, user_agent, timestamp)

    print(f"\n  {'─' * 60}")
    save_verify_csv(all_csv_rows)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Verifiser at innsamlede lenker leder til ekte artikler")
    parser.add_argument("--file",   default="data/test_links.csv", help="CSV-fil med lenker")
    parser.add_argument("--date",   default=None,                  help="Filtrer på dato (YYYY-MM-DD)")
    parser.add_argument("--sites",  nargs="+", default=None,       help="Aviser å sjekke (standard: alle)")
    parser.add_argument("--n",      type=int,  default=5,          help="Maks lenker per avis (standard: 5)")
    parser.add_argument("--rate",   type=float,default=1.0,        help="Sekunder mellom requests")
    parser.add_argument("--url",    default=None,                  help="Sjekk én enkelt URL direkte")
    parser.add_argument("--config", default="config.yml")
    args = parser.parse_args()

    try:
        cfg = yaml.safe_load(open(args.config)) or {}
    except FileNotFoundError:
        cfg = {}

    user_agent   = cfg.get("user_agent", "Academic research bot")
    timestamp    = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    all_csv_rows = []
    create_run_folder()

    # --- Én enkelt URL ---
    if args.url:
        # Map full domain back to short site name so NEEDS_PLAYWRIGHT and sessions work correctly
        _DOMAIN_TO_SITE = {v: k for k, v in {
            "dr":                 "dr.dk",
            "tv2":                "nyheder.tv2.dk",
            "berlingske":         "berlingske.dk",
            "jyllands-posten":    "jyllands-posten.dk",
            "politiken":          "politiken.dk",
            "ekstrabladet":       "ekstrabladet.dk",
            "bt":                 "bt.dk",
            "information":        "information.dk",
            "kristeligt-dagblad": "kristeligt-dagblad.dk",
        }.items()}
        netloc = urlparse(args.url).netloc.lstrip("www.")
        site   = _DOMAIN_TO_SITE.get(netloc, netloc)
        all_csv_rows = verify_site(site, [{"url": args.url}], 1, args.rate, user_agent, timestamp)
        print(f"\n  {'─' * 60}")
        save_verify_csv(all_csv_rows)
        return

    # --- Les fra CSV-fil ---
    path = Path(args.file)
    if not path.exists():
        print(f"Feil: finner ikke {path}")
        return

    with open(path, newline="", encoding="utf-8") as f:
        all_rows = list(csv.DictReader(f))

    # Normaliser kolonnenavn: "source" → "site"
    for row in all_rows:
        if "source" in row and "site" not in row:
            row["site"] = row["source"]

    # Kun ARTICLE, DEBATE og RECIPE for testing
    VERIFY_CATEGORIES = {"ARTICLE", "DEBATE", "RECIPE"}
    all_rows = [r for r in all_rows if r.get("category", "").upper() in VERIFY_CATEGORIES]
    print(f"  Filtrert på ARTICLE/DEBATE/RECIPE: {len(all_rows)} lenker gjenstår")

    # Filtrer på dato
    if args.date:
        try:
            filter_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            filter_date = datetime.strptime(args.date, "%m/%d/%Y").date()

        def _parse_row_date(row):
            d = row.get("date", "") or row.get("published_at", "")
            for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%SZ"):
                try:
                    return datetime.strptime(d[:10], fmt[:len(d[:10])]).date()
                except ValueError:
                    continue
            return None

        all_rows = [r for r in all_rows if _parse_row_date(r) == filter_date]
        print(f"  Filtrert på dato {args.date}: {len(all_rows)} lenker")

    # Grupper per avis
    by_site: dict = {}
    for row in all_rows:
        by_site.setdefault(row["site"], []).append(row)

    active_sites = args.sites or list(by_site.keys())

    print(f"\n{'=' * 60}\n  VERIFISERING — opptil {args.n} lenker per avis (live hoppes over)\n{'=' * 60}")

    for site in active_sites:
        rows = by_site.get(site, [])
        if not rows:
            print(f"\n[{site}] Ingen lenker funnet i {path}")
            continue
        print(f"\n{'=' * 60}\n  {site.upper()}\n{'=' * 60}")
        all_csv_rows += verify_site(site, rows, args.n, args.rate, user_agent, timestamp)

    print(f"\n  {'─' * 60}")
    save_verify_csv(all_csv_rows)


if __name__ == "__main__":
    main()
