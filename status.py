"""
status.py — Vis progresjon per avis for pågående fetch_articles-kjøring.

Støtter både enkelt articles.csv og per-site-mapper (én CSV per avis).

Bruk:
    python status.py
    python status.py --file data/merged_urls_19.05.csv
"""

import argparse
import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from innsamling_tekst.verify import SKIP_PATTERNS, LIVE_PATTERNS, _is_section_page

_ALLOWED = {"ARTICLE", "DEBATE", "RECIPE"}


def _fmt(seconds: float) -> str:
    h, m = divmod(int(seconds), 3600)
    m, s = divmod(m, 60)
    if h:
        return f"{h}t {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _load_done_rows(run_dir: Path) -> dict:
    """Load done rows per site. Handles both articles.csv and per-site {site}.csv."""
    by_site: dict = {}

    single = run_dir / "articles.csv"
    if single.exists():
        with open(single, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                by_site.setdefault(r["site"], []).append(r)
        return by_site

    for csv_path in run_dir.glob("*.csv"):
        if csv_path.stem.endswith("_live") or csv_path.stem == "verify_stats":
            continue
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if rows and "site" in rows[0]:
            site = rows[0]["site"]
            by_site.setdefault(site, []).extend(rows)

    return by_site


def _find_run_dir():
    """Return the most recent run folder that has at least one CSV with article data."""
    for d in sorted(Path("data/runs_links").glob("*"), reverse=True):
        if not d.is_dir():
            continue
        if (d / "articles.csv").exists():
            return d
        if any(p for p in d.glob("*.csv")
               if not p.stem.endswith("_live") and p.stem != "verify_stats"):
            return d
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default="data/merged_urls_19.05.csv")
    args = parser.parse_args()

    links_csv = Path(args.file)
    if not links_csv.exists():
        print(f"Finner ikke {links_csv}")
        return

    # Total per avis etter samme filtrering som fetch_articles.py
    with open(links_csv, newline="", encoding="utf-8") as f:
        all_rows = list(csv.DictReader(f))
    for r in all_rows:
        if "source" in r and "site" not in r:
            r["site"] = r["source"]
    filtered = [r for r in all_rows if r.get("category", "").upper() in _ALLOWED]
    filtered = [r for r in filtered if not any(p in r.get("url", "") for p in SKIP_PATTERNS + LIVE_PATTERNS)]
    filtered = [r for r in filtered if not _is_section_page(r.get("url", ""))]

    total_per_site: dict = {}
    for r in filtered:
        total_per_site.setdefault(r.get("site", ""), 0)
        total_per_site[r["site"]] += 1

    run_dir = _find_run_dir()
    if not run_dir:
        print("Ingen run-mappe med artikler funnet i data/runs_links/")
        return

    print(f"Run: {run_dir.name}\n")

    by_site   = _load_done_rows(run_dir)
    now       = datetime.now(timezone.utc)
    total_done = sum(len(v) for v in by_site.values())
    total_all  = sum(total_per_site.values())

    for site in sorted(total_per_site):
        site_rows = by_site.get(site, [])
        done      = len(site_rows)
        total     = total_per_site[site]

        if not site_rows:
            print(f"  {site:<22} Ikke startet")
            continue

        # parsed_at is a batch timestamp (same value for all rows in one subprocess).
        # Use it as start time; use CSV mtime as the live "last written" time.
        start_ts = None
        for r in site_rows:
            try:
                start_ts = datetime.fromisoformat(r["parsed_at"].replace(" UTC", "+00:00"))
                break
            except Exception:
                pass

        if not start_ts:
            print(f"  {site:<22} {done}/{total} (ingen tidsstempel)")
            continue

        csv_candidates = list(run_dir.glob(f"{site}.csv")) + [run_dir / "articles.csv"]
        csv_mtime = None
        for cp in csv_candidates:
            if cp.exists():
                csv_mtime = datetime.fromtimestamp(cp.stat().st_mtime, tz=timezone.utc)
                break

        last_ts    = csv_mtime if csv_mtime else now
        elapsed    = (last_ts - start_ts).total_seconds()
        since_last = (now - last_ts).total_seconds()

        if done >= total or since_last > 180:
            new_count = sum(1 for r in site_rows if r.get("status") == "ok")
            print(f"  {site:<22} Ferdig — {new_count} nye artikler på {_fmt(elapsed)}")
        else:
            rate      = elapsed / done if done else 0
            remaining = rate * (total - done)
            print(f"  {site:<22} [{site} {done}/{total}] "
                  f"(gått: {_fmt(elapsed)} | gjenstår ca: {_fmt(remaining)})")

    print(f"\n  Totalt: {total_done}/{total_all} artikler hentet")


if __name__ == "__main__":
    main()
