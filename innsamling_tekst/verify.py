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
}

NEEDS_PLAYWRIGHT = {"politiken", "berlingske", "weekendavisen"}

# URLs containing these patterns are skipped — dedicated scraper needed
LIVE_PATTERNS = ["/live", "liveblog", "live-blog", "direkte", "/sport/live"]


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
    resp = session.get(url, timeout=15)
    resp.raise_for_status()
    return BeautifulSoup(resp.content, "html.parser")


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


def _extract_image(ld: dict, soup: BeautifulSoup) -> str:
    """Return the main article image URL from JSON-LD or og:image."""
    img = ld.get("image", "")
    if isinstance(img, str) and img:
        return img
    if isinstance(img, dict):
        return img.get("url", "")
    if isinstance(img, list) and img:
        first = img[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            return first.get("url", "")
    og = soup.find("meta", property="og:image")
    if og:
        return og.get("content", "")
    return ""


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
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = next(
                    (d for d in data if d.get("@type") in {"NewsArticle", "Article", "ReportageNewsArticle"}),
                    {}
                )
            if data.get("@type") in {"NewsArticle", "Article", "ReportageNewsArticle"}:
                result["title"]        = data.get("headline", "")
                result["ingress"]      = data.get("description", "")
                result["published_at"] = _to_danish_time(data.get("datePublished", ""))
                result["author"]       = _extract_author(data)
                result["billeder"]     = _extract_image(data, soup)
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
        og = soup.find("meta", property="og:image")
        if og:
            result["billeder"] = og.get("content", "")

    # <title> tag fallback
    if not result["title"] and soup.title:
        result["title"] = soup.title.string or ""

    # Full text — paragraphs with more than 1 word
    for sel in ['[class*="article-body"]', '[class*="article__body"]',
                '[class*="articleBody"]', '[class*="body-text"]',
                '[class*="article-content"]', "article"]:
        container = soup.select_one(sel)
        if container:
            paragraphs = [
                p.get_text().strip()
                for p in container.find_all("p")
                if len(p.get_text().split()) > 1
            ]
            if paragraphs:
                result["full_text"] = "\n\n".join(paragraphs)
                break

    # Paywall detection
    paywall_signals = ["bliv abonnent", "køb adgang", "log ind", "subscribe", "unlock"]
    page_text = soup.get_text().lower()
    result["paywall"] = any(s in page_text for s in paywall_signals) and not result["full_text"]

    # Trim title and ingress
    for key in ["title", "ingress"]:
        result[key] = " ".join(result[key].split())[:300]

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

    # Filter out LIVE URLs and take up to n
    filtered = [r for r in rows if not any(p in r["url"] for p in LIVE_PATTERNS)]
    skipped_live = len(rows) - len(filtered)
    if skipped_live:
        print(f"  [live] Hoppet over {skipped_live} live-lenke(r) for {site}")

    urls = filtered[:n]
    print(f"\nSjekker {len(urls)} lenke(r) fra {site} ...")

    csv_rows = []
    for i, row in enumerate(urls, 1):
        url = row["url"]
        try:
            soup    = fetch_article(url, session, rate=rate)
            content = extract_content(soup)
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
        site = urlparse(args.url).netloc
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

    # Kun ARTICLE-seksjoner
    all_rows = [r for r in all_rows if r.get("category", "").upper() == "ARTICLE"]
    print(f"  Filtrert på category=ARTICLE: {len(all_rows)} lenker")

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
