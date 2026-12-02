"""Token safety checks via RugCheck (mint/freeze authority, LP, holders...)."""
from __future__ import annotations

import logging
import time

import requests

from .config import SafetyConfig

log = logging.getLogger(__name__)


class SafetyChecker:
    def __init__(self, cfg: SafetyConfig, ttl_sec: int = 900):
        self.cfg = cfg
        self.cache: dict[str, tuple[float, bool, str]] = {}
        self.ttl = ttl_sec
        self.s = requests.Session()

    def is_safe(self, mint: str) -> tuple[bool, str]:
        if mint in self.cfg.blacklist:
            return False, "blacklisted"
        if not self.cfg.use_rugcheck:
            return True, "rugcheck disabled"
        hit = self.cache.get(mint)
        if hit and time.time() - hit[0] < self.ttl:
            return hit[1], hit[2]
        ok, why = self._rugcheck(mint)
        self.cache[mint] = (time.time(), ok, why)
        return ok, why

    def _rugcheck(self, mint: str) -> tuple[bool, str]:
        try:
            r = self.s.get(
                f"https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary", timeout=10)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            # Fail closed: if we can't verify, we don't buy.
            return False, f"rugcheck unavailable: {e}"
        score = data.get("score_normalised", data.get("score", 0)) or 0
        risks = data.get("risks") or []
        danger = [x.get("name", "?") for x in risks if x.get("level") == "danger"]
        if self.cfg.reject_on_danger_risk and danger:
            return False, "danger: " + ", ".join(danger)
        if score > self.cfg.max_rugcheck_score:
            return False, f"score {score} > {self.cfg.max_rugcheck_score}"
        return True, f"score {score}"
