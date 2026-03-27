"""
stats_links.py — Statistics, CSV logging, and Slack notifications for EventRegistry link collection.

Slack webhook URL is read from the SLACK_WEBHOOK_URL environment variable (set in .env).
"""

import csv
import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CSV_FIELDS  = ["timestamp", "run_type", "site", "links_collected", "links_skipped", "status", "error"]
RUN_MARKER  = Path("data/.current_run_links")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ---------------------------------------------------------------------------
# Run folders with timestamp
# ---------------------------------------------------------------------------

def create_run_folder() -> Path:
    ts     = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    folder = Path(f"data/runs_links/{ts}")
    folder.mkdir(parents=True, exist_ok=True)
    RUN_MARKER.parent.mkdir(parents=True, exist_ok=True)
    RUN_MARKER.write_text(str(folder), encoding="utf-8")
    print(f"  [run] Ny kjøringsmappe: {folder}/")
    return folder


def get_run_folder() -> Path:
    if RUN_MARKER.exists():
        folder = Path(RUN_MARKER.read_text(encoding="utf-8").strip())
        if folder.exists():
            return folder
    return create_run_folder()


# ---------------------------------------------------------------------------
# RunStats
# ---------------------------------------------------------------------------

class RunStats:
    def __init__(self, run_type: str):
        """run_type: 'test' or 'scheduled'"""
        self.run_type  = run_type
        self.timestamp = _now()
        self.sites: dict = {}
        self.global_error: str = ""

    def record(self, site: str, links: int, skipped: int = 0, error: str = None):
        self.sites[site] = {
            "links":   links,
            "skipped": skipped,
            "status":  "feil" if error else "ok",
            "error":   error or "",
        }

    def record_global_error(self, error: str):
        self.global_error = error

    @property
    def has_errors(self) -> bool:
        return bool(self.global_error) or any(
            d["status"] == "feil" for d in self.sites.values()
        )

    @property
    def total_links(self) -> int:
        return sum(d["links"] for d in self.sites.values())

    @property
    def total_skipped(self) -> int:
        return sum(d["skipped"] for d in self.sites.values())

    @property
    def failed_sites(self) -> list:
        return [s for s, d in self.sites.items() if d["status"] == "feil"]


# ---------------------------------------------------------------------------
# Print summary
# ---------------------------------------------------------------------------

def print_summary(stats: RunStats):
    width = 60
    print("\n" + "=" * width)
    print(f"  STATISTIKK  [{stats.run_type.upper()}]  {stats.timestamp}")
    print("=" * width)

    if stats.global_error:
        print(f"  GLOBAL FEIL: {stats.global_error}")
        print("=" * width + "\n")
        return

    print(f"  {'Avis':<28} {'Lenker':>8}   Status")
    print(f"  {'-'*28} {'-'*8}   {'-'*20}")

    for site, data in stats.sites.items():
        if data["status"] == "ok":
            status_str = "OK"
        else:
            short_err  = data["error"][:30] + "…" if len(data["error"]) > 30 else data["error"]
            status_str = f"FEIL: {short_err}"
        print(f"  {site:<28} {data['links']:>8}   {status_str}")

    print(f"  {'-'*28} {'-'*8}")
    print(f"  {'TOTALT':<28} {stats.total_links:>8}")
    if stats.total_skipped:
        print(f"  {'Hoppet over (duplikat)':<28} {stats.total_skipped:>8}")

    if stats.has_errors:
        print(f"\n  Aviser med feil: {', '.join(stats.failed_sites)}")

    print("=" * width + "\n")


# ---------------------------------------------------------------------------
# Save CSV
# ---------------------------------------------------------------------------

def save_csv(stats: RunStats):
    path = get_run_folder() / "stats_links.csv"
    write_header = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
        if stats.global_error:
            writer.writerow({
                "timestamp":       stats.timestamp,
                "run_type":        stats.run_type,
                "site":            "ALL",
                "links_collected": 0,
                "status":          "feil",
                "error":           stats.global_error,
            })
        else:
            for site, data in stats.sites.items():
                writer.writerow({
                    "timestamp":       stats.timestamp,
                    "run_type":        stats.run_type,
                    "site":            site,
                    "links_collected": data["links"],
                    "links_skipped":   data["skipped"],
                    "status":          data["status"],
                    "error":           data["error"],
                })
    print(f"  [stats] Lagret til {path}")


# ---------------------------------------------------------------------------
# Slack notification
# ---------------------------------------------------------------------------

def _post_to_slack(text: str):
    """Send a message to Slack via webhook. Reads URL from SLACK_WEBHOOK_URL env var."""
    webhook_url = os.getenv("SLACK_WEBHOOK_URL", "")
    if not webhook_url:
        print("  [slack] SLACK_WEBHOOK_URL ikke satt i .env — hopper over varsling.")
        return
    payload = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=10)
        print("  [slack] Melding sendt.")
    except Exception as exc:
        print(f"  [slack] Kunne ikke sende melding: {exc}")


def send_slack_stats(stats: RunStats):
    """Send statistics to Slack after every run (success or failure)."""
    if stats.global_error:
        text = (
            f":red_circle: *EventRegistry [{stats.run_type.upper()}]* — {stats.timestamp}\n"
            f"Global feil: `{stats.global_error}`"
        )
    else:
        linjer = "\n".join(
            f"  {'✅' if d['status'] == 'ok' else '❌'} {site}: {d['links']} lenker"
            + (f" _(feil: {d['error']})_" if d["status"] == "feil" else "")
            for site, d in stats.sites.items()
        )
        icon    = ":red_circle:" if stats.has_errors else ":white_check_mark:"
        skipped = f" _(+ {stats.total_skipped} duplikater hoppet over)_" if stats.total_skipped else ""
        text = (
            f"{icon} *EventRegistry [{stats.run_type.upper()}]* — {stats.timestamp}\n"
            f"Totalt: *{stats.total_links} lenker*{skipped}\n\n"
            f"{linjer}"
        )
    _post_to_slack(text)
