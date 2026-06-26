"""
deduplicate.py — Fjern duplikate rader fra articles CSV-filer.

Beholder kun siste ok-rad per URL. Feil-rader for URLer som senere
ble hentet vellykket fjernes. Feil-rader uten tilhørende ok-rad beholdes.

Bruk:
    python innsamling_tekst/deduplicate.py --folder data/runs_links/2026-04-30_per_site
    python innsamling_tekst/deduplicate.py --folder data/runs_links/2026-04-30_per_site --sites berlingske dr
"""

import argparse
import csv
from pathlib import Path


def deduplicate(folder: Path, sites: list = None):
    csv_files = sorted(folder.glob("*.csv"))
    csv_files = [f for f in csv_files if "_log" not in f.name and "test_" not in f.name]

    if sites:
        csv_files = [f for f in csv_files if f.stem in sites]

    for path in csv_files:
        rows = []
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
        except Exception as e:
            print(f"  {path.name}: kunne ikke lese — {e}")
            continue

        if not rows:
            continue

        # Bygg opp: url → siste ok-rad (eller siste feil-rad hvis ingen ok finnes)
        url_to_row: dict = {}
        for row in rows:
            url = row.get("url", "")
            if not url:
                continue
            existing = url_to_row.get(url)
            if existing is None:
                url_to_row[url] = row
            elif row.get("status") == "ok":
                url_to_row[url] = row
            elif existing.get("status") != "ok":
                url_to_row[url] = row

        deduped = list(url_to_row.values())
        original_count = len(rows)
        deduped_count  = len(deduped)
        removed        = original_count - deduped_count

        fieldnames = rows[0].keys()
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(deduped)

        ok   = sum(1 for r in deduped if r.get("status") == "ok")
        feil = sum(1 for r in deduped if r.get("status") != "ok")
        print(f"  {path.stem:<25} {original_count} → {deduped_count} rader "
              f"(fjernet {removed}) | ok:{ok} feil:{feil}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Dedupliser articles CSV-filer")
    parser.add_argument("--folder", required=True, help="Mappe med CSV-filer")
    parser.add_argument("--sites",  nargs="+", default=None, help="Kun disse aviser")
    args = parser.parse_args()

    folder = Path(args.folder)
    if not folder.exists():
        print(f"Finner ikke mappen: {folder}")
    else:
        print(f"\nDedupliserer {folder}\n")
        deduplicate(folder, sites=args.sites)
        print("\nFerdig.")
