"""
fetch_live_articles.py — Hent innhold fra LIVE-seksjon artikler.

Live-blogger består av mange tidsstemplede oppdateringer. Dette scriptet
henter LIVE-URLer fra CSV-filen og lagrer én rad per oppdatering til
live_articles.csv i run-mappen.

Bruk:
    python innsamling_tekst/fetch_live_articles.py --file data/merged_urls_15.4.csv
    python innsamling_tekst/fetch_live_articles.py --file data/merged_urls_15.4.csv --sites dr tv2
    python innsamling_tekst/fetch_live_articles.py --file data/merged_urls_15.4.csv --limit 5
"""

import argparse
import csv
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent.parent))
from stats_links import get_run_folder

USER_AGENT = "Academic research bot - representativity study (contact: shirin@ogtal.dk)"
COPENHAGEN  = ZoneInfo("Europe/Copenhagen")

# One row per update
CSV_FIELDS = [
    "site", "url", "live_title", "live_published_at", "author", "betalingsmur",
    "update_index", "update_timestamp", "update_text",
    "update_word_count", "parsed_at",
]

COOKIE_FILES = {
    "politiken":          "data/cookies_politiken.json",
    "berlingske":         "data/cookies_berlingske.json",
    "information":        "data/cookies_information.json",
    "jyllands-posten":    "data/cookies_jyllands-posten.json",
    "bt":                 "data/cookies_bt.json",
    "kristeligt-dagblad": "data/cookies_kristeligt-dagblad.json",
    "ekstrabladet":       "data/cookies_ekstrabladet.json",
}

# Sites whose live blogs require a headless browser (JS-rendered)
NEEDS_PLAYWRIGHT = {"berlingske", "bt", "politiken", "jyllands-posten", "ekstrabladet"}

# Sites where live blogs are NOT tagged as LIVE in the CSV — their URLs look identical
# to regular articles (no /live/ path or ?directpost= param). We fall back to scanning
# ARTICLE-categorised URLs and use JSON-LD @type to confirm it's a LiveBlogPosting.
LIVE_FALLBACK_SITES = {"jyllands-posten", "ekstrabladet"}
FALLBACK_SEARCH_SIZE = 150  # max ARTICLE URLs to scan per fallback site

# CSS selectors tried in order to find individual update containers.
# Site-specific selectors first, then generic fallbacks.
LIVE_UPDATE_SELECTORS = [
    # Berlingske (CSS module names, matched by prefix)
    '[class*="LiveBlog_list"]',           # <ul> wrapping all updates
    '[class*="LiveBlogArticleContent_contentContainer"]',
    # Politiken (Tailwind utility classes — no "live" in class names)
    '[class*="m-0-first-direct-p-child"] article',
    # Generic
    '[class*="liveblog"]',
    '[class*="live-blog"]',
    '[class*="live-update"]',
    '[class*="live-item"]',
    '[class*="liveUpdate"]',
    '[class*="live_update"]',
    '[class*="ticker"]',
    '[class*="liveticker"]',
    '[class*="live-entry"]',
]

# Fallback body selectors (treat as regular article)
BODY_SELECTORS = [
    '[class*="article-body"]', '[class*="article__body"]',
    '[class*="articleBody"]',  '[class*="body-text"]',
    '[class*="article-content"]', "article",
]

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def load_cookies(site: str) -> dict:
    path = Path(COOKIE_FILES.get(site, ""))
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {c["name"]: c["value"] for c in raw if "name" in c and "value" in c}
    except Exception:
        return {}


def fetch_page_playwright(url: str, site: str, rate: float = 1.5) -> BeautifulSoup:
    """Fetch a JS-rendered live blog page using a headless browser."""
    from playwright.sync_api import sync_playwright
    try:
        from playwright_stealth import Stealth
        stealth = Stealth(navigator_languages_override=("da-DK", "da"))
    except ImportError:
        stealth = None

    time.sleep(rate)
    session_path = Path(f"data/session_{site}.json")
    cookie_path  = Path(COOKIE_FILES.get(site, ""))

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--disable-infobars"],
        )
        ctx_kwargs = dict(
            user_agent=_UA,
            locale="da-DK",
            timezone_id="Europe/Copenhagen",
            viewport={"width": 1920, "height": 1080},
        )
        if session_path.exists():
            context = browser.new_context(storage_state=str(session_path), **ctx_kwargs)
        else:
            context = browser.new_context(**ctx_kwargs)
            if cookie_path.exists():
                try:
                    raw = json.loads(cookie_path.read_text(encoding="utf-8"))
                    valid = {"Strict", "Lax", "None"}
                    for c in raw:
                        if c.get("sameSite") not in valid:
                            c["sameSite"] = "None"
                        if not c.get("domain", "").startswith("."):
                            c["domain"] = "." + c.get("domain", "")
                    context.add_cookies(raw)
                except Exception:
                    pass

        page = context.new_page()
        if stealth:
            stealth.apply_stealth_sync(page)
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
        except Exception:
            pass
        html = page.content()
        browser.close()

    return BeautifulSoup(html, "html.parser")


def _to_danish_time(iso_str: str) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(COPENHAGEN).strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        return iso_str


def _get_metadata(soup: BeautifulSoup) -> dict:
    """Extract live blog title, published_at, author, ingress from JSON-LD or meta tags."""
    meta = {"title": "", "published_at": "", "author": "", "ingress": ""}

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = next(
                    (d for d in data if d.get("@type") in
                     {"NewsArticle", "Article", "LiveBlogPosting", "ReportageNewsArticle"}),
                    {}
                )
            if data.get("@type"):
                meta["title"]        = data.get("headline", "")
                meta["ingress"]      = data.get("description", "")
                meta["published_at"] = _to_danish_time(data.get("datePublished", ""))
                author = data.get("author", "")
                if isinstance(author, dict):
                    author = author.get("name", "")
                elif isinstance(author, list):
                    author = ", ".join(
                        a.get("name", "") if isinstance(a, dict) else a for a in author
                    )
                meta["author"] = author
                break
        except Exception:
            continue

    if not meta["title"]:
        og = soup.find("meta", property="og:title")
        if og:
            meta["title"] = og.get("content", "")
    if not meta["published_at"]:
        tag = soup.find("meta", property="article:published_time")
        if tag:
            meta["published_at"] = _to_danish_time(tag.get("content", ""))

    return meta


def _is_paywalled(soup: BeautifulSoup) -> bool:
    """True if the page is behind a paywall, regardless of whether we have access."""
    import json as _json
    # JSON-LD isAccessibleForFree: false
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = _json.loads(script.string or "")
            if isinstance(data, list):
                data = next((d for d in data if d.get("@type")), {})
            iaf = data.get("isAccessibleForFree", None)
            if iaf is False or str(iaf).lower() == "false":
                return True
        except Exception:
            continue
    # HTML paywall elements (Information, Kristeligt-dagblad, others)
    if (soup.find(id="paywall")
            or soup.select_one("article.premium")
            or soup.select_one('[class*="premium--faded"]')
            or soup.select_one('[class*="paywall"]')):
        return True
    # Text signals as last resort
    page_text = soup.get_text().lower()
    return any(s in page_text for s in [
        "bliv abonnent", "køb adgang", "log ind for at læse",
        "subscribe to read", "dette er en låst artikel",
    ])


def _extract_update_timestamp(container: BeautifulSoup) -> str:
    """Try to find a timestamp within a single update container."""
    time_el = container.find("time", datetime=True)
    if time_el and time_el.get("datetime"):
        return _to_danish_time(time_el["datetime"])
    return ""


def _extract_update_author(container: BeautifulSoup) -> str:
    """Try to find the author of a single live update within its container."""
    for href_part in ["/journalist/", "/forfatter/", "/author/", "/skribent/", "/person/"]:
        tag = container.find("a", href=lambda h: h and href_part in h)
        if tag:
            return tag.get_text().strip().split("\n")[0].strip()
    tag = container.select_one(
        '[rel="author"], [class*="byline__name"], [class*="byline__author"], '
        '[class*="author-name"], [class*="article__author"], [class*="byline"]'
    )
    if tag:
        return tag.get_text().strip().split("\n")[0].strip()
    return ""


def parse_live(soup: BeautifulSoup) -> tuple:
    """
    Returns (metadata dict, list of update dicts, is_live_blog bool).

    is_live_blog is True when the page is confirmed to be a live blog, either via
    JSON-LD @type == LiveBlogPosting or via matching live update CSS selectors.
    Used to filter out regular articles when processing fallback ARTICLE rows.
    """
    metadata     = _get_metadata(soup)
    updates      = []
    is_live_blog = False

    # Confirm via JSON-LD — most news sites mark live blogs with LiveBlogPosting
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = next((d for d in data if d.get("@type")), {})
            if data.get("@type") == "LiveBlogPosting":
                is_live_blog = True
                break
        except Exception:
            continue

    # Try live update selectors
    for sel in LIVE_UPDATE_SELECTORS:
        containers = soup.select(sel)
        if containers:
            for c in containers:
                text = c.get_text(" ", strip=True)
                if len(text.split()) > 3:
                    updates.append({
                        "text":      text,
                        "timestamp": _extract_update_timestamp(c),
                        "author":    _extract_update_author(c),
                    })
            if updates:
                is_live_blog = True
                break

    if not updates:
        # Fallback: treat as regular article — one "update" = full body.
        # Only used when is_live_blog is already confirmed (avoids storing
        # plain articles when scanning fallback ARTICLE rows).
        if is_live_blog:
            for sel in BODY_SELECTORS:
                container = soup.select_one(sel)
                if container:
                    paras = [
                        p.get_text().strip()
                        for p in container.find_all("p")
                        if len(p.get_text().split()) > 1
                    ]
                    if paras:
                        updates.append({"text": "\n\n".join(paras), "timestamp": ""})
                        break

    return metadata, updates, is_live_blog


def fetch_live_articles(links_csv: Path, out_path: Path, sites: list = None,
                        rate: float = 1.5, limit: int = None):
    if not links_csv.exists():
        print(f"Finner ikke {links_csv}")
        return

    with open(links_csv, newline="", encoding="utf-8") as f:
        all_csv_rows = list(csv.DictReader(f))

    # Normaliser kolonnenavn
    for row in all_csv_rows:
        if "source" in row and "site" not in row:
            row["site"] = row["source"]

    # LIVE-kategoriserte rader (primær kilde)
    live_rows = [r for r in all_csv_rows if r.get("category", "").upper() == "LIVE"]

    # Fallback for sider der live-blogger er tagget som ARTICLE i CSV-en.
    # Vi scanner inntil FALLBACK_SEARCH_SIZE ARTICLE-URLer per avis og bruker
    # JSON-LD @type == LiveBlogPosting for å bekrefte at siden faktisk er en live-blogg.
    fallback_urls: set = set()
    active_sites = sites or sorted(set(r.get("site", "") for r in all_csv_rows))
    for site in active_sites:
        if site not in LIVE_FALLBACK_SITES:
            continue
        has_live = any(r.get("site") == site for r in live_rows)
        if not has_live:
            candidates = [
                r for r in all_csv_rows
                if r.get("site") == site and r.get("category", "").upper() == "ARTICLE"
            ][:FALLBACK_SEARCH_SIZE]
            for r in candidates:
                r["_fallback"] = "1"
            live_rows.extend(candidates)
            fallback_urls.update(r["url"] for r in candidates)
            print(f"  [fallback] {site}: ingen LIVE-URLer funnet — scanner opptil "
                  f"{len(candidates)} ARTICLE-URLer for LiveBlogPosting")

    rows = live_rows

    if sites:
        rows = [r for r in rows if r.get("site") in sites]

    # Dedupliser: samme live-blogg-URL med ulike ?query eller #anchor er én side.
    # Behold kun første forekomst per base-URL per avis.
    def _base_url(url: str) -> str:
        p = urlparse(url)
        return urlunparse(p._replace(query="", fragment=""))

    seen_bases: set = set()
    deduped = []
    for r in rows:
        key = (r.get("site", ""), _base_url(r.get("url", "")))
        if key not in seen_bases:
            seen_bases.add(key)
            deduped.append(r)
    removed = len(rows) - len(deduped)
    if removed:
        print(f"\n  [dedup] Fjernet {removed} duplikat-URLer (samme side, ulike query-parametre)")
    rows = deduped

    # Apply limit per site — for fallback sites, limit counts only confirmed live blogs
    # (non-live pages are skipped during fetch and don't count toward the limit).
    if limit:
        # For non-fallback sites, pre-slice the list now to avoid fetching more than needed.
        # For fallback sites, we enforce the limit during the fetch loop below.
        by_site: dict = {}
        for r in rows:
            by_site.setdefault(r.get("site", ""), []).append(r)
        rows = []
        for site, site_rows in by_site.items():
            if site in LIVE_FALLBACK_SITES:
                rows.extend(site_rows)          # full fallback pool — limit enforced below
            else:
                rows.extend(site_rows[:limit])

    sites_str = f" (aviser: {', '.join(sites)})" if sites else ""
    fallback_note = f" (inkl. fallback-søk for {', '.join(LIVE_FALLBACK_SITES & set(active_sites))})" if fallback_urls else ""
    print(f"\n  {len(rows)} lenker å prosessere{sites_str}{fallback_note}")

    # Last allerede hentede URLs
    out_path.parent.mkdir(parents=True, exist_ok=True)
    already_done = set()
    if out_path.exists():
        with open(out_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row.get("url"):
                    already_done.add(row["url"])

    write_header = not out_path.exists()
    timestamp    = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    total_updates = 0
    # Track confirmed live blogs found per site (used to enforce limit on fallback sites)
    live_found_per_site: dict = {}

    with open(out_path, "a", newline="", encoding="utf-8") as out_f:
        writer = csv.DictWriter(out_f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        for i, row in enumerate(rows, 1):
            url         = row.get("url", "")
            site        = row.get("site", "")
            is_fallback = url in fallback_urls

            # Stop scanning fallback URLs for this site once limit is reached
            if is_fallback and limit and live_found_per_site.get(site, 0) >= limit:
                continue

            if url in already_done:
                print(f"  [{i}/{len(rows)}] (allerede hentet) {url[:80]}")
                continue

            tag = "[fallback]" if is_fallback else ""
            print(f"  [{i}/{len(rows)}] {site}{tag} — {url[:80]}")
            try:
                if site in NEEDS_PLAYWRIGHT:
                    soup = fetch_page_playwright(url, site, rate=rate)
                else:
                    session = requests.Session()
                    session.headers["User-Agent"] = USER_AGENT
                    cookies = load_cookies(site)
                    if cookies:
                        session.cookies.update(cookies)
                    time.sleep(rate)
                    resp = session.get(url, timeout=20)
                    resp.raise_for_status()
                    soup = BeautifulSoup(resp.content, "html.parser")

                metadata, updates, is_live_blog = parse_live(soup)

                # For fallback rows: skip pages that aren't confirmed live blogs
                if is_fallback and not is_live_blog:
                    print(f"    → Ikke LiveBlogPosting, hopper over")
                    continue

                if not updates:
                    print(f"    → Ingen oppdateringer funnet")
                    continue

                paywall = _is_paywalled(soup)

                for idx, update in enumerate(updates, 1):
                    # Per-update author takes precedence over article-level author
                    update_author = update.get("author") or metadata.get("author", "") or "n/a"
                    writer.writerow({
                        "site":              site,
                        "url":               url,
                        "live_title":        metadata["title"][:150],
                        "live_published_at": metadata["published_at"],
                        "author":            update_author,
                        "betalingsmur":      "ja" if paywall else "nei",
                        "update_index":      idx,
                        "update_timestamp":  update["timestamp"],
                        "update_text":       update["text"],
                        "update_word_count": len(update["text"].split()),
                        "parsed_at":         timestamp,
                    })

                total_updates += len(updates)
                live_found_per_site[site] = live_found_per_site.get(site, 0) + 1
                print(f"    → {len(updates)} oppdateringer hentet")

            except Exception as exc:
                print(f"    FEIL: {exc}")

    print(f"\n  Ferdig — {total_updates} oppdateringer (rader) skrevet til {out_path}")


_DOMAIN_TO_SITE = {
    "dr.dk":                 "dr",
    "nyheder.tv2.dk":        "tv2",
    "berlingske.dk":         "berlingske",
    "jyllands-posten.dk":    "jyllands-posten",
    "politiken.dk":          "politiken",
    "ekstrabladet.dk":       "ekstrabladet",
    "bt.dk":                 "bt",
    "information.dk":        "information",
    "kristeligt-dagblad.dk": "kristeligt-dagblad",
}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hent LIVE-artikler som individuelle oppdateringer")
    parser.add_argument("--file",  default=None,  help="Sti til CSV-fil med lenker")
    parser.add_argument("--url",   default=None,  help="Test én enkelt URL direkte")
    parser.add_argument("--sites", nargs="+", default=None, help="Aviser å hente (standard: alle)")
    parser.add_argument("--rate",  type=float, default=1.5,  help="Sekunder mellom requests")
    parser.add_argument("--limit", type=int,   default=None, help="Maks antall LIVE-lenker per avis")
    args = parser.parse_args()

    out_path = get_run_folder() / "live_articles.csv"

    if args.url:
        from urllib.parse import urlparse as _urlparse
        netloc = _urlparse(args.url).netloc.lstrip("www.")
        site   = _DOMAIN_TO_SITE.get(netloc, netloc)
        # Write a temporary single-row CSV and run fetch
        import tempfile, os
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, encoding="utf-8") as tmp:
            tmp.write("url,site,category\n")
            tmp.write(f"{args.url},{site},LIVE\n")
            tmp_path = tmp.name
        try:
            fetch_live_articles(Path(tmp_path), out_path, rate=args.rate)
        finally:
            os.unlink(tmp_path)
    else:
        links_csv = Path(args.file) if args.file else get_run_folder() / "links.csv"
        fetch_live_articles(links_csv, out_path, sites=args.sites, rate=args.rate, limit=args.limit)
