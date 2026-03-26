"""
test_eventregistry.py — Test EventRegistry link collection for all 9 Danish news sites.

Fetches articles published yesterday and saves them as CSV.
Statistics are printed to the terminal and saved to a separate stats CSV file.
On error, an email is sent to shirin@ogtal.dk.

Usage:
    python test_eventregistry.py
    python test_eventregistry.py --date 2026-03-24
    python test_eventregistry.py --sites dr tv2 bt
    python test_eventregistry.py --out data/test_links.csv

Sources:
    dr, tv2, berlingske, jp, politiken, ekstrabladet, bt,
    information, kristeligt-dagblad
"""

import argparse
import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from fetch_links import fetch_links, ALL_SITE_NAMES
from stats_links import (
    RunStats,
    create_run_folder,
    print_summary,
    save_csv,
    send_error_email,
    TEST_RECIPIENTS,
)


def load_config(path: str = "config.yml") -> dict:
    try:
        return yaml.safe_load(open(path)) or {}
    except FileNotFoundError:
        return {}


def main():
    parser = argparse.ArgumentParser(
        description="Test EventRegistry link collection for all 9 Danish news sites"
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Date to fetch (YYYY-MM-DD). Default: yesterday",
    )
    parser.add_argument(
        "--sites", nargs="+", default=None,
        choices=ALL_SITE_NAMES, metavar="SITE",
        help=f"Sites to fetch (default: all). Choices: {', '.join(ALL_SITE_NAMES)}",
    )
    parser.add_argument(
        "--out", default="data/test_links.csv",
        help="Output CSV file (default: data/test_links.csv)",
    )
    parser.add_argument(
        "--config", default="config.yml",
    )
    args = parser.parse_args()

    cfg       = load_config(args.config)
    api_key   = os.getenv("EVENTREGISTRY_API_KEY", cfg.get("api_key", "4ee3818e-96db-45e4-b50d-5b28680909cf"))
    email_cfg = cfg.get("email", {})

    # Default: yesterday
    if args.date:
        fetch_date = args.date
    else:
        fetch_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

    active_sites = args.sites or ALL_SITE_NAMES

    print(f"\nTestkjøring — henter lenker fra EventRegistry")
    print(f"  Dato    : {fetch_date}")
    print(f"  Aviser  : {', '.join(active_sites)}")
    print(f"  Output  : {args.out} (CSV)")
    print("=" * 60)

    create_run_folder()
    run_stats = RunStats("test")

    records = []
    per_site_counts = {}

    try:
        records, per_site_counts = fetch_links(
            api_key=api_key,
            date_start=fetch_date,
            date_end=fetch_date,
            sites=active_sites,
        )
    except Exception as exc:
        print(f"  FEIL: {exc}")
        run_stats.record_global_error(str(exc))

    if not run_stats.global_error:
        for site in active_sites:
            count = per_site_counts.get(site, 0)
            error = None if count > 0 else "0 lenker hentet"
            run_stats.record(site, count, error)

    # Write CSV output
    if records:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = ["url", "site", "title", "published_at", "lang", "collected_at"]
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(records)
        print(f"\n  {len(records)} lenker skrevet til {out_path}")

    print_summary(run_stats)
    save_csv(run_stats)
    send_error_email(run_stats, TEST_RECIPIENTS, email_cfg)


if __name__ == "__main__":
    main()
