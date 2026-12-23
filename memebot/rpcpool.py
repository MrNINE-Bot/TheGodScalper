"""RPC failover for the websocket streams.

Use your own RPC (e.g. Helius) first. If it times out or rate-limits (429), or keeps
dropping, switch to the next one (the free public Solana RPC by default), and go back
to your RPC after a while. Keys in URLs are never logged.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from urllib.parse import urlparse

log = logging.getLogger(__name__)

PUBLIC_WS = "wss://api.mainnet-beta.solana.com"
RETRY_PRIMARY_SEC = 600      # try your own RPC again after 10 min on the fallback
DROPS_TO_SWITCH = 3          # this many failures ...
DROPS_WINDOW_SEC = 120       # ... within 2 min also means switch


def host(url: str) -> str:
    return urlparse(url).hostname or "?"


def newest_slot() -> int:
    """The newest block the free public node knows. All providers follow the same chain."""
    import requests
    r = requests.post(PUBLIC_WS.replace("wss://", "https://"), timeout=5, json={
        "jsonrpc": "2.0", "id": 1, "method": "getSlot", "params": [{"commitment": "processed"}]})
    return r.json()["result"]


def is_overload(err: Exception | str) -> bool:
    s = f"{type(err).__name__} {err}".lower() if isinstance(err, Exception) else str(err).lower()
    return any(k in s for k in ("429", "too many requests", "rate limit", "timed out", "timeout",
                                "credits", "exceeded"))


class WsFailover:
    def __init__(self, primary: str, fallbacks: list[str] | None = None, clock=time.time):
        urls = [primary] + [u for u in (fallbacks if fallbacks is not None else [PUBLIC_WS])
                            if u and u != primary]
        self.urls = urls
        self.i = 0
        self.clock = clock
        self.switched_at = 0.0
        self.fails: deque = deque(maxlen=20)

    @property
    def url(self) -> str:
        return self.urls[self.i]

    @property
    def on_fallback(self) -> bool:
        return self.i > 0

    def failed(self, err) -> bool:
        """Record a failure on the current URL. Returns True if it switched to another."""
        now = self.clock()
        self.fails.append(now)
        recent = sum(1 for t in self.fails if t > now - DROPS_WINDOW_SEC)
        if len(self.urls) < 2 or not (is_overload(err) or recent >= DROPS_TO_SWITCH):
            return False
        old = self.url
        self.i = (self.i + 1) % len(self.urls)
        self.switched_at = now
        self.fails.clear()
        why = "rate-limited / timed out" if is_overload(err) else f"{recent} drops in {DROPS_WINDOW_SEC // 60} min"
        if self.on_fallback:
            log.warning("RPC %s %s: switching to %s, back to your RPC in %d min",
                        host(old), why, host(self.url), RETRY_PRIMARY_SEC // 60)
        else:
            log.warning("RPC %s %s: switching back to %s", host(old), why, host(self.url))
        return True

    def time_to_go_back(self) -> bool:
        """On a fallback for long enough: go back to the primary (caller reconnects)."""
        if self.on_fallback and self.clock() - self.switched_at >= RETRY_PRIMARY_SEC:
            self.i = 0
            self.fails.clear()
            log.info("trying your RPC %s again", host(self.url))
            return True
        return False
