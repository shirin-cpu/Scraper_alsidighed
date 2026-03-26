"""
stats_links.py — Statistics, CSV logging, and error email for EventRegistry link collection.

Test mode  → errors emailed to: shirin@ogtal.dk
Scheduled  → errors emailed to: shirin@ogtal.dk + edin@ogtal.dk

SMTP credentials are read from environment variables (preferred) or config.yml:
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM
"""

import csv
import os
import smtplib
from datetime import datetime, timezone
from email.mime.text import MIMEText
from pathlib import Path

CSV_FIELDS   = ["timestamp", "run_type", "site", "links_collected", "status", "error"]
RUN_MARKER   = Path("data/.current_run_links")   # pointer to active run folder

TEST_RECIPIENTS       = ["shirin@ogtal.dk"]
SCHEDULED_RECIPIENTS  = ["shirin@ogtal.dk", "edin@ogtal.dk"]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ---------------------------------------------------------------------------
# Run folders with timestamp
# ---------------------------------------------------------------------------

def create_run_folder() -> Path:
    """
    Create a new timestamped folder for this run and register it
    as active in data/.current_run_links. Returns the Path.
    """
    ts     = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    folder = Path(f"data/runs_links/{ts}")
    folder.mkdir(parents=True, exist_ok=True)
    RUN_MARKER.parent.mkdir(parents=True, exist_ok=True)
    RUN_MARKER.write_text(str(folder), encoding="utf-8")
    print(f"  [run] Ny kjøringsmappe: {folder}/")
    return folder


def get_run_folder() -> Path:
    """Return active run folder, creating a new one if none is registered."""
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
        self.sites: dict = {}   # site -> {links, status, error}
        self.global_error: str = ""

    def record(self, site: str, links: int, error: str = None):
        self.sites[site] = {
            "links":  links,
            "status": "feil" if error else "ok",
            "error":  error or "",
        }

    def record_global_error(self, error: str):
        """Record an error that affects all sites (e.g. API failure)."""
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

    if stats.has_errors:
        print(f"\n  Aviser med feil: {', '.join(stats.failed_sites)}")

    print("=" * width + "\n")


# ---------------------------------------------------------------------------
# Save CSV
# ---------------------------------------------------------------------------

def save_csv(stats: RunStats):
    """Save one row per site to stats.csv in the active run folder."""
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
                    "status":          data["status"],
                    "error":           data["error"],
                })
    print(f"  [stats] Lagret til {path}")


# ---------------------------------------------------------------------------
# Send error email
# ---------------------------------------------------------------------------

def send_error_email(stats: RunStats, recipients: list, email_cfg: dict):
    """Send an error notification email if any site failed."""
    if not stats.has_errors:
        return

    smtp_host = os.getenv("SMTP_HOST", email_cfg.get("smtp_host", ""))
    smtp_port = int(os.getenv("SMTP_PORT", email_cfg.get("smtp_port", 587)))
    smtp_user = os.getenv("SMTP_USER", email_cfg.get("smtp_user", ""))
    smtp_pass = os.getenv("SMTP_PASSWORD", email_cfg.get("smtp_password", ""))
    from_addr = os.getenv("SMTP_FROM", email_cfg.get("smtp_from", smtp_user))

    if not smtp_host or not smtp_user:
        print("  [e-post] SMTP ikke konfigurert — hopper over varsling.")
        print("    Sett SMTP_HOST, SMTP_USER og SMTP_PASSWORD i .env eller config.yml")
        return

    lines = [
        f"EventRegistry scraper-feil [{stats.run_type}]",
        f"Tidspunkt: {stats.timestamp}",
        "",
    ]
    if stats.global_error:
        lines += ["Global feil:", f"  {stats.global_error}"]
    else:
        lines += ["Aviser med feil:"]
        for site in stats.failed_sites:
            lines.append(f"  {site}: {stats.sites[site]['error']}")
        lines += [
            "",
            f"Totalt hentet: {stats.total_links} lenker",
            f"Aviser OK: {', '.join(s for s, d in stats.sites.items() if d['status'] == 'ok') or 'ingen'}",
        ]

    subject_sites = stats.failed_sites or ["global feil"]
    msg = MIMEText("\n".join(lines), "plain", "utf-8")
    msg["Subject"] = f"[EventRegistry feil] {', '.join(subject_sites)} — {stats.timestamp}"
    msg["From"]    = from_addr
    msg["To"]      = ", ".join(recipients)

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.sendmail(from_addr, recipients, msg.as_string())
        print(f"  [e-post] Varsling sendt til: {', '.join(recipients)}")
    except Exception as exc:
        print(f"  [e-post] Kunne ikke sende e-post: {exc}")
