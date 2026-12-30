"""Token safety checks: RugCheck (mint/freeze authority, LP, holders...), and who bought the coin on pump.fun."""
from __future__ import annotations

import logging
import threading
import time

import requests

from .config import SafetyConfig
from .trapcheck import FEW, TrapCheck

log = logging.getLogger(__name__)
WAIT = 10                # seconds for the look at the blockchain: the bot can't watch its coins meanwhile


class SafetyChecker:
    def __init__(self, cfg: SafetyConfig, ttl_sec: int = 900, rpc_url: str = ""):
        self.cfg = cfg
        self.cache: dict[str, tuple[float, bool, str]] = {}
        self.ttl = ttl_sec
        self.s = requests.Session()
        self.trap = TrapCheck(own=rpc_url)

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

    def crowd(self, mint: str) -> tuple[bool, str]:
        """For a coin that has left pump.fun: did many buy it there, or did its maker buy all of it alone?

        Of 175 busy coins younger than 3 days, 146 belonged to their maker alone. With this bot's exits those lost 20%
        per purchase, the others 5.5% (README, "Trap check").
        """
        if not self.cfg.skip_maker_owned:
            return True, ""
        found: list[dict | None] = []

        def look():
            try:
                found.append(self.trap.start(mint, many=FEW))
            except Exception as e:
                why = e if isinstance(e, ConnectionError) else type(e).__name__
                log.info("no answer about who bought %s first (%s)", mint, why)
        t = threading.Thread(target=look, daemon=True)
        t.start()
        t.join(WAIT)
        if not found:                                      # fail closed, as with RugCheck
            return False, "couldn't see who bought it on pump.fun"
        x = found[0]
        if x and x.get("alone"):
            return False, "its maker bought the whole coin alone: a trap"
        return True, "its maker wasn't the only buyer" if x and x.get("alone") is False else ""
