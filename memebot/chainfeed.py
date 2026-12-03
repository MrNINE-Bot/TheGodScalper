"""Live pump.fun launches and trades straight from the Solana chain.

Subscribes to the pump.fun program's logs over the RPC websocket
(logsSubscribe) and decodes pump.fun's own CreateEvent / TradeEvent records.
For every coin up to an hour old it keeps the numbers runner mode needs:
unique buyers, "real" buyers (not bots), dev buy and whether the dev sold,
sniper buys in the first seconds, average buy size, net SOL in.

Free with any RPC that supports logsSubscribe (the public mainnet RPC does).
"""
from __future__ import annotations

import base64
import json
import logging
import struct
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
CREATE_EVENT = bytes.fromhex("1b72a94ddeeb6376")
TRADE_EVENT = bytes.fromhex("bddb7fd34ee661ee")
SNIPE_SEC = 3          # buys in the first 3 seconds = snipers / dev bundle
BOT_COINS = 15         # a wallet trading 15+ different new coins in an hour is a bot
KEEP_SEC = 3600
WARMUP_SEC = 600       # need some history before bot wallets / serial devs can be spotted


def _pk(b: bytes) -> str:
    from solders.pubkey import Pubkey
    return str(Pubkey.from_bytes(b))


def _rstr(b: bytes, o: int) -> tuple[str, int]:
    n = struct.unpack_from("<I", b, o)[0]
    return b[o + 4:o + 4 + n].decode("utf8", "replace"), o + 4 + n


def ws_url(rpc_url: str) -> str:
    return rpc_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)


@dataclass
class CoinStats:
    mint: str
    name: str
    symbol: str
    dev: str
    curve: str
    created: float
    n_buys: int = 0
    n_sells: int = 0
    buy_sol: float = 0.0
    sell_sol: float = 0.0
    dev_buy: float = 0.0
    dev_sold: bool = False
    snipe_sol: float = 0.0
    buyers: set = field(default_factory=set)
    sellers: set = field(default_factory=set)
    recent_buys: deque = field(default_factory=lambda: deque(maxlen=400))  # (time, wallet)

    @property
    def age_min(self) -> float:
        return (time.time() - self.created) / 60

    @property
    def net_sol(self) -> float:
        return self.buy_sol - self.sell_sol

    @property
    def avg_buy(self) -> float:
        return self.buy_sol / self.n_buys if self.n_buys else 0.0

    def buyers_last(self, sec: float, now: float | None = None) -> int:
        cut = (now or time.time()) - sec
        return len({w for t, w in self.recent_buys if t >= cut})


class ChainLaunches:
    def __init__(self, rpc_url: str):
        self.url = ws_url(rpc_url)
        self.coins: dict[str, CoinStats] = {}
        self.dev_launches: deque = deque()          # (time, dev)
        self.wallet_coins: dict[str, set] = {}
        self.lock = threading.Lock()
        self.connected = False
        self.seen = 0
        self.live_since: float | None = None     # first connect of this run
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prune_at = time.time()
        self._wallet_prune_at = time.time()

    # ---- decoding ----
    def handle_event(self, b: bytes, now: float | None = None):
        now = now or time.time()
        if b[:8] == CREATE_EVENT:
            name, o = _rstr(b, 8)
            sym, o = _rstr(b, o)
            _uri, o = _rstr(b, o)
            mint, curve, dev = _pk(b[o:o + 32]), _pk(b[o + 32:o + 64]), _pk(b[o + 64:o + 96])
            with self.lock:
                if mint not in self.coins:
                    self.coins[mint] = CoinStats(mint, name[:40], sym[:20], dev, curve, now)
                    self.dev_launches.append((now, dev))
                    self.seen += 1
        elif b[:8] == TRADE_EVENT and len(b) >= 97:
            mint = _pk(b[8:40])
            c = self.coins.get(mint)
            if not c:
                return
            sol, _tok, is_buy = struct.unpack_from("<QQB", b, 40)
            if sol == 0:
                return
            sol /= 1e9
            user = _pk(b[57:89])
            with self.lock:
                self.wallet_coins.setdefault(user, set()).add(mint)
                if is_buy:
                    c.n_buys += 1
                    c.buy_sol += sol
                    c.buyers.add(user)
                    c.recent_buys.append((now, user))
                    if user == c.dev:
                        c.dev_buy += sol
                    elif now - c.created <= SNIPE_SEC:
                        c.snipe_sol += sol
                else:
                    c.n_sells += 1
                    c.sell_sol += sol
                    c.sellers.add(user)
                    if user == c.dev:
                        c.dev_sold = True

    def handle_logs(self, logs: list[str], now: float | None = None):
        for line in logs:
            if line.startswith("Program data: "):
                try:
                    self.handle_event(base64.b64decode(line[14:]), now)
                except Exception:
                    continue

    # ---- derived numbers ----
    def is_bot(self, wallet: str) -> bool:
        return len(self.wallet_coins.get(wallet, ())) >= BOT_COINS

    def dev_launch_count(self, dev: str) -> int:
        return sum(1 for _, d in self.dev_launches if d == dev)

    def real_buyers(self, c: CoinStats) -> int:
        return sum(1 for w in c.buyers if w != c.dev and not self.is_bot(w))

    def check(self, c: CoinStats, rn, now: float | None = None) -> tuple[bool, str]:
        """Does this coin look like a runner? rn = RunnerConfig."""
        age = ((now or time.time()) - c.created) / 60
        if not (rn.min_age_min <= age <= rn.max_age_min):
            return False, f"age {age:.1f}m"
        if len(c.buyers) < rn.min_buyers:
            return False, f"{len(c.buyers)} buyers"
        real = self.real_buyers(c)
        if real < rn.min_real_buyers:
            return False, f"{real} real buyers"
        if c.dev_buy > rn.max_dev_buy_sol:
            return False, f"dev bought {c.dev_buy:.2f} SOL"
        if c.dev_sold and not rn.allow_dev_sold:
            return False, "dev sold"
        if c.snipe_sol > rn.max_snipe_sol:
            return False, f"snipers {c.snipe_sol:.2f} SOL"
        n = self.dev_launch_count(c.dev)
        if n > rn.max_dev_launches:
            return False, f"dev launched {n} coins"
        if c.avg_buy > rn.max_avg_buy_sol:
            return False, f"avg buy {c.avg_buy:.3f} SOL"
        if c.net_sol < rn.min_net_sol:
            return False, f"net {c.net_sol:+.2f} SOL"
        share = c.net_sol / c.buy_sol if c.buy_sol else 0.0
        if share < rn.min_net_share:
            return False, f"fake volume? net is {share:.0%} of buys"
        return True, "🏃 runner pattern: " + self.summary(c)

    def matches(self, rn, now: float | None = None) -> list[tuple[CoinStats, str]]:
        with self.lock:
            coins = list(self.coins.values())
            out = []
            for c in coins:
                ok, why = self.check(c, rn, now)
                if ok:
                    out.append((c, why))
        out.sort(key=lambda x: -self.real_buyers(x[0]))
        return out

    def summary(self, c: CoinStats) -> str:
        return (f"{len(c.buyers)} buyers ({self.real_buyers(c)} real) | "
                f"{c.n_buys} buys / {c.n_sells} sells | dev buy {c.dev_buy:.2f} SOL"
                f"{' (dev sold)' if c.dev_sold else ''} | snipers {c.snipe_sol:.2f} SOL | "
                f"avg buy {c.avg_buy:.3f} SOL | net {c.net_sol:+.2f} SOL")

    def prune(self, now: float | None = None):
        now = now or time.time()
        with self.lock:
            for m in [m for m, c in self.coins.items() if now - c.created > KEEP_SEC]:
                del self.coins[m]
            while self.dev_launches and now - self.dev_launches[0][0] > KEEP_SEC:
                self.dev_launches.popleft()
            if now - self._wallet_prune_at > KEEP_SEC:   # forget hour-old wallet history
                self._wallet_prune_at = now
                self.wallet_coins = {w: {m for m in ms if m in self.coins}
                                     for w, ms in self.wallet_coins.items()}
                self.wallet_coins = {w: ms for w, ms in self.wallet_coins.items() if ms}

    def curve_keys(self) -> dict[str, str]:
        with self.lock:
            return {m: c.curve for m, c in self.coins.items()}

    # ---- websocket thread ----
    def _run(self):
        import websocket   # websocket-client
        backoff = 3
        while not self._stop.is_set():
            ws = None
            try:
                ws = websocket.create_connection(self.url, timeout=30)
                ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                    "params": [{"mentions": [PUMP_PROGRAM]},
                                               {"commitment": "confirmed"}]}))
                ack = json.loads(ws.recv())
                if "error" in ack:
                    raise RuntimeError(ack["error"].get("message", "logsSubscribe refused"))
                self.connected, self.error, backoff = True, None, 3
                self.live_since = self.live_since or time.time()
                log.info("chain feed: streaming pump.fun launches and trades")
                while not self._stop.is_set():
                    try:
                        msg = json.loads(ws.recv())
                    except websocket.WebSocketTimeoutException:
                        continue
                    v = (msg.get("params") or {}).get("result", {}).get("value") or {}
                    if v and not v.get("err"):
                        self.handle_logs(v.get("logs") or [])
                    if time.time() - self._prune_at > 60:
                        self._prune_at = time.time()
                        self.prune()
            except Exception as e:
                self.error = str(e)[:120]
                log.warning("chain feed disconnected (%s), retry in %ss", self.error, backoff)
            finally:
                self.connected = False
                try:
                    ws and ws.close()
                except Exception:
                    pass
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.live_since = None

    def warming_up(self) -> bool:
        return self.live_since is None or time.time() - self.live_since < WARMUP_SEC

    def stats(self) -> str:
        dot = "🟢" if self.connected else "🔴"
        err = f" ({self.error})" if self.error and not self.connected else ""
        warm = ""
        if self.connected and self.warming_up():
            left = WARMUP_SEC - (time.time() - (self.live_since or time.time()))
            warm = f" | warming up, buys start in {left / 60:.0f} min"
        return f"{dot} chain feed | tracking {len(self.coins)} coins | seen {self.seen}{warm}{err}"
