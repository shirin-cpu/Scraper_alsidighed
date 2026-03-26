"""
fetch_links.py — Core EventRegistry (newsapi.ai) link fetcher.

Fetches article links from 9 Danish news sources and returns them
as a list of dicts ready for JSONL output.

Sources:
  dr, tv2, berlingske, jp, politiken, ekstrabladet, bt,
  information, kristeligt-dagblad

Output record format:
  {
    "url":          "https://...",
    "site":         "dr",
    "title":        "Artikel titel",
    "published_at": "2026-03-25T10:00:00Z",
    "lang":         "dan",
    "collected_at": "2026-03-25T12:00:00+00:00"
  }

Usage:
    from fetch_links import fetch_links
    records = fetch_links(api_key="...", date_start="2026-03-25", date_end="2026-03-25")
"""

import os
from datetime import datetime, timezone

from eventregistry import EventRegistry, QueryArticlesIter, QueryItems

# ---------------------------------------------------------------------------
# Source configuration
# ---------------------------------------------------------------------------

SOURCES = {
    "dr":                  "dr.dk",
    "tv2":                 "nyheder.tv2.dk",
    "berlingske":          "berlingske.dk",
    "jp":                  "jyllands-posten.dk",
    "politiken":           "politiken.dk",
    "ekstrabladet":        "ekstrabladet.dk",
    "bt":                  "bt.dk",
    "information":         "information.dk",
    "kristeligt-dagblad":  "kristeligt-dagblad.dk",
}

ALL_SITE_NAMES = list(SOURCES.keys())


# ---------------------------------------------------------------------------
# Fetcher
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def fetch_links(
    api_key: str,
    date_start: str,
    date_end: str,
    sites: list = None,
) -> tuple[list, dict]:
    """
    Fetch article links from EventRegistry for the given date range.

    Args:
        api_key:    newsapi.ai API key
        date_start: ISO date string "YYYY-MM-DD"
        date_end:   ISO date string "YYYY-MM-DD"
        sites:      list of site names to fetch (default: all 9)

    Returns:
        (records, per_site_counts)
        records          — list of record dicts
        per_site_counts  — dict mapping site name → number of records fetched
    """
    active_sites = sites or ALL_SITE_NAMES
    source_uris  = [SOURCES[s] for s in active_sites if s in SOURCES]

    er = EventRegistry(apiKey=api_key, allowUseOfArchive=False)

    query = QueryArticlesIter(
        sourceUri=QueryItems.OR(source_uris),
        dateStart=date_start,
        dateEnd=date_end,
        dataType=["news", "blog"],
    )

    collected_at = _now_iso()
    all_records: list = []

    # Build a reverse lookup: domain → site name
    domain_to_site = {v: k for k, v in SOURCES.items()}

    for article in query.execQuery(er, sortBy="date"):
        source_uri = article.get("source", {}).get("uri", "")
        site = domain_to_site.get(source_uri, source_uri)

        record = {
            "url":          article.get("url", ""),
            "site":         site,
            "title":        article.get("title", ""),
            "published_at": article.get("dateTime", ""),
            "lang":         article.get("lang", ""),
            "collected_at": collected_at,
        }
        all_records.append(record)

    # Count per site
    per_site_counts: dict = {s: 0 for s in active_sites}
    for r in all_records:
        if r["site"] in per_site_counts:
            per_site_counts[r["site"]] += 1

    return all_records, per_site_counts
