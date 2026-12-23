"""pump.fun helpers for degen mode.

* PumpLaunches: live feed of brand-new pump.fun launches (PumpPortal websocket,
  free tier = creation events only) + a scheduler that decides which launches
  to look up on DexScreener each cycle.
* read_curves: exact bonding-curve state straight from the chain (price and
  progress toward graduation), one RPC call for up to 100 coins.
"""
from __future__ import annotations

import base64
import json
import logging
import struct
import threading
import time
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"
INITIAL_REAL_TOKENS = 793_100_000 * 10**6   # tokens sold along the curve (6 decimals)


# ---------------------------------------------------------------------------
# On-chain bonding curve
# ---------------------------------------------------------------------------
@dataclass
class Curve:
    price_sol: float       # SOL per token (UI units)
    progress: float        # % of the curve sold (100 = graduates)
    complete: bool
    real_sol: float        # SOL deposited in the curve


def curve_address(mint: str) -> str:
    from .solkeys import b58decode, b58encode, find_program_address
    pda, _ = find_program_address([b"bonding-curve", b58decode(mint)], b58decode(PUMP_PROGRAM))
    return b58encode(pda)


def decode_curve(raw: bytes) -> Curve | None:
    if len(raw) < 49:
        return None
    vt, vs, rt, rs, _supply = struct.unpack_from("<5Q", raw, 8)
    complete = bool(raw[48])
    if vt == 0:
        return Curve(0.0, 100.0, True, rs / 1e9)
    progress = 100.0 if complete else max(0.0, min(100.0, 100 * (1 - rt / INITIAL_REAL_TOKENS)))
    return Curve((vs / 1e9) / (vt / 1e6), progress, complete, rs / 1e9)


def read_curves(rpc_url: str, mints: list[str], known: dict[str, str] | None = None,
                session: requests.Session | None = None) -> dict[str, Curve]:
    """mint -> Curve for mints that are (or were) on a pump.fun bonding curve."""
    if not mints:
        return {}
    known = known or {}
    s = session or requests.Session()
    out: dict[str, Curve] = {}
    pairs = []
    for m in mints:
        try:
            pairs.append((m, known.get(m) or curve_address(m)))
        except Exception:
            continue
    for i in range(0, len(pairs), 100):
        batch = pairs[i:i + 100]
        try:
            r = s.post(rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": "getMultipleAccounts",
                                      "params": [[k for _, k in batch], {"encoding": "base64"}]},
                       timeout=15).json()
            values = r["result"]["value"]
        except Exception as e:
            log.warning("bonding curve lookup failed: %s", e)
            continue
        for (mint, _), acc in zip(batch, values):
            if acc and acc.get("owner") == PUMP_PROGRAM:
                c = decode_curve(base64.b64decode(acc["data"][0]))
                if c:
                    out[mint] = c
    return out


# ---------------------------------------------------------------------------
# New-launch feed + lookup scheduler
# ---------------------------------------------------------------------------
@dataclass
class Launch:
    mint: str
    curve: str
    created: float
    checks: int = 0
    hot_until: float = 0.0


class PumpLaunches:
    """Collects launches in a background thread.

    Each launch is looked up once when ~`first_check_sec` old (DexScreener needs
    about a minute to index it). Coins with real activity become "hot" and are
    looked up every cycle; dead coins are dropped. This keeps API use small even
    though pump.fun gets 100+ launches per minute.
    """

    def __init__(self, first_check_sec: float = 50, max_age_sec: float = 1800,
                 max_new_per_cycle: int = 90, max_hot: int = 60):
        self.first_check = first_check_sec
        self.max_age = max_age_sec
        self.max_new = max_new_per_cycle
        self.max_hot = max_hot
        self.launches: dict[str, Launch] = {}
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.seen_total = 0

    # ---- feed ----
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def add(self, mint: str, curve: str, created: float | None = None):
        with self.lock:
            if mint not in self.launches:
                self.launches[mint] = Launch(mint, curve, created or time.time())
                self.seen_total += 1

    def _run(self):
        import websocket   # websocket-client
        backoff = 5
        while not self._stop.is_set():
            ws = None
            try:
                ws = websocket.create_connection(PUMPPORTAL_WS, timeout=30, skip_utf8_validation=True)
                ws.send(json.dumps({"method": "subscribeNewToken"}))
                self.connected, backoff = True, 5
                log.info("pumpportal: listening for new pump.fun launches")
                while not self._stop.is_set():
                    try:
                        m = json.loads(ws.recv())
                    except websocket.WebSocketTimeoutException:
                        continue
                    if m.get("txType") == "create" and m.get("pool", "pump") == "pump" \
                            and m.get("mint") and m.get("bondingCurveKey"):
                        self.add(m["mint"], m["bondingCurveKey"])
            except Exception as e:
                log.warning("pumpportal disconnected (%s), retry in %ss", e, backoff)
            finally:
                self.connected = False
                try:
                    ws and ws.close()
                except Exception:
                    pass
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 120)

    # ---- scheduling ----
    def to_check(self, now: float | None = None) -> list[str]:
        """Mints worth a DexScreener lookup this cycle."""
        now = now or time.time()
        with self.lock:
            for m in [m for m, l in self.launches.items() if now - l.created > self.max_age]:
                del self.launches[m]
            hot = [l for l in self.launches.values() if l.hot_until > now]
            hot.sort(key=lambda l: l.created, reverse=True)
            due = [l for l in self.launches.values()
                   if l.hot_until <= now and l.checks < 2 and now - l.created >= self.first_check]
            due.sort(key=lambda l: l.created, reverse=True)
            return [l.mint for l in hot[:self.max_hot]] + [l.mint for l in due[:self.max_new]]

    def update(self, checked: list[str], snaps: dict, min_buys_m5: int = 5,
               min_vol_m5_usd: float = 300, now: float | None = None):
        """Mark looked-up mints as hot (active) or dead."""
        now = now or time.time()
        with self.lock:
            for m in checked:
                l = self.launches.get(m)
                if not l:
                    continue
                l.checks += 1
                snap = snaps.get(m)
                active = snap is not None and (snap.buys_m5 >= min_buys_m5
                                               or snap.volume_m5 >= min_vol_m5_usd)
                if active:
                    l.hot_until = now + 300          # keep watching 5 more minutes
                elif snap is not None or l.checks >= 2:
                    if l.hot_until <= now:            # dead (or never indexed): drop
                        self.launches.pop(m, None)

    def curve_keys(self) -> dict[str, str]:
        with self.lock:
            return {m: l.curve for m, l in self.launches.items()}

    def stats(self) -> str:
        with self.lock:
            now = time.time()
            hot = sum(l.hot_until > now for l in self.launches.values())
            return (f"{'🟢' if self.connected else '🔴'} launch feed | tracking "
                    f"{len(self.launches)} | hot {hot} | seen {self.seen_total}")
