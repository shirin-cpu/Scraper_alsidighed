"""
fetch_articles.py — Hent full artikkeltekst fra alle lenker i en CSV-fil.

Bruker requests for enkle sider og async Playwright (én nettleser per avis,
10 tabs parallelt) for betalingsmursider. Ekskluderer LIVE-kategorier.

Bruk:
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv --sites dr tv2
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv --limit 50
    python innsamling_tekst/fetch_articles.py --file data/merged_urls_15.4.csv --parallel 10
"""

import argparse
import asyncio
import csv
import queue as _queue
import re
import sys
import threading
import time as _time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).parent.parent))
from stats_links import get_run_folder

from verify import (
    fetch_article,
    extract_content,
    load_cookies,
    NEEDS_PLAYWRIGHT,
    SKIP_PATTERNS,
    LIVE_PATTERNS,
    _is_section_page,
    _check_paywall_from_soup,
    _is_live_blog,
)

USER_AGENT = "Academic research bot - representativity study (contact: shirin@ogtal.dk)"

CSV_FIELDS = [
    "site", "url", "title", "published_at", "author",
    "ingress", "full_text", "billeder", "tekst_lengde",
    "betalingsmur", "status", "feil", "parsed_at",
]

_PW_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
_PW_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled", "--disable-infobars",
    "--no-first-run", "--no-service-autorun",
    "--password-store=basic", "--disable-dev-shm-usage",
]
_PW_INIT = (
    "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
    "Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});"
    "Object.defineProperty(navigator,'languages',{get:()=>['da-DK','da','en-US','en']});"
    "window.chrome={runtime:{}};"
)
_PW_CTX_KW = dict(
    user_agent=_PW_UA,
    locale="da-DK",
    timezone_id="Europe/Copenhagen",
    viewport={"width": 1920, "height": 1080},
)

_BLOCK_DOMAINS = {
    "googletagmanager.com", "google-analytics.com", "doubleclick.net",
    "cdn.cxense.com", "cdn.piano.io", "adnami.io", "functions.adnami.io",
    "adnuntius.com", "relevant-digital.com", "seenthis.se",
    "consentcdn.cookiebot.com", "consent.cookiebot.com",
    "gemius.pl", "ebxcdn.com", "contimo.app", "prebid",
}

async def _block_resources(route, request):
    if any(d in request.url for d in _BLOCK_DOMAINS):
        await route.abort()
        return
    await route.continue_()


def _fmt_duration(seconds: float) -> str:
    h, m = divmod(int(seconds), 3600)
    m, s = divmod(m, 60)
    if h:
        return f"{h}t {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _playwright_stream(site: str, urls: list, n_parallel: int = 10):
    """
    Yield (url, html, is_paywalled, error) as each article is fetched.
    Launches one browser for the entire site, n_parallel tabs concurrently.
    Results arrive in completion order (not input order).
    """
    result_q = _queue.Queue()

    async def _run():
        from playwright.async_api import async_playwright

        session_path = Path(f"data/session_{site}.json")
        cookies = load_cookies(site)
        semaphore = asyncio.Semaphore(n_parallel)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=_PW_LAUNCH_ARGS)

            if session_path.exists():
                auth_ctx = await browser.new_context(
                    storage_state=str(session_path), **_PW_CTX_KW)
            else:
                auth_ctx = await browser.new_context(**_PW_CTX_KW)
                if cookies:
                    valid_ss = {"Strict", "Lax", "None"}
                    for c in cookies:
                        if c.get("sameSite") not in valid_ss:
                            c["sameSite"] = "None"
                    await auth_ctx.add_cookies(cookies)
            await auth_ctx.add_init_script(_PW_INIT)
            await auth_ctx.route("**/*", _block_resources)

            pub_ctx = await browser.new_context(**_PW_CTX_KW)
            await pub_ctx.add_init_script(_PW_INIT)
            await pub_ctx.route("**/*", _block_resources)

            async def fetch_one(url: str):
                fetch_url = url
                if site == "jyllands-posten" and fetch_url.startswith("https://www."):
                    fetch_url = fetch_url.replace("https://www.", "https://", 1)

                async with semaphore:
                    try:
                        page = await auth_ctx.new_page()
                        try:
                            await page.goto(fetch_url, wait_until="networkidle", timeout=30000)
                        except Exception:
                            try:
                                await page.wait_for_load_state("domcontentloaded", timeout=5000)
                            except Exception:
                                pass
                        html = ""
                        for _ in range(5):
                            try:
                                html = await page.content()
                                break
                            except Exception:
                                try:
                                    await page.wait_for_load_state("load", timeout=10000)
                                except Exception:
                                    await asyncio.sleep(2)
                        # Vent på at artikkelteksten er synlig i DOM-en
                        _ARTICLE_SELECTORS = (
                            '[class*="ArticleBody_paragraphNode"],'
                            '[class*="article-body"],'
                            '[class*="article__body"],'
                            '[class*="article-content"],'
                            '[class*="body-text"]'
                        )
                        try:
                            await page.wait_for_selector(
                                _ARTICLE_SELECTORS, timeout=15000)
                        except Exception:
                            pass
                        try:
                            html = await page.content()
                        except Exception:
                            pass
                        await page.close()

                        pub_page = await pub_ctx.new_page()
                        try:
                            await pub_page.goto(fetch_url, wait_until="networkidle", timeout=20000)
                        except Exception:
                            try:
                                await pub_page.wait_for_load_state("load", timeout=10000)
                            except Exception:
                                pass
                        pub_html = ""
                        for _ in range(5):
                            try:
                                pub_html = await pub_page.content()
                                break
                            except Exception:
                                try:
                                    await pub_page.wait_for_load_state("load", timeout=10000)
                                except Exception:
                                    await asyncio.sleep(2)
                        await pub_page.close()

                        is_pw = _check_paywall_from_soup(BeautifulSoup(pub_html, "html.parser"))
                        if is_pw:
                            m = re.search(r'"isPremium"\s*:\s*(true|false)', html, re.IGNORECASE)
                            if m and m.group(1).lower() == "false":
                                is_pw = False

                        result_q.put((url, html, is_pw, None))

                    except Exception as exc:
                        result_q.put((url, "", None, str(exc)))

            await asyncio.gather(*[fetch_one(u) for u in urls])
            result_q.put(None)  # sentinel

            await auth_ctx.close()
            await pub_ctx.close()
            await browser.close()

    threading.Thread(target=lambda: asyncio.run(_run()), daemon=True).start()

    while True:
        item = result_q.get()
        if item is None:
            break
        yield item


def fetch_articles(links_csv: Path, out_path: Path, sites: list = None,
                   rate: float = 1.0, limit: int = None, n: int = None,
                   n_parallel: int = 10):
    if not links_csv.exists():
        print(f"Finner ikke {links_csv}")
        return

    with open(links_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # Normaliser kolonnenavn og fjern mellomrom fra URLs
    for row in rows:
        if "source" in row and "site" not in row:
            row["site"] = row["source"]
        if "url" in row:
            row["url"] = row["url"].strip()

    # Tillat kun artikkeler, debatt og oppskrifter
    _ALLOWED = {"ARTICLE", "DEBATE", "RECIPE"}
    rows = [r for r in rows if r.get("category", "").upper() in _ALLOWED]
    rows = [r for r in rows if not any(p in r.get("url", "") for p in SKIP_PATTERNS + LIVE_PATTERNS)]
    rows = [r for r in rows if not _is_section_page(r.get("url", ""))]

    if sites:
        rows = [r for r in rows if r.get("site") in sites]

    if limit:
        rows = rows[:limit]

    if n:
        by_site: dict = {}
        for row in rows:
            by_site.setdefault(row.get("site", ""), []).append(row)
        rows = [row for site_rows in by_site.values() for row in site_rows[:n]]

    total     = len(rows)
    sites_str = f" (aviser: {', '.join(sites)})" if sites else ""
    print(f"\n  {total} lenker å hente{sites_str}")

    # Last allerede hentede URLs
    out_path.parent.mkdir(parents=True, exist_ok=True)
    already_done = set()
    if out_path.exists():
        with open(out_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if not row.get("url"):
                    continue
                if row.get("status") != "ok":
                    continue
                # Re-hent ok-artikler uten tekst og uten betalingsmur
                if int(row.get("tekst_lengde") or 0) == 0 and row.get("betalingsmur") != "ja":
                    continue
                already_done.add(row["url"])

    write_header = not out_path.exists()
    timestamp    = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    new_count  = 0
    done_count = 0
    start_time = _time.monotonic()

    with open(out_path, "a", newline="", encoding="utf-8") as out_f:
        writer = csv.DictWriter(out_f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()
            out_f.flush()

        sites_in_rows = dict()
        for row in rows:
            sites_in_rows.setdefault(row.get("site", ""), []).append(row)

        for site, site_rows in sites_in_rows.items():

            # ── Playwright-sider: én nettleser, N tabs parallelt ───────────
            if site in NEEDS_PLAYWRIGHT:
                pending = [r for r in site_rows if r.get("url", "") not in already_done]
                skipped = len(site_rows) - len(pending)
                if skipped:
                    done_count += skipped
                    print(f"  [{site}] {skipped} allerede hentet, hopper over")

                if not pending:
                    continue

                pending_urls = [r.get("url", "") for r in pending]
                fetched = 0
                print(f"\n  [{site}] Starter {len(pending_urls)} artikler "
                      f"({n_parallel} tabs parallelt)\n")

                for url, html, is_paywalled, error in _playwright_stream(
                        site, pending_urls, n_parallel):
                    done_count += 1
                    fetched += 1
                    elapsed   = _time.monotonic() - start_time
                    per_art   = elapsed / done_count if done_count else 0
                    remaining = per_art * (total - done_count)
                    eta_str   = _fmt_duration(remaining) if done_count > 1 else "?"
                    print(f"  [{site} {fetched}/{len(pending_urls)}] "
                          f"({done_count}/{total} totalt | "
                          f"gått: {_fmt_duration(elapsed)} | "
                          f"gjenstår ca: {eta_str})")
                    print(f"    {url[:90]}")

                    feil   = ""
                    status = "ok"
                    content = {"title": "", "ingress": "", "full_text": "", "author": "",
                               "published_at": "", "billeder": "", "paywall": False}

                    if error:
                        feil   = error
                        status = "feil"
                        print(f"    FEIL: {error}")
                    else:
                        try:
                            soup = BeautifulSoup(html, "html.parser")
                            _og_type = soup.find("meta", attrs={"property": "og:type"})
                            if _og_type and "video" in _og_type.get("content", "").lower():
                                print(f"    VIDEO: hoppes over")
                                done_count -= 1
                                continue
                            if _is_live_blog(soup):
                                print(f"    LIVEBLOG: hoppes over")
                                done_count -= 1
                                continue
                            content = extract_content(soup)
                            if is_paywalled is not None:
                                content["paywall"] = is_paywalled
                            if not content["full_text"] and not content["paywall"]:
                                feil   = "tom tekst"
                                status = "feil"
                                print(f"    TOM TEKST: ingen tekst hentet (ikke betalingsmur)")
                        except Exception as exc:
                            feil   = str(exc)
                            status = "feil"
                            print(f"    FEIL: {exc}")

                    writer.writerow({
                        "site":         site,
                        "url":          url,
                        "title":        content["title"][:150],
                        "published_at": content["published_at"],
                        "author":       content["author"],
                        "ingress":      content["ingress"],
                        "full_text":    content["full_text"],
                        "billeder":     content["billeder"],
                        "tekst_lengde": len(content["full_text"].split()),
                        "betalingsmur": "ja" if content["paywall"] else "nei",
                        "status":       status,
                        "feil":         feil,
                        "parsed_at":    timestamp,
                    })
                    out_f.flush()
                    already_done.add(url)
                    if status == "ok":
                        new_count += 1

            # ── Requests-sider ─────────────────────────────────────────────
            else:
                session = requests.Session()
                session.headers["User-Agent"] = USER_AGENT
                cookies = load_cookies(site)
                if cookies:
                    session.cookies.update(cookies)

                for i, row in enumerate(site_rows, 1):
                    url = row.get("url", "")

                    if url in already_done:
                        done_count += 1
                        print(f"  [{site}] (allerede hentet) {url[:80]}")
                        continue

                    done_count += 1
                    elapsed   = _time.monotonic() - start_time
                    per_art   = elapsed / done_count if done_count else 0
                    remaining = per_art * (total - done_count)
                    eta_str   = _fmt_duration(remaining) if done_count > 1 else "?"
                    print(f"  [{site} {i}/{len(site_rows)}] "
                          f"({done_count}/{total} totalt | "
                          f"gått: {_fmt_duration(elapsed)} | "
                          f"gjenstår ca: {eta_str})")
                    print(f"    {url[:90]}")

                    feil   = ""
                    status = "ok"
                    try:
                        soup = fetch_article(url, session, rate=rate)
                        _og_type = soup.find("meta", attrs={"property": "og:type"})
                        if _og_type and "video" in _og_type.get("content", "").lower():
                            print(f"    VIDEO: hoppes over")
                            done_count -= 1
                            continue
                        if _is_live_blog(soup):
                            print(f"    LIVEBLOG: hoppes over")
                            done_count -= 1
                            continue
                        content = extract_content(soup)
                        is_paywalled = None
                        if not content["full_text"] and not content["paywall"]:
                            feil   = "tom tekst"
                            status = "feil"
                            print(f"    TOM TEKST: ingen tekst hentet (ikke betalingsmur)")
                    except Exception as exc:
                        feil   = str(exc)
                        status = "feil"
                        content = {"title": "", "ingress": "", "full_text": "",
                                   "author": "", "published_at": "", "billeder": "",
                                   "paywall": False}
                        print(f"    FEIL: {exc}")

                    writer.writerow({
                        "site":         site,
                        "url":          url,
                        "title":        content["title"][:150],
                        "published_at": content["published_at"],
                        "author":       content["author"],
                        "ingress":      content["ingress"],
                        "full_text":    content["full_text"],
                        "billeder":     content["billeder"],
                        "tekst_lengde": len(content["full_text"].split()),
                        "betalingsmur": "ja" if content["paywall"] else "nei",
                        "status":       status,
                        "feil":         feil,
                        "parsed_at":    timestamp,
                    })
                    out_f.flush()
                    if status == "ok":
                        new_count += 1

    total_time = _time.monotonic() - start_time
    print(f"\n  Ferdig — {new_count} nye artikler på {_fmt_duration(total_time)}")
    print(f"  Lagret til {out_path}")


def _run_per_site(links_csv: Path, folder: Path, rate: float, n: int = None,
                  n_parallel: int = 10, sites: list = None):
    """Spawn one subprocess per site, each writing to its own CSV + log file."""
    import subprocess

    # Determine sites from CSV if not specified
    if not sites:
        with open(links_csv, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            if "source" in r and "site" not in r:
                r["site"] = r["source"]
        _ALLOWED = {"ARTICLE", "DEBATE", "RECIPE"}
        rows = [r for r in rows if r.get("category", "").upper() in _ALLOWED]
        sites = sorted(set(r["site"] for r in rows if r.get("site")))

    folder.mkdir(parents=True, exist_ok=True)
    print(f"\n  Starter {len(sites)} aviser parallelt → {folder}\n")

    procs = []
    for site in sites:
        out_csv  = folder / f"{site}.csv"
        log_path = folder / f"{site}_log.txt"
        log_f    = open(log_path, "w", encoding="utf-8")
        cmd = [
            sys.executable, __file__,
            "--file", str(links_csv),
            "--out",  str(out_csv),
            "--sites", site,
            "--rate",  str(rate),
            "--parallel", str(n_parallel),
        ]
        if n:
            cmd += ["--n", str(n)]
        p = subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT)
        procs.append((site, p, log_f))
        print(f"  [{site}] startet (PID {p.pid})")

    print()
    for site, p, log_f in procs:
        p.wait()
        log_f.close()
        print(f"  [{site}] ferdig (exit {p.returncode})")

    print(f"\n  Alle aviser ferdig → {folder}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Hent artikkeltekst fra links.csv")
    parser.add_argument("--file",     default=None, help="Sti til CSV-fil med lenker")
    parser.add_argument("--out",      default=None, help="Sti til output CSV")
    parser.add_argument("--sites",    nargs="+", default=None, help="Aviser å hente")
    parser.add_argument("--rate",     type=float, default=1.0,  help="Sekunder mellom requests")
    parser.add_argument("--limit",    type=int,   default=None, help="Maks antall artikler totalt")
    parser.add_argument("--n",        type=int,   default=None, help="Maks antall artikler per avis")
    parser.add_argument("--parallel", type=int,   default=10,   help="Antall parallelle tabs for Playwright (standard: 10)")
    parser.add_argument("--per-site", action="store_true",      help="Kjør alle aviser parallelt, én CSV per avis")
    args = parser.parse_args()

    links_csv = Path(args.file) if args.file else get_run_folder() / "links.csv"

    if args.per_site:
        from datetime import datetime as _dt
        folder = Path("data/runs_links") / (_dt.now().strftime("%Y-%m-%d_%H-%M-%S") + "_per_site")
        _run_per_site(links_csv, folder, rate=args.rate, n=args.n,
                      n_parallel=args.parallel, sites=args.sites)
    else:
        out_path = Path(args.out) if args.out else get_run_folder() / "articles.csv"
        fetch_articles(links_csv, out_path, sites=args.sites, rate=args.rate,
                       limit=args.limit, n=args.n, n_parallel=args.parallel)
