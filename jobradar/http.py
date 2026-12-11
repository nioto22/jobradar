"""Client HTTP « poli » : User-Agent identifiable, délai par domaine, retries, respect de robots.txt."""
from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

log = logging.getLogger(__name__)


class RobotsDisallowed(Exception):
    pass


class PoliteHttp:
    def __init__(self, contact_email: str = "jobradar@example.com", min_delay_s: float = 1.5,
                 timeout_s: float = 20, transport: httpx.BaseTransport | None = None, backoff_s: float = 2.0):
        self.backoff_s = backoff_s
        self.user_agent = f"JobRadarBot/1.0 (personal job alerts; contact: {contact_email})"
        self.browser_ua = ("Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/128.0 Safari/537.36 JobRadarBot/1.0")
        self.min_delay_s = min_delay_s
        self.client = httpx.Client(timeout=timeout_s, follow_redirects=True, transport=transport,
                                   headers={"User-Agent": self.user_agent, "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
                                            "Accept-Encoding": "gzip, deflate"})   # pas de brotli (cf. llm.py)
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ robots.txt
    def robots_allowed(self, url: str) -> bool:
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                resp = self.client.get(f"{base}/robots.txt")
                if resp.status_code >= 400:
                    rp = None                              # pas de robots.txt => autorisé
                else:
                    rp.parse(resp.text.splitlines())
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    # ------------------------------------------------------------------ throttle
    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        with self._lock:
            wait = self.min_delay_s - (time.monotonic() - self._last_hit.get(host, 0))
            self._last_hit[host] = time.monotonic() + max(wait, 0)
        if wait > 0:
            time.sleep(wait)

    # ------------------------------------------------------------------ requests
    def request(self, method: str, url: str, *, respect_robots: bool = False, browser_ua: bool = False,
                retries: int = 3, **kwargs) -> httpx.Response:
        if respect_robots and not self.robots_allowed(url):
            raise RobotsDisallowed(url)
        if browser_ua:
            kwargs.setdefault("headers", {})["User-Agent"] = self.browser_ua
        delay = self.backoff_s
        for attempt in range(retries):
            self._throttle(url)
            try:
                resp = self.client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if attempt == retries - 1:
                    raise
                log.warning("HTTP %s %s -> %s (retry)", method, url, exc)
                wait = delay
            else:
                if resp.status_code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                    return resp
                retry_after = resp.headers.get("Retry-After", "")
                wait = min(float(retry_after), 60.0) if retry_after.isdigit() else delay
            time.sleep(wait)
            delay *= 2
        raise RuntimeError("unreachable")

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        self.client.close()
