"""pump.fun callouts from the official Developer API (https://docs.pump.fun).

* Live callout stream (Server-Sent Events, GET /home-feed/new/stream)
* Caller leaderboard (GET /callout-leaderboard, top 100 by score, refreshed
  every 30 min) to give proven callers more weight

Needs a free API key from developers.pump.fun (MEMEBOT_PUMPFUN_API_KEY or
pumpfun_api_key.txt). Read-only: the API cannot trade. Only the stream and one
leaderboard page are used (no bulk crawling), per the API terms.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests

log = logging.getLogger(__name__)
API = "https://api.pump.fun/v1"
LEADERBOARD_EVERY = 1800


def _iso(ts) -> float:
    from datetime import datetime
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()


@dataclass
class Callout:
    at: float
    mint: str
    symbol: str
    user_id: str
    user: str
    market_cap: float
    bought_usd: float


@dataclass
class Caller:
    rank: int
    two_x_pct: float
    avg_multiple: float


def load_api_key(folder: str | Path) -> str | None:
    key = os.getenv("MEMEBOT_PUMPFUN_API_KEY")
    f = Path(folder) / "pumpfun_api_key.txt"
    if not key and f.exists():
        key = f.read_text().strip()
    return key or None


def is_solana(c: dict) -> bool:
    chain = str(c.get("chain") or "").lower()
    mint = str(c.get("coinMint") or "")
    return chain in ("", "none", "sol", "solana", "solana:mainnet") and 32 <= len(mint) <= 44 \
        and mint.isalnum()


class PumpCallouts:
    def __init__(self, api_key: str | None, window_min: float = 30):
        self.key = api_key
        self.window = window_min * 60
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {api_key}", "Accept": "application/json"})
        self.lock = threading.Lock()
        self.by_mint: dict[str, list[Callout]] = {}
        self.callers: dict[str, Caller] = {}
        self.callers_at = 0.0
        self.last_event_id: str | None = None
        self.connected = False
        self.error: str | None = None
        self.total = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._trending: tuple[float, list[str]] = (0.0, [])
        self._smart: dict[str, tuple[float, tuple]] = {}
        self._api_lock = threading.Lock()
        self._last_call = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.key)

    # ---- data ----
    def add(self, c: dict, now: float | None = None):
        if not isinstance(c, dict) or not is_solana(c):
            return
        pos = c.get("position") or {}
        co = Callout(now or time.time(), str(c["coinMint"]), str(c.get("symbol") or "?"),
                     str(pos.get("userId") or pos.get("userName") or "?"),
                     str(pos.get("userName") or "?"), float(c.get("marketCap") or 0),
                     float(pos.get("amountBoughtUsd") or 0))
        with self.lock:
            lst = self.by_mint.setdefault(co.mint, [])
            if not any(x.user_id == co.user_id for x in lst):
                lst.append(co)
                self.total += 1

    def weight(self, c: Callout) -> float:
        w = 0.5
        top = self.callers.get(c.user_id)
        if top:
            w = 1.5 + min(2.0, top.two_x_pct / 20)
        if c.bought_usd >= 50:
            w += 0.25
        return w

    def _prune(self, now: float):
        cutoff = now - self.window
        for m in list(self.by_mint):
            self.by_mint[m] = [c for c in self.by_mint[m] if c.at >= cutoff]
            if not self.by_mint[m]:
                del self.by_mint[m]

    def score(self, mint: str, now: float | None = None) -> tuple[float, str]:
        with self.lock:
            self._prune(now or time.time())
            calls = list(self.by_mint.get(mint, []))
            if not calls:
                return 0.0, ""
            total = sum(self.weight(c) for c in calls)
            ranked = sorted(calls, key=lambda c: self.callers.get(c.user_id, Caller(10**9, 0, 0)).rank)
            best = ranked[0]
            top = self.callers.get(best.user_id)
            who = (f"#{top.rank} caller {best.user} ({top.two_x_pct:.0f}% hit 2x)" if top
                   else best.user)
            more = f" +{len(calls) - 1} more" if len(calls) > 1 else ""
            return total, f"pump.fun calls: {who}{more}"

    def called_mints(self, now: float | None = None) -> list[str]:
        with self.lock:
            self._prune(now or time.time())
            return sorted(self.by_mint, key=lambda m: -sum(self.weight(c) for c in self.by_mint[m]))

    # ---- REST helpers (rate-limited: the default key allows 2 requests/s) ----
    def _get(self, path: str, **params):
        with self._api_lock:
            wait = 0.6 - (time.time() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()
        r = self.s.get(f"{API}{path}", params=params or None, timeout=15)
        if r.status_code == 429:
            raise RuntimeError("pump.fun rate limit")
        r.raise_for_status()
        return r.json()

    def trending_mints(self, every_sec: float = 120) -> list[str]:
        """Solana coins on pump.fun's trending home feed (cached)."""
        if not self.configured:
            return []
        at, mints = self._trending
        if time.time() - at < every_sec:
            return mints
        try:
            coins = self._get("/home-feed", chain="solana", pageSize=50).get("coins", [])
            mints = [c["coinMint"] for c in coins if is_solana(c)]
        except Exception as e:
            log.debug("pump.fun trending failed: %s", e)
        self._trending = (time.time(), mints)
        return mints

    def smart_money(self, mint: str, cache_sec: float = 60) -> tuple[float, str, bool]:
        """What pump.fun's top-50 PnL traders did in this coin recently.

        Returns (score, summary, dumping). Each top trader who net-bought within
        the buzz window adds 1 (1.5 if ranked top 10). dumping = at least two of
        them net-sold and sellers outnumber buyers.
        """
        if not self.configured:
            return 0.0, "", False
        hit = self._smart.get(mint)
        if hit and time.time() - hit[0] < cache_sec:
            return hit[1]
        try:
            data = self._get(f"/pnl-leaderboard/top-trader-trades/{mint}", limit=200)
        except Exception as e:
            log.debug("pump.fun smart money %s failed: %s", mint[:6], e)
            return 0.0, "", False
        result = self.score_smart_money(data)
        self._smart[mint] = (time.time(), result)
        if len(self._smart) > 2000:
            self._smart = dict(list(self._smart.items())[-1000:])
        return result

    def score_smart_money(self, data: dict, now: float | None = None) -> tuple[float, str, bool]:
        now = now or time.time()
        cutoff = now - self.window
        ranks = {str(t.get("userId")): float(t.get("bestRank") or 50)
                 for t in data.get("traders", [])}
        net: dict[str, float] = {}
        for t in data.get("trades", []):
            try:
                ts = t.get("timestamp")
                at = (float(ts) / (1000 if float(ts) > 1e11 else 1)) if str(ts).replace(".", "").isdigit() \
                    else _iso(ts)
            except Exception:
                continue
            if at < cutoff:
                continue
            usd = float(t.get("amountUsd") or 0)
            uid = str(t.get("userId"))
            net[uid] = net.get(uid, 0.0) + (usd if t.get("isBuy") else -usd)
        buyers = [u for u, v in net.items() if v > 25]
        sellers = [u for u, v in net.items() if v < -25]
        score = sum(1.5 if ranks.get(u, 50) <= 10 else 1.0 for u in buyers)
        dumping = len(sellers) >= 2 and len(sellers) > len(buyers)
        txt = ""
        if buyers:
            best = int(min(ranks.get(u, 50) for u in buyers))
            txt = (f"🧠 {len(buyers)} top trader{'s' if len(buyers) > 1 else ''} bought "
                   f"${sum(net[u] for u in buyers):,.0f} (best #{best})")
        elif sellers:
            txt = f"🧠 {len(sellers)} top traders selling"
        return score, txt, dumping

    # ---- API ----
    def refresh_leaderboard(self):
        r = self.s.get(f"{API}/callout-leaderboard",
                       params={"period": "1w", "sort": "score", "limit": 100}, timeout=15)
        if r.status_code == 429:
            return
        r.raise_for_status()
        callers = {}
        for e in r.json().get("entries", []):
            callers[str(e.get("userId"))] = Caller(int(e.get("rank") or 999),
                                                   float(e.get("twoXPercent") or 0),
                                                   float(e.get("averageMultiple") or 0))
        with self.lock:
            self.callers, self.callers_at = callers, time.time()
        log.info("pump.fun: loaded %d top callers", len(callers))

    def read_feed_once(self):
        """Current New feed page (after connecting or a stream reset)."""
        r = self.s.get(f"{API}/home-feed/new", timeout=15)
        if r.ok:
            for c in r.json().get("coins", []):
                self.add(c)

    def handle_frame(self, event: str, data: str) -> str | None:
        """Process one SSE frame. Returns 'limit' when the stream must stop."""
        if event == "callout" and data:
            try:
                self.add(json.loads(data))
            except ValueError:
                pass
        elif event == "reset":
            try:
                self.read_feed_once()
            except Exception as e:
                log.debug("pump.fun feed re-read failed: %s", e)
        elif event == "limit":
            return "limit"
        return None

    def _stream_once(self) -> float:
        """One stream connection. Returns seconds to wait before reconnecting."""
        headers = {"Accept": "text/event-stream"}
        if self.last_event_id:
            headers["Last-Event-ID"] = self.last_event_id
        with self.s.get(f"{API}/home-feed/new/stream", headers=headers, stream=True,
                        timeout=(10, 35)) as r:          # 35s read timeout: pings every 15s
            if r.status_code in (429, 503):
                return float(r.headers.get("Retry-After") or 10)
            if r.status_code in (401, 403):
                self.error = f"API key refused ({r.status_code})"
                log.error("pump.fun: %s, check your key", self.error)
                return 600
            r.raise_for_status()
            self.connected, self.error = True, None
            if not self.last_event_id:
                self.read_feed_once()
            event, data = "message", []
            for line in r.iter_lines(decode_unicode=True):
                if self._stop.is_set():
                    return 0
                if line is None:
                    continue
                if line == "":                           # end of a frame
                    if self.handle_frame(event, "".join(data)) == "limit":
                        self.error = "daily callout cap reached"
                        return 3600
                    event, data = "message", []
                elif line.startswith("id:"):
                    self.last_event_id = line[3:].strip()
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
        return 2                                         # server closed: resume

    def _run(self):
        while not self._stop.is_set():
            if time.time() - self.callers_at > LEADERBOARD_EVERY:
                try:
                    self.refresh_leaderboard()
                except Exception as e:
                    log.warning("pump.fun leaderboard failed: %s", e)
                    self.callers_at = time.time() - LEADERBOARD_EVERY + 300
            try:
                wait = self._stream_once()
            except Exception as e:
                self.error = str(e)[:150]
                log.debug("pump.fun stream ended: %s", e)
                wait = 5
            self.connected = False
            self._stop.wait(wait)

    def start(self):
        if not self.configured or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def status(self) -> str:
        if not self.configured:
            return "⚪ pump.fun calls: not set up"
        dot = "🟢" if self.connected else "🔴"
        extra = f" ({self.error})" if self.error and not self.connected else ""
        return (f"{dot} pump.fun calls | {self.total} callouts | {len(self.by_mint)} coins | "
                f"{len(self.callers)} top callers{extra}")
