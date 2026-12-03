"""DexScreener client: discover fresh tokens and fetch pair stats."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)
BASE = "https://api.dexscreener.com"


@dataclass
class PairSnapshot:
    token: str            # base token mint
    symbol: str
    pair_address: str
    dex: str
    quote_symbol: str
    price_native: float   # price in quote token (SOL)
    price_usd: float
    liquidity_usd: float
    fdv: float
    volume_m5: float
    volume_h1: float
    buys_m5: int
    sells_m5: int
    change_m5: float
    change_h1: float
    created_at_ms: int
    name: str = ""

    @property
    def age_min(self) -> float:
        if not self.created_at_ms:
            return float("inf")
        return (time.time() * 1000 - self.created_at_ms) / 60_000

    @property
    def buy_sell_ratio_m5(self) -> float:
        return self.buys_m5 / max(self.sells_m5, 1)

    @classmethod
    def from_api(cls, p: dict) -> "PairSnapshot":
        tx = p.get("txns", {}) or {}
        vol = p.get("volume", {}) or {}
        chg = p.get("priceChange", {}) or {}
        return cls(
            token=p["baseToken"]["address"],
            symbol=p["baseToken"].get("symbol", "?"),
            pair_address=p.get("pairAddress", ""),
            dex=p.get("dexId", ""),
            quote_symbol=(p.get("quoteToken") or {}).get("symbol", ""),
            price_native=float(p.get("priceNative") or 0),
            price_usd=float(p.get("priceUsd") or 0),
            liquidity_usd=float((p.get("liquidity") or {}).get("usd") or 0),
            fdv=float(p.get("fdv") or 0),
            volume_m5=float(vol.get("m5") or 0),
            volume_h1=float(vol.get("h1") or 0),
            buys_m5=int((tx.get("m5") or {}).get("buys") or 0),
            sells_m5=int((tx.get("m5") or {}).get("sells") or 0),
            change_m5=float(chg.get("m5") or 0),
            change_h1=float(chg.get("h1") or 0),
            created_at_ms=int(p.get("pairCreatedAt") or 0),
            name=str(p["baseToken"].get("name") or ""),
        )


class DexScreener:
    def __init__(self, chain: str = "solana", timeout: float = 10):
        self.chain = chain
        self.s = requests.Session()
        self.timeout = timeout

    def _get(self, path: str):
        r = self.s.get(f"{BASE}{path}", timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def discover_tokens(self) -> list[str]:
        """Recently profiled + boosted tokens on our chain (deduped)."""
        seen: dict[str, None] = {}
        for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1",
                     "/token-boosts/top/v1"):
            try:
                for item in self._get(path):
                    if item.get("chainId") == self.chain and item.get("tokenAddress"):
                        seen.setdefault(item["tokenAddress"], None)
            except Exception as e:  # one feed failing shouldn't stop the scan
                log.warning("discovery feed %s failed: %s", path, e)
        return list(seen)

    def best_pairs(self, tokens: list[str]) -> dict[str, PairSnapshot]:
        """For each token, the most liquid pair. Batches of 30 (API limit)."""
        out: dict[str, PairSnapshot] = {}
        for i in range(0, len(tokens), 30):
            batch = ",".join(tokens[i:i + 30])
            try:
                pairs = self._get(f"/tokens/v1/{self.chain}/{batch}")
            except Exception as e:
                log.warning("pair fetch failed: %s", e)
                continue
            for p in pairs or []:
                try:
                    snap = PairSnapshot.from_api(p)
                except (KeyError, ValueError, TypeError):
                    continue
                cur = out.get(snap.token)
                if cur is None or snap.liquidity_usd > cur.liquidity_usd:
                    out[snap.token] = snap
        return out
