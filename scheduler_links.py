"""
scheduler_links.py — Fetch EventRegistry links once per day automatically.

Each cycle fetches all articles published on the previous day from 9 Danish
news sites and appends them to data/links.jsonl.

Start:
    python scheduler_links.py

Stop:
    Press Ctrl+C at any time. All collected data is saved.

Options:
    --interval HOURS   Hours between each run (default: 24 = once per day)
    --run-once         Run once and exit (useful for testing)
    --out FILE         Output .jsonl file (default: data/links.jsonl)
    --sites SITE ...   Fetch only specific sites (default: all 9)
    --date DATE        Override date to fetch (YYYY-MM-DD); only used with --run-once
"""

import argparse
import json
import os
import time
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
    SCHEDULED_RECIPIENTS,
)


def log(msg: str):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}")


def load_config(path: str = "config.yml") -> dict:
    try:
        return yaml.safe_load(open(path)) or {}
    except FileNotFoundError:
        return {}


# ---------------------------------------------------------------------------
# One collection cycle
# ---------------------------------------------------------------------------

def run_cycle(cfg: dict, active_sites: list, out_path: Path, fetch_date: str = None):
    """
    Fetch links for yesterday (or fetch_date), write to out_path,
    print statistics, save CSV, and email on error.
    """
    api_key   = os.getenv("EVENTREGISTRY_API_KEY", cfg.get("api_key", "4ee3818e-96db-45e4-b50d-5b28680909cf"))
    email_cfg = cfg.get("email", {})

    if not fetch_date:
        fetch_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

    log(f"=== Innsamlingssyklus starter — dato: {fetch_date} ===")
    create_run_folder()
    run_stats = RunStats("scheduled")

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
        log(f"  FEIL: {exc}")
        run_stats.record_global_error(str(exc))

    if not run_stats.global_error:
        for site in active_sites:
            count = per_site_counts.get(site, 0)
            error = None if count > 0 else "0 lenker hentet"
            run_stats.record(site, count, error)

    # Append to JSONL
    if records:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    log(f"=== Syklus ferdig — {len(records)} lenker skrevet til {out_path} ===")

    print_summary(run_stats)
    save_csv(run_stats)
    send_error_email(run_stats, SCHEDULED_RECIPIENTS, email_cfg)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Fetch EventRegistry links from 9 Danish news sites once per day"
    )
    parser.add_argument(
        "--interval", type=float, default=24.0,
        help="Hours between each run (default: 24 = once per day)",
    )
    parser.add_argument(
        "--run-once", dest="run_once", action="store_true",
        help="Run once and exit (useful for testing)",
    )
    parser.add_argument(
        "--out", default="data/links.jsonl",
        help="Output .jsonl file (default: data/links.jsonl)",
    )
    parser.add_argument(
        "--sites", nargs="+", default=None,
        choices=ALL_SITE_NAMES, metavar="SITE",
        help=f"Sites to include (default: all). Choices: {', '.join(ALL_SITE_NAMES)}",
    )
    parser.add_argument(
        "--date", default=None,
        help="Override date to fetch (YYYY-MM-DD); only used with --run-once",
    )
    args = parser.parse_args()

    cfg              = load_config()
    active_sites     = args.sites or ALL_SITE_NAMES
    out_path         = Path(args.out)
    interval_seconds = args.interval * 3600

    if args.run_once:
        log("Test run — vil kjøre én gang og avslutte.")
    else:
        log("Scheduler startet")
        log(f"  Aviser   : {', '.join(active_sites)}")
        log(f"  Intervall: hvert {args.interval} timer ({round(24 / args.interval, 1)}x per dag)")
        log(f"  Output   : {out_path}")
        log(f"  Trykk Ctrl+C for å stoppe når som helst")
    print()

    run = 1
    try:
        while True:
            log(f"--- Kjøring #{run} ---")
            run_cycle(cfg, active_sites, out_path, fetch_date=args.date if args.run_once else None)
            run += 1

            if args.run_once:
                log("--run-once flagg satt — avslutter.")
                break

            next_run = datetime.now() + timedelta(seconds=interval_seconds)
            log(
                f"Neste kjøring kl. {next_run.strftime('%Y-%m-%d %H:%M')} "
                f"(sover {args.interval} timer ...)\n"
            )
            time.sleep(interval_seconds)

    except KeyboardInterrupt:
        log("Stoppet av bruker (Ctrl+C). All innsamlet data er lagret.")
