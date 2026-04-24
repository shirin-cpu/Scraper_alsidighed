"""
save_session.py — Log ind manuelt og gem session til brug i verify og fetch.

Åbner en synlig browser, lader dig logge ind, og gemmer den fulde session
(inkl. HttpOnly cookies) til data/session_<site>.json.

Brug:
    python innsamling_tekst/save_session.py --site jyllands-posten
    python innsamling_tekst/save_session.py --site politiken
    python innsamling_tekst/save_session.py --site berlingske
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

SITE_URLS = {
    "jyllands-posten":    "https://jyllands-posten.dk",
    "politiken":          "https://politiken.dk",
    "berlingske":         "https://berlingske.dk",
    "bt":                 "https://bt.dk",
    "information":        "https://information.dk",
    "kristeligt-dagblad": "https://kristeligt-dagblad.dk",
    "ekstrabladet":       "https://ekstrabladet.dk",
}


def save_session(site: str):
    from playwright.sync_api import sync_playwright

    url = SITE_URLS.get(site)
    if not url:
        print(f"Ukjent site: {site}. Velg blant: {', '.join(SITE_URLS.keys())}")
        return

    out_path = Path(f"data/session_{site}.json")

    print(f"\n  Åpner browser for {site} ...")
    print(f"  1. Log inn med ditt abonnement")
    print(f"  2. Åpne en artikkel og bekreft at du ser full tekst")
    print(f"  3. Trykk Enter her i terminalen for å lagre session\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(url, timeout=30000)

        input("  Trykk Enter når du er logget inn og ser full artikkeltekst ...")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(out_path))
        browser.close()

    print(f"\n  Session lagret til {out_path}")
    print(f"  verify.py og fetch_articles.py vil nå bruke denne automatisk for {site}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Lagre innlogget session for en avis")
    parser.add_argument("--site", required=True, choices=list(SITE_URLS.keys()),
                        help="Avis å logge inn på")
    args = parser.parse_args()
    save_session(args.site)
