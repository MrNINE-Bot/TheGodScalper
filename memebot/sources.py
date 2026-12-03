"""Extra coin discovery from GeckoTerminal (free API, strict rate limit).

One list is fetched per scan cycle in rotation, and coins are remembered for
`ttl_sec`, so the bot sees ~100 recent/trending Solana coins without bursting.
"""
from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)
BASE = "https://api.geckoterminal.com/api/v2/networks/solana"

FEEDS = [
    "/new_pools?page=1",
    "/dexes/pump-fun/pools?page=1&sort=h24_volume_usd_desc",
    "/trending_pools?page=1",
    "/dexes/pumpswap/pools?page=1&sort=h24_volume_usd_desc",
    "/pools?page=1&sort=h24_volume_usd_desc",
]

# tokens that are never the "memecoin" side of a pool
QUOTES = {
    "So11111111111111111111111111111111111111112",   # SOL
    "EPjFWdd5AufqSSqeM2qN1xibXm8GLsf9ZYTUWfLY3pjZ",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}


def _mint(rel: dict) -> str | None:
    tid = ((rel or {}).get("data") or {}).get("id", "")
    return tid.split("_", 1)[1] if tid.startswith("solana_") else None


class GeckoTerminal:
    def __init__(self, ttl_sec: float = 900, timeout: float = 10):
        self.s = requests.Session()
        self.s.headers["Accept"] = "application/json"
        self.ttl = ttl_sec
        self.timeout = timeout
        self.i = 0
        self.seen: dict[str, float] = {}   # mint -> last time listed

    def _fetch(self, path: str) -> list[str]:
        r = self.s.get(BASE + path, timeout=self.timeout)
        if r.status_code == 429:
            log.debug("geckoterminal rate limited on %s", path)
            return []
        r.raise_for_status()
        out = []
        for pool in r.json().get("data", []):
            rel = pool.get("relationships", {})
            for side in ("base_token", "quote_token"):
                m = _mint(rel.get(side))
                if m and m not in QUOTES:
                    out.append(m)
                    break
        return out

    def tokens(self) -> list[str]:
        path = FEEDS[self.i % len(FEEDS)]
        self.i += 1
        try:
            now = time.time()
            for m in self._fetch(path):
                self.seen[m] = now
        except Exception as e:
            log.warning("geckoterminal %s failed: %s", path.split("?")[0], e)
        cutoff = time.time() - self.ttl
        self.seen = {m: t for m, t in self.seen.items() if t >= cutoff}
        # newest first
        return sorted(self.seen, key=self.seen.get, reverse=True)
