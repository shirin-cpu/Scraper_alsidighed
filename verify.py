"""
verify.py — Sjekk at innsamlede lenker leder til ekte artikler.

Henter tittel, ingress og første avsnitt fra et utvalg lenker i data/test_links.csv,
og viser dem i terminalen. Nyttig for å bekrefte at innholdet stemmer.

For betalingsmursider brukes cookies automatisk fra data/cookies_<avis>.json.

Bruk:
    python verify.py                        # 3 URLer per avis fra data/test_links.csv
    python verify.py --n 5                  # 5 URLer per avis
    python verify.py --sites dr tv2         # Kun utvalgte aviser
    python verify.py --url https://...      # Sjekk én enkelt URL
    python verify.py --file data/test_links.csv --n 2
"""

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml
from bs4 import BeautifulSoup

from stats_links import get_run_folder

CSV_FIELDS = ["timestamp", "site", "url", "title", "har_ingress", "har_innhold", "tekst_lengde", "full_text", "betalingsmur", "status", "feil"]

COOKIE_FILES = {
    "politiken":           "data/cookies_politiken.json",
    "berlingske":          "data/cookies_berlingske.json",
    "information":         "data/cookies_information.json",
    "jp":                  "data/cookies_jp.json",
    "bt":                  "data/cookies_bt.json",
    "kristeligt-dagblad":  "data/cookies_kristeligt-dagblad.json",
}

NEEDS_PLAYWRIGHT = {"politiken", "berlingske", "weekendavisen"}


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
# Fetch + extract
# ---------------------------------------------------------------------------

def fetch_article(url: str, session: requests.Session, rate: float = 1.0) -> BeautifulSoup:
    time.sleep(rate)
    resp = session.get(url, timeout=15)
    resp.raise_for_status()
    return BeautifulSoup(resp.content, "html.parser")


def extract_content(soup: BeautifulSoup) -> dict:
    result = {"title": "", "ingress": "", "full_text": "", "paywall": False}

    # JSON-LD
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            if isinstance(data, list):
                data = next((d for d in data if d.get("@type") in {"NewsArticle", "Article", "ReportageNewsArticle"}), {})
            if data.get("@type") in {"NewsArticle", "Article", "ReportageNewsArticle"}:
                result["title"]   = data.get("headline", "")
                result["ingress"] = data.get("description", "")
                break
        except Exception:
            continue

    # Open Graph fallback
    if not result["title"]:
        og = soup.find("meta", property="og:title")
        if og:
            result["title"] = og.get("content", "")
    if not result["ingress"]:
        og = soup.find("meta", property="og:description")
        if og:
            result["ingress"] = og.get("content", "")

    # <title> tag
    if not result["title"] and soup.title:
        result["title"] = soup.title.string or ""

    # Full tekst fra brødtekst
    for sel in ['[class*="article-body"]', '[class*="article__body"]',
                '[class*="articleBody"]', '[class*="body-text"]',
                '[class*="article-content"]', "article"]:
        container = soup.select_one(sel)
        if container:
            paragraphs = [p.get_text().strip() for p in container.find_all("p") if len(p.get_text().strip()) > 40]
            if paragraphs:
                result["full_text"] = "\n\n".join(paragraphs)
                break

    # Betalingsmur
    paywall_signals = ["bliv abonnent", "køb adgang", "log ind", "subscribe", "unlock"]
    page_text = soup.get_text().lower()
    result["paywall"] = any(s in page_text for s in paywall_signals) and not result["full_text"]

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
    print(f"  Tittel    : {content['title'] or '(ikke funnet)'}")
    if content["ingress"]:
        print(f"  Ingress   : {content['ingress'][:200]}")
    if content["full_text"]:
        words = len(content["full_text"].split())
        print(f"  Tekst     : {words} ord hentet")
        # Vis de første 300 tegnene som forhåndsvisning
        preview = content["full_text"][:300].replace("\n\n", " / ")
        print(f"  Forhåndsvisning: {preview}...")
    elif content["paywall"]:
        print(f"  Innhold   : [Betalingsmur — legg til cookies for fullt innhold]")
    else:
        print(f"  Innhold   : (ikke funnet — siden kan kreve JavaScript-rendering)")


# ---------------------------------------------------------------------------
# Verify one site
# ---------------------------------------------------------------------------

def verify_site(site: str, rows: list, n: int | None, rate: float, user_agent: str, timestamp: str) -> list:
    urls     = rows if n is None else rows[:n]
    csv_rows = []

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

    print(f"\nSjekker {len(urls)} lenke(r) fra {site} ...")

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
                "har_ingress":  "ja" if content["ingress"] else "nei",
                "har_innhold":  "ja" if content["full_text"] else "nei",
                "tekst_lengde": len(content["full_text"].split()) if content["full_text"] else 0,
                "full_text":    content["full_text"],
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
                "har_ingress":  "nei",
                "har_innhold":  "nei",
                "tekst_lengde": 0,
                "full_text":    "",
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

def run_verify(links_csv: Path, n: int | None = None, rate: float = 1.0, user_agent: str = "Academic research bot"):
    """
    Verify n URLs per site from links_csv.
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

    antall = "alle" if n is None else str(n)
    print(f"\n{'=' * 60}\n  VERIFISERING — {antall} lenker per avis\n{'=' * 60}")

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
    parser.add_argument("--file",  default="data/test_links.csv", help="CSV-fil med lenker (standard: data/test_links.csv)")
    parser.add_argument("--sites", nargs="+", default=None,       help="Aviser å sjekke (standard: alle)")
    parser.add_argument("--n",     type=int,  default=None,       help="Lenker å sjekke per avis (standard: alle)")
    parser.add_argument("--rate",  type=float,default=1.0,        help="Sekunder mellom requests (standard: 1.0)")
    parser.add_argument("--url",   default=None,                  help="Sjekk én enkelt URL direkte")
    parser.add_argument("--config",default="config.yml")
    args = parser.parse_args()

    try:
        cfg = yaml.safe_load(open(args.config)) or {}
    except FileNotFoundError:
        cfg = {}

    user_agent   = cfg.get("user_agent", "Academic research bot")
    timestamp    = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    all_csv_rows = []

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

    # Grupper per avis
    by_site: dict = {}
    for row in all_rows:
        by_site.setdefault(row["site"], []).append(row)

    active_sites = args.sites or list(by_site.keys())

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
