"""
export.py — Export collected source data to Excel and optionally SQLite.

Reads source_mentions.csv (written by extract_sources.py) and articles.jsonl
(written by any site downloader) and produces:
  - data/exports/source_mentions.xlsx   (easy to open in Excel)
  - data/exports/db.sqlite              (optional — useful for SQL queries)

The Excel file contains one sheet per news site so you can compare them.

Usage:
    python -m analyzer.export                  # Excel + SQLite + summary
    python -m analyzer.export --no-sqlite      # Excel + summary only
    python -m analyzer.export --summary        # print summary only
"""

import argparse
import json
import sqlite3
from pathlib import Path

import pandas as pd
import yaml


def _load_config():
    try:
        return yaml.safe_load(open("config.yml"))
    except FileNotFoundError:
        return {}


# ---------------------------------------------------------------------------
# SQLite export
# ---------------------------------------------------------------------------

def export_sqlite(exports_dir: Path, articles_path: Path):
    db_path       = exports_dir / "db.sqlite"
    mentions_path = exports_dir / "source_mentions.csv"

    if not mentions_path.exists():
        print("[export] source_mentions.csv not found — run extract_sources first.")
        return
    if not articles_path.exists():
        print(f"[export] {articles_path} not found — run a downloader first.")
        return

    print(f"[export] Building SQLite database -> {db_path}")
    conn = sqlite3.connect(db_path)

    # --- articles table ---
    articles = []
    with open(articles_path) as f:
        for line in f:
            try:
                a = json.loads(line)
                articles.append({
                    "article_id":   a.get("article_id", ""),
                    "source_site":  a.get("source", "ukendt"),
                    "url":          a.get("url", ""),
                    "headline":     a.get("headline", ""),
                    "published_at": a.get("published_at", ""),
                    "section":      a.get("section", ""),
                    "authors":      ", ".join(a.get("authors", [])),
                    "ingress":      a.get("ingress", ""),
                })
            except json.JSONDecodeError:
                pass

    pd.DataFrame(articles).to_sql("articles", conn, if_exists="replace", index=False)
    print(f"  articles table:        {len(articles)} rows")

    # --- source_mentions table ---
    mentions_df = pd.read_csv(mentions_path)
    mentions_df.to_sql("source_mentions", conn, if_exists="replace", index=False)
    print(f"  source_mentions table: {len(mentions_df)} rows")

    # --- Analysis views ---
    conn.execute("DROP VIEW IF EXISTS gender_by_site_and_section")
    conn.execute("""
        CREATE VIEW gender_by_site_and_section AS
        SELECT
            a.source_site,
            a.section,
            m.gender,
            COUNT(*)                     AS num_sources,
            COUNT(DISTINCT m.article_id) AS num_articles
        FROM source_mentions m
        JOIN articles a ON m.article_id = a.article_id
        GROUP BY a.source_site, a.section, m.gender
        ORDER BY a.source_site, a.section, m.gender
    """)

    conn.execute("DROP VIEW IF EXISTS gender_by_site")
    conn.execute("""
        CREATE VIEW gender_by_site AS
        SELECT
            a.source_site,
            m.gender,
            COUNT(*)                     AS num_sources,
            COUNT(DISTINCT m.article_id) AS num_articles
        FROM source_mentions m
        JOIN articles a ON m.article_id = a.article_id
        GROUP BY a.source_site, m.gender
        ORDER BY a.source_site, m.gender
    """)

    conn.execute("DROP VIEW IF EXISTS top_sources")
    conn.execute("""
        CREATE VIEW top_sources AS
        SELECT
            person_name,
            gender,
            organization,
            COUNT(*)                     AS num_mentions,
            COUNT(DISTINCT article_id)   AS num_articles
        FROM source_mentions
        GROUP BY person_name
        ORDER BY num_articles DESC
    """)

    conn.commit()
    conn.close()
    print(f"[export] Done. Views: gender_by_site, gender_by_site_and_section, top_sources")


# ---------------------------------------------------------------------------
# Excel export — one sheet per news site
# ---------------------------------------------------------------------------

def export_excel(exports_dir: Path):
    mentions_path = exports_dir / "source_mentions.csv"
    xlsx_path     = exports_dir / "source_mentions.xlsx"

    if not mentions_path.exists():
        print("[export] source_mentions.csv not found — skipping Excel export.")
        return

    df = pd.read_csv(mentions_path)

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        # Sheet 1: all sites combined
        df.to_excel(writer, sheet_name="Alle_medier", index=False)

        # One sheet per site
        if "source_site" in df.columns:
            for site in sorted(df["source_site"].dropna().unique()):
                sheet_name = site[:31]  # Excel sheet names max 31 chars
                df[df["source_site"] == site].to_excel(writer, sheet_name=sheet_name, index=False)

    print(f"[export] Excel file written -> {xlsx_path}")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def print_summary(exports_dir: Path, articles_path: Path):
    mentions_path = exports_dir / "source_mentions.csv"

    if not mentions_path.exists() or not articles_path.exists():
        print("[export] No data yet — run a downloader and extract_sources first.")
        return

    num_articles = sum(1 for _ in open(articles_path))
    df = pd.read_csv(mentions_path)

    print("\n=== Collection summary ===")
    print(f"  Articles collected : {num_articles}")
    print(f"  Source mentions    : {len(df)}")
    print(f"  Unique sources     : {df['person_name'].nunique()}")

    if "source_site" in df.columns:
        print("\nArticles per news site:")
        # Count articles per site from the JSONL
        site_counts = {}
        with open(articles_path) as f:
            for line in f:
                try:
                    a = json.loads(line)
                    site = a.get("source", "ukendt")
                    site_counts[site] = site_counts.get(site, 0) + 1
                except Exception:
                    pass
        for site, count in sorted(site_counts.items()):
            print(f"    {site:<20} {count} articles")

        print("\nSource mentions per news site:")
        print(df.groupby("source_site")[["person_name"]].count().rename(
            columns={"person_name": "mentions"}).to_string())

    print("\nGender breakdown (all sites):")
    print(df["gender"].value_counts().to_string())

    if "source_site" in df.columns:
        print("\nGender breakdown per site:")
        pivot = df.groupby(["source_site", "gender"]).size().unstack(fill_value=0)
        print(pivot.to_string())

    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    cfg = _load_config()

    parser = argparse.ArgumentParser(
        description="Export source_mentions to Excel and print summary")
    parser.add_argument("--in",       dest="articles", default="data/articles.jsonl",
                        help="Path to articles.jsonl (default: data/articles.jsonl)")
    parser.add_argument("--out",      default=cfg.get("exports_dir", "data/exports"),
                        help="Output directory (default: data/exports)")
    parser.add_argument("--no-sqlite", dest="no_sqlite", action="store_true")
    parser.add_argument("--summary",  action="store_true", help="Print summary only")
    args = parser.parse_args()

    out_dir      = Path(args.out)
    articles_path = Path(args.articles)

    if args.summary:
        print_summary(out_dir, articles_path)
    else:
        if not args.no_sqlite and cfg.get("export_sqlite", True):
            export_sqlite(out_dir, articles_path)
        export_excel(out_dir)
        print_summary(out_dir, articles_path)
