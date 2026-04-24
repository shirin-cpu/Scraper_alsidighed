"""
fetch_articles.py — Hent full artikkeltekst fra alle lenker i en CSV-fil.

Bruker samme logikk som verify.py (requests + Playwright for betalingsmursider).
Ekskluderer LIVE-kategorier — bruk fetch_live_articles.py for disse.

Bruk:
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv --sites dr tv2
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv --limit 50
"""

import argparse
import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent.parent))
from stats_links import get_run_folder

from verify import (
    fetch_article,
    fetch_article_playwright,
    extract_content,
    load_cookies,
    NEEDS_PLAYWRIGHT,
    SKIP_PATTERNS,
    LIVE_PATTERNS,
    _is_section_page,
)

USER_AGENT = "Academic research bot - representativity study (contact: shirin@ogtal.dk)"

CSV_FIELDS = [
    "site", "url", "title", "published_at", "author",
    "ingress", "full_text", "billeder", "tekst_lengde",
    "betalingsmur", "status", "feil", "parsed_at",
]


def fetch_articles(links_csv: Path, out_path: Path, sites: list = None,
                   rate: float = 1.0, limit: int = None):
    if not links_csv.exists():
        print(f"Finner ikke {links_csv}")
        return

    with open(links_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # Normaliser kolonnenavn
    for row in rows:
        if "source" in row and "site" not in row:
            row["site"] = row["source"]

    # Ekskluder LIVE, e-avis og seksjonsider
    rows = [r for r in rows if r.get("category", "").upper() != "LIVE"]
    rows = [r for r in rows if not any(p in r.get("url", "") for p in SKIP_PATTERNS + LIVE_PATTERNS)]
    rows = [r for r in rows if not _is_section_page(r.get("url", ""))]

    if sites:
        rows = [r for r in rows if r.get("site") in sites]

    if limit:
        rows = rows[:limit]

    sites_str = f" (aviser: {', '.join(sites)})" if sites else ""
    print(f"\n  {len(rows)} lenker å hente{sites_str}")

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

    new_count = 0
    with open(out_path, "a", newline="", encoding="utf-8") as out_f:
        writer = csv.DictWriter(out_f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        # Group by site to reuse sessions
        sites_in_rows = dict()
        for row in rows:
            sites_in_rows.setdefault(row.get("site", ""), []).append(row)

        for site, site_rows in sites_in_rows.items():
            session = requests.Session()
            session.headers["User-Agent"] = USER_AGENT
            cookies = load_cookies(site)
            if cookies:
                session.cookies.update(cookies)

            for i, row in enumerate(site_rows, 1):
                url = row.get("url", "")

                if url in already_done:
                    print(f"  [{site}] (allerede hentet) {url[:80]}")
                    continue

                print(f"  [{site} {i}/{len(site_rows)}] {url[:80]}")
                feil   = ""
                status = "ok"
                try:
                    if site in NEEDS_PLAYWRIGHT:
                        soup, is_paywalled = fetch_article_playwright(url, site, rate=rate,
                                                                      check_paywall=True)
                    else:
                        soup = fetch_article(url, session, rate=rate)
                        is_paywalled = None
                    content = extract_content(soup)
                    if is_paywalled is not None:
                        content["paywall"] = is_paywalled
                except Exception as exc:
                    feil   = str(exc)
                    status = "feil"
                    content = {"title": "", "ingress": "", "full_text": "",
                               "author": "", "published_at": "", "billeder": "", "paywall": False}
                    print(f"    FEIL: {exc}")

                writer.writerow({
                    "site":         site,
                    "url":          url,
                    "title":        content["title"][:150],
                    "published_at": content["published_at"],
                    "author":       content["author"],
                    "ingress":      content["ingress"],
                    "full_text":    content["full_text"],
                    "billeder":     content["billeder"],
                    "tekst_lengde": len(content["full_text"].split()),
                    "betalingsmur": "ja" if content["paywall"] else "nei",
                    "status":       status,
                    "feil":         feil,
                    "parsed_at":    timestamp,
                })
                if status == "ok":
                    new_count += 1

    print(f"\n  Ferdig — {new_count} nye artikler skrevet til {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hent artikkeltekst fra links.csv")
    parser.add_argument("--file",  default=None,  help="Sti til CSV-fil med lenker")
    parser.add_argument("--sites", nargs="+", default=None, help="Aviser å hente (standard: alle)")
    parser.add_argument("--rate",  type=float, default=1.0,  help="Sekunder mellom requests")
    parser.add_argument("--limit", type=int,   default=None, help="Maks antall artikler å hente")
    args = parser.parse_args()

    links_csv = Path(args.file) if args.file else get_run_folder() / "links.csv"
    out_path  = get_run_folder() / "articles.csv"

    fetch_articles(links_csv, out_path, sites=args.sites, rate=args.rate, limit=args.limit)
