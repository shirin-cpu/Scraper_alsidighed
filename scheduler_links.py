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
    --run-once         Run once and exit
    --at HH:MM         Wait until this time today, run once as a test, then exit
    --out FILE         Output .jsonl file (default: data/links.jsonl)
    --sites SITE ...   Fetch only specific sites (default: all 9)
    --date DATE        Override date to fetch (YYYY-MM-DD)
"""

import argparse
import csv
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

from fetch_links import fetch_links, ALL_SITE_NAMES
from stats_links import (
    RunStats,
    create_run_folder,
    get_run_folder,
    print_summary,
    save_csv,
    send_slack_stats,
)
from verify import run_verify


BACKUP_DIR_OVERSIGT   = Path("/Users/shirinbagheri/Library/CloudStorage/OneDrive-ANTAL/ogtal-project - Dokumenter/1. Projects/Slots- og Kulturstyrelsen/Alsidighed i medierne/Data/Rådata/01_artikel_oversigt")
BACKUP_DIR_FULDTEKST  = Path("/Users/shirinbagheri/Library/CloudStorage/OneDrive-ANTAL/ogtal-project - Dokumenter/1. Projects/Slots- og Kulturstyrelsen/Alsidighed i medierne/Data/Rådata/02_artikel_fuldtekst")

LINKS_CSV_FIELDS = ["url", "site", "title", "published_at", "lang", "collected_at"]
SEEN_URLS_FILE   = Path("data/seen_urls.txt")


def _load_seen_urls() -> set:
    if not SEEN_URLS_FILE.exists():
        return set()
    return set(SEEN_URLS_FILE.read_text(encoding="utf-8").splitlines())


def _save_seen_urls(new_urls: list):
    SEEN_URLS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_URLS_FILE, "a", encoding="utf-8") as f:
        for url in new_urls:
            f.write(url + "\n")


def _copy_file_to(src: Path, dest_dir: Path):
    """Copy a single file into dest_dir/run_folder_name/, creating dirs as needed."""
    if not src.exists():
        return
    dest = dest_dir / src.parent.name
    dest.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, dest / src.name)
        log(f"  [backup] {src.name} → {dest}/")
    except Exception as exc:
        log(f"  [backup] Feil ved kopiering av {src.name}: {exc}")


def _copy_to_backup(run_folder: Path):
    """
    Copy run folder contents to OneDrive:
      links.csv + stats_links.csv → 01_artikel_oversigt/<run>/
      verify_stats.csv            → 02_artikel_fuldtekst/<run>/
    """
    for filename in ["links.csv", "links.jsonl", "stats_links.csv"]:
        _copy_file_to(run_folder / filename, BACKUP_DIR_OVERSIGT)

    _copy_file_to(run_folder / "verify_stats.csv", BACKUP_DIR_FULDTEKST)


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

def run_cycle(cfg: dict, active_sites: list, fetch_date: str = None, run_type: str = "scheduled"):
    api_key = os.getenv("EVENTREGISTRY_API_KEY", cfg.get("api_key", "4ee3818e-96db-45e4-b50d-5b28680909cf"))

    if not fetch_date:
        fetch_date = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")

    log(f"=== Innsamlingssyklus starter — dato: {fetch_date} ===")
    create_run_folder()
    run_stats = RunStats(run_type)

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
            count   = per_site_counts.get(site, 0)
            skipped = skipped_per_site.get(site, 0)
            new_count = sum(1 for r in new_records if r["site"] == site)
            error   = None if count > 0 else "0 lenker hentet"
            run_stats.record(site, new_count, skipped=skipped, error=error)

    # Deduplicate against previously seen URLs
    seen_urls = _load_seen_urls()
    new_records = [r for r in records if r["url"] not in seen_urls]
    skipped_total = len(records) - len(new_records)
    if skipped_total:
        log(f"  {skipped_total} lenker allerede sett — hoppes over.")

    # Count skipped per site
    skipped_per_site: dict = {}
    for r in records:
        if r["url"] in seen_urls:
            skipped_per_site[r["site"]] = skipped_per_site.get(r["site"], 0) + 1

    # Save links to run folder as both JSONL and CSV
    run_folder = get_run_folder()
    if new_records:
        # JSONL
        links_jsonl_path = run_folder / "links.jsonl"
        with open(links_jsonl_path, "w", encoding="utf-8") as f:
            for r in new_records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        # CSV
        links_csv_path = run_folder / "links.csv"
        with open(links_csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=LINKS_CSV_FIELDS)
            writer.writeheader()
            writer.writerows(new_records)
        _save_seen_urls([r["url"] for r in new_records])
        log(f"  {len(new_records)} nye lenker skrevet til {run_folder}/")
    else:
        log("  Ingen nye lenker å lagre.")

    log(f"=== Syklus ferdig — {len(new_records)} nye lenker i {run_folder}/ ===")

    print_summary(run_stats)
    save_csv(run_stats)

    # Verify 3 URLs per site and save to run folder
    run_verify(links_csv=run_folder / "links.csv")

    send_slack_stats(run_stats)

    # Copy run folder to OneDrive backup
    _copy_to_backup(run_folder)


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
        "--sites", nargs="+", default=None,
        choices=ALL_SITE_NAMES, metavar="SITE",
        help=f"Sites to include (default: all). Choices: {', '.join(ALL_SITE_NAMES)}",
    )
    parser.add_argument(
        "--at", default=None, metavar="HH:MM",
        help="Vent til dette tidspunktet i dag, kjør én gang som test og avslutt (f.eks. --at 11:15)",
    )
    parser.add_argument(
        "--date", default=None,
        help="Override date to fetch (YYYY-MM-DD)",
    )
    args = parser.parse_args()

    cfg              = load_config()
    active_sites     = args.sites or ALL_SITE_NAMES
    interval_seconds = args.interval * 3600

    # --- --at HH:MM: vent til gitt tidspunkt, kjør én gang som test ---
    if args.at:
        try:
            target = datetime.strptime(args.at, "%H:%M").replace(
                year=datetime.now().year,
                month=datetime.now().month,
                day=datetime.now().day,
            )
        except ValueError:
            log(f"Ugyldig tidsformat '{args.at}' — bruk HH:MM, f.eks. --at 11:15")
            raise SystemExit(1)

        now = datetime.now()
        wait_seconds = (target - now).total_seconds()
        if wait_seconds < 0:
            log(f"Kl. {args.at} er allerede passert i dag.")
            raise SystemExit(1)

        log(f"Venter til kl. {args.at} ({int(wait_seconds // 60)} min) — testkjøring.")
        log("Trykk Ctrl+C for å avbryte.")
        try:
            time.sleep(wait_seconds)
        except KeyboardInterrupt:
            log("Avbrutt.")
            raise SystemExit(0)

        log(f"--- Testkjøring kl. {args.at} ---")
        run_cycle(cfg, active_sites, fetch_date=args.date, run_type="test")
        log("Testkjøring ferdig — avslutter.")
        raise SystemExit(0)

    # --- Vanlig modus ---
    if args.run_once:
        log("Kjører én gang og avslutter.")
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
            run_cycle(cfg, active_sites, fetch_date=args.date if args.run_once else None)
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
