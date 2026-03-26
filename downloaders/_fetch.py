"""
_fetch.py — Shared HTTP fetcher used by all site-specific downloaders.

Fetches URLs with rate-limiting, exponential-backoff retries, and a local
HTML cache so pages are never re-downloaded on subsequent runs.
"""

import hashlib
import time
from pathlib import Path

import requests


def article_id(url: str) -> str:
    """Return a stable MD5 hex-string that uniquely identifies a URL."""
    return hashlib.md5(url.encode()).hexdigest()


class RateLimitedFetcher:
    """
    HTTP fetcher with:
      - rate limiting (pause between requests)
      - local HTML cache (never re-fetches a page already on disk)
      - exponential backoff on errors
    """

    def __init__(
        self,
        rate_limit: float = 1.0,
        max_retries: int = 3,
        backoff_factor: float = 2.0,
        user_agent: str = "Academic research bot",
        cache_dir: str = "data/raw_html",
    ):
        self.rate_limit = rate_limit
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.cache_dir = Path(cache_dir)
        self._last_request_time = 0.0

        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})

    def _wait_for_rate_limit(self):
        elapsed = time.time() - self._last_request_time
        if elapsed < self.rate_limit:
            time.sleep(self.rate_limit - elapsed)
        self._last_request_time = time.time()

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / f"{article_id(url)}.html"

    def is_cached(self, url: str) -> bool:
        return self._cache_path(url).exists()

    def fetch(self, url: str) -> str:
        """
        Return the HTML for *url*.
        Serves from disk cache if available; otherwise downloads and caches.
        Raises RuntimeError if all retries are exhausted.
        """
        cache_path = self._cache_path(url)

        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8")

        for attempt in range(self.max_retries):
            try:
                self._wait_for_rate_limit()
                response = self.session.get(url, timeout=15)
                response.raise_for_status()
                html = response.text

                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(html, encoding="utf-8")
                return html

            except Exception as exc:
                wait = self.backoff_factor ** attempt * self.rate_limit
                print(f"  [fetch] attempt {attempt + 1}/{self.max_retries} failed: {exc}")
                if attempt < self.max_retries - 1:
                    print(f"  [fetch] retrying in {wait:.1f}s ...")
                    time.sleep(wait)

        raise RuntimeError(f"Failed to fetch {url} after {self.max_retries} attempts")

    def fetch_all(self, urls: list) -> dict:
        """Fetch a list of URLs. Returns {url: html}. Errors are printed but do not stop the loop."""
        results = {}
        for i, url in enumerate(urls):
            cached = self.is_cached(url)
            print(f"[{i + 1}/{len(urls)}] {'(cached) ' if cached else ''}{url}")
            try:
                results[url] = self.fetch(url)
            except RuntimeError as exc:
                print(f"  ERROR: {exc}")
        return results
