"""
fetch_articles.py — Hent full artikkeltekst fra lenker i en CSV-fil.

Leser URLs fra links.csv, bruker site-spesifikke downloaders til å hente
og parse artikkeltekst, og lagrer resultatet til articles.csv i run-mappen.

Bruk:
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_13.4.csv
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_13.4.csv --sites jyllands-posten
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_13.4.csv --limit 50
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_13.4.csv --limit 10 --sites dr tv2
"""

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from downloaders._fetch import RateLimitedFetcher
from downloaders import dr, tv2, berlingske, jp, politiken, ekstrabladet, information
from stats_links import get_run_folder

USER_AGENT = "Academic research bot - representativity study (contact: shirin@ogtal.dk)"

CSV_FIELDS = [
    "site", "url", "headline", "published_at", "updated_at",
    "authors", "section", "ingress", "text_clean", "parsed_at",
]

SITE_PARSERS = {
    "dr":                 dr.parse_article,
    "tv2":                tv2.parse_article,
    "berlingske":         berlingske.parse_article,
    "jyllands-posten":    jp.parse_article,
    "politiken":          politiken.parse_article,
    "ekstrabladet":       ekstrabladet.parse_article,
    "information":        information.parse_article,
}

COOKIE_FILES = {
    "politiken":          "data/cookies_politiken.json",
    "berlingske":         "data/cookies_berlingske.json",
    "information":        "data/cookies_information.json",
    "jyllands-posten":    "data/cookies_jyllands-posten.json",
    "bt":                 "data/cookies_bt.json",
    "kristeligt-dagblad": "data/cookies_kristeligt-dagblad.json",
}


def load_cookies(site: str) -> dict:
    path = Path(COOKIE_FILES.get(site, ""))
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {c["name"]: c["value"] for c in raw if "name" in c and "value" in c}
    except Exception:
        return {}


def _article_to_row(article: dict) -> dict:
    """Convert build_article() dict to flat CSV row."""
    return {
        "site":         article.get("source", ""),
        "url":          article.get("url", ""),
        "headline":     article.get("headline", ""),
        "published_at": article.get("published_at", ""),
        "updated_at":   article.get("updated_at", ""),
        "authors":      ", ".join(article.get("authors", [])),
        "section":      article.get("section", ""),
        "ingress":      article.get("ingress", ""),
        "text_clean":   article.get("text_clean", ""),
        "parsed_at":    article.get("parsed_at", ""),
    }


def fetch_articles(links_csv: Path, out_path: Path, sites: list = None, rate: float = 1.0, limit: int = None):
    if not links_csv.exists():
        print(f"Finner ikke {links_csv}")
        return

    # Les lenker
    with open(links_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # Normaliser kolonnenavn: "source" → "site"
    for row in rows:
        if "source" in row and "site" not in row:
            row["site"] = row["source"]

    # Kun ARTICLE-kategorier
    rows = [r for r in rows if r.get("category", "").upper() == "ARTICLE"]

    if sites:
        rows = [r for r in rows if r.get("site") in sites]

    if limit:
        rows = rows[:limit]

    sites_str = f" (aviser: {', '.join(sites)})" if sites else ""
    print(f"\n  {len(rows)} lenker å hente{sites_str}")

    # Last allerede hentede URLs fra eksisterende CSV
    out_path.parent.mkdir(parents=True, exist_ok=True)
    already_done = set()
    if out_path.exists():
        with open(out_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                url = row.get("url", "")
                if url:
                    already_done.add(url)

    write_header = not out_path.exists()
    fetcher = RateLimitedFetcher(rate_limit=rate, user_agent=USER_AGENT)

    new_count = 0
    with open(out_path, "a", newline="", encoding="utf-8") as out_f:
        writer = csv.DictWriter(out_f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        for i, row in enumerate(rows, 1):
            url  = row.get("url", "")
            site = row.get("site", "")

            if url in already_done:
                print(f"  [{i}/{len(rows)}] (allerede hentet) {url[:80]}")
                continue

            parser = SITE_PARSERS.get(site)
            if not parser:
                print(f"  [{i}/{len(rows)}] (ingen parser for '{site}') {url[:80]}")
                continue

            cookies = load_cookies(site)
            if cookies:
                fetcher.session.cookies.update(cookies)

            print(f"  [{i}/{len(rows)}] {site} — {url[:80]}")
            try:
                html    = fetcher.fetch(url)
                article = parser(html, url)
                writer.writerow(_article_to_row(article))
                new_count += 1
            except Exception as exc:
                print(f"    FEIL: {exc}")

    print(f"\n  Ferdig — {new_count} nye artikler skrevet til {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hent artikkeltekst fra links.csv")
    parser.add_argument("--file",  default=None,  help="Sti til CSV-fil med lenker")
    parser.add_argument("--run",   default=None,  help="Run-mappe (f.eks. 2026-04-07_08-00-00)")
    parser.add_argument("--sites", nargs="+", default=None, help="Aviser å hente (standard: alle)")
    parser.add_argument("--rate",  type=float, default=1.0,  help="Sekunder mellom requests")
    parser.add_argument("--limit", type=int,   default=None, help="Maks antall artikler å hente (standard: alle)")
    args = parser.parse_args()

    if args.file:
        links_csv = Path(args.file)
        out_path  = get_run_folder() / "articles.csv"
    elif args.run:
        links_csv = Path(f"data/runs_links/{args.run}/links.csv")
        out_path  = Path(f"data/runs_links/{args.run}/articles.csv")
    else:
        run_folder = get_run_folder()
        links_csv  = run_folder / "links.csv"
        out_path   = run_folder / "articles.csv"

    fetch_articles(links_csv, out_path, sites=args.sites, rate=args.rate, limit=args.limit)
