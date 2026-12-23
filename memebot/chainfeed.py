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

from .solkeys import b58encode

log = logging.getLogger(__name__)

PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
CREATE_EVENT = bytes.fromhex("1b72a94ddeeb6376")
TRADE_EVENT = bytes.fromhex("bddb7fd34ee661ee")
SNIPE_SEC = 3          # buys in the first 3 seconds = snipers / dev bundle
BOT_COINS = 15         # a wallet trading 15+ different new coins in an hour is a bot
KEEP_SEC = 3600
WARMUP_SEC = 600       # need some history before bot wallets / serial devs can be spotted
EARLY_SEC = 120        # "early buyer" = bought in the first 2 minutes
CURVE_TOKENS = 793_100_000 * 10**6   # tokens sold along the bonding curve (6 decimals)
KOL_GROUP_SEC = 600    # KOL buys of the same coin within 10 min count together
UNSTABLE_SEC = 300     # look-back window for stream drops
UNSTABLE_DROPS = 5     # this many drops in the window = data too incomplete to trade on


def std_mcap(net: float) -> float:
    """Market cap in SOL on the standard pump.fun curve after `net` SOL went in."""
    return (30 + max(net, 0.0)) ** 2 / 32.19


class SmartWallets:
    """Wallets that keep buying early into coins that later run.

    Learned live: when a coin is an hour old, every early buyer gets a "try",
    and a "hit" if the coin ran (2x+ after minute 2 and 80+ SOL market cap).
    Smart = at least one hit and a hit rate of 25%+. Saved to disk.
    """

    def __init__(self, path=None, min_hits: int = 1, min_rate: float = 0.25):
        self.path = path
        self.min_hits, self.min_rate = min_hits, min_rate
        self.hits: dict[str, int] = {}
        self.tries: dict[str, int] = {}
        self._saved = time.time()
        if path:
            try:
                d = json.loads(open(path).read())
                self.hits, self.tries = d.get("hits", {}), d.get("tries", {})
            except (OSError, ValueError):
                pass

    def is_smart(self, w: str) -> bool:
        h = self.hits.get(w, 0)
        return h >= self.min_hits and h / max(self.tries.get(w, 1), 1) >= self.min_rate

    def count(self, wallets) -> int:
        return sum(1 for w in wallets if self.is_smart(w))

    def credit(self, wallets, ran: bool):
        for w in wallets:
            self.tries[w] = self.tries.get(w, 0) + 1
            if ran:
                self.hits[w] = self.hits.get(w, 0) + 1
        if len(self.tries) > 300_000:            # forget one-off wallets
            self.tries = {w: n for w, n in self.tries.items() if n > 1 or w in self.hits}
        if self.path and time.time() - self._saved > 600:
            self.save()

    def save(self):
        if not self.path:
            return
        self._saved = time.time()
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"hits": self.hits, "tries": self.tries}, f)
        import os
        os.replace(tmp, self.path)

    def known(self) -> int:
        return sum(1 for w in self.hits if self.is_smart(w))


def _pk(b: bytes) -> str:
    return b58encode(b)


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
    first_buys: list = field(default_factory=list)   # times of the first 10 new buyers
    buy_by: dict = field(default_factory=dict)       # wallet -> SOL bought
    early: set = field(default_factory=set)          # non-dev buyers in the first 2 min
    net_early: float = 0.0                           # net SOL at minute 2
    max_net_after: float = 0.0                       # highest net SOL after minute 2
    peak_net: float = 0.0                            # highest net SOL so far (price high)

    @property
    def speed10(self) -> float:
        """Seconds until 10 different wallets (not the dev) had bought; 999 = not yet."""
        return self.first_buys[9] - self.created if len(self.first_buys) >= 10 else 999.0

    @property
    def top3_share(self) -> float:
        """Share of all buying done by the 3 biggest buyers (1.0 = a few wallets do it all)."""
        if not self.buy_sol:
            return 1.0
        return sum(sorted(self.buy_by.values())[-3:]) / self.buy_sol

    @property
    def whale(self) -> float:
        """SOL bought by the single biggest buyer (dev included)."""
        return max(self.buy_by.values(), default=0.0)

    @property
    def dip_pct(self) -> float:
        """How far the price is below its high so far, in % (0 = at the high)."""
        return max(0.0, (1 - std_mcap(self.net_sol) / std_mcap(self.peak_net)) * 100)

    @property
    def ran(self) -> bool:
        return std_mcap(self.max_net_after) >= max(2 * std_mcap(self.net_early), 80)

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


@dataclass
class KolTrade:
    t: float
    wallet: str
    mint: str
    sol: float
    is_buy: bool
    price: float       # SOL per token right after the trade
    progress: float    # bonding curve % after the trade


class ChainLaunches:
    def __init__(self, rpc_url: str, smart_path=None):
        self.url = ws_url(rpc_url)
        from .rpcpool import WsFailover
        self.rpc = WsFailover(self.url)        # Helius etc. first, public RPC if it times out
        self.smart = SmartWallets(smart_path)
        self.coins: dict[str, CoinStats] = {}
        self.dev_launches: deque = deque()          # (time, dev)
        self.wallet_coins: dict[str, set] = {}
        self.lock = threading.Lock()
        self.connected = False
        self.seen = 0
        self.live_since: float | None = None     # first connect of this run
        self.error: str | None = None
        self.drops: deque = deque(maxlen=100)    # times the stream dropped (trades missed)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prune_at = time.time()
        self._wallet_prune_at = time.time()
        # KOL copy mode: wallets you follow (address -> name) and their recent trades
        self.kols: dict[str, str] = {}
        self.kol_events: deque = deque(maxlen=5000)   # KolTrade, newest last
        self.on_kol = None                              # callback() on every KOL trade
        # coins we hold: live price from every trade, for fast stop-losses
        self.held: set[str] = set()
        self.held_curves: dict = {}                     # mint -> (time, Curve)
        self.on_held = None                             # callback() on a trade of a held coin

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
            sol, _tok, is_buy = struct.unpack_from("<QQB", b, 40)
            if sol == 0:
                return
            sol /= 1e9
            user = _pk(b[57:89])
            if user in self.kols:
                self._kol_trade(b, mint, user, sol, bool(is_buy), now)
            if mint in self.held and len(b) >= 129:
                self._held_trade(b, mint, now)
            c = self.coins.get(mint)
            if not c:
                return
            with self.lock:
                self.wallet_coins.setdefault(user, set()).add(mint)
                if is_buy:
                    c.n_buys += 1
                    c.buy_sol += sol
                    if user not in c.buyers and user != c.dev:
                        if len(c.first_buys) < 10:
                            c.first_buys.append(now)
                        if now - c.created <= EARLY_SEC:
                            c.early.add(user)
                    c.buyers.add(user)
                    c.buy_by[user] = c.buy_by.get(user, 0.0) + sol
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
                c.peak_net = max(c.peak_net, c.net_sol)
                if now - c.created <= EARLY_SEC:
                    c.net_early = c.net_sol
                else:
                    c.max_net_after = max(c.max_net_after, c.net_sol)

    # ---- KOL copy mode ----
    def _held_trade(self, b: bytes, mint: str, now: float):
        from .pumpfun import Curve
        _ts, vsol, vtok, rsol, rtok = struct.unpack_from("<qQQQQ", b, 89)
        if not vtok:
            return
        progress = max(0.0, min(100.0, 100 * (1 - rtok / CURVE_TOKENS)))
        self.held_curves[mint] = (now, Curve((vsol / 1e9) / (vtok / 1e6), progress,
                                             rtok == 0, rsol / 1e9))
        if self.on_held:
            try:
                self.on_held()
            except Exception:
                log.exception("on_held callback")

    def fresh_curves(self, max_age: float = 15, now: float | None = None) -> dict:
        """Live curve state of held coins from their latest trade (if recent)."""
        now = now or time.time()
        return {m: c for m, (t, c) in list(self.held_curves.items())
                if m in self.held and now - t <= max_age}

    def _kol_trade(self, b: bytes, mint: str, user: str, sol: float, is_buy: bool, now: float):
        price = progress = 0.0
        if len(b) >= 129:            # curve reserves right after the trade
            _ts, vsol, vtok, _rsol, rtok = struct.unpack_from("<qQQQQ", b, 89)
            price = (vsol / 1e9) / (vtok / 1e6) if vtok else 0.0
            progress = max(0.0, min(100.0, 100 * (1 - rtok / CURVE_TOKENS)))
        with self.lock:
            self.kol_events.append(KolTrade(now, user, mint, sol, is_buy, price, progress))
        log.info("KOL %s %s %.2f SOL of %s", self.kols.get(user, user[:6]),
                 "bought" if is_buy else "sold", sol, mint)
        if self.on_kol:
            try:
                self.on_kol()
            except Exception:
                log.exception("on_kol callback")

    def kol_signals(self, kc, now: float | None = None) -> list[dict]:
        """Coins to copy now: a fresh KOL buy, and at least kc.min_kols different KOLs
        bought the coin in the last 10 min. kc = KolConfig."""
        now = now or time.time()
        with self.lock:
            ev = [e for e in self.kol_events if now - e.t <= KOL_GROUP_SEC]
        out = {}
        for e in ev:
            if not e.is_buy or e.sol < kc.min_buy_sol or now - e.t > kc.fresh_sec or e.mint in out:
                continue
            buys = [x for x in ev if x.mint == e.mint and x.is_buy and x.sol >= kc.min_buy_sol]
            wallets = list(dict.fromkeys(x.wallet for x in buys))
            if len(wallets) < kc.min_kols:
                continue
            first = buys[0]
            out[e.mint] = {"mint": e.mint, "wallets": wallets, "sol": sum(x.sol for x in buys),
                           "price": first.price, "progress": e.progress, "t": e.t,
                           "names": [self.kols.get(w, w[:6]) for w in wallets]}
        return sorted(out.values(), key=lambda d: -len(d["wallets"]))

    def kol_sold(self, mint: str, wallets, since: float) -> str | None:
        """Name of a copied KOL that sold this coin after `since`, else None."""
        wallets = set(wallets)
        with self.lock:
            for e in self.kol_events:
                if e.mint == mint and not e.is_buy and e.t >= since and e.wallet in wallets:
                    return self.kols.get(e.wallet, e.wallet[:6])
        return None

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

    def recent_drops(self, now: float | None = None, window: float = UNSTABLE_SEC) -> int:
        now = now or time.time()
        return sum(1 for t in self.drops if now - t <= window)

    def check(self, c: CoinStats, rn, now: float | None = None) -> tuple[bool, str]:
        """Does this coin look like a runner? rn = RunnerConfig."""
        n = self.recent_drops(now)
        if n >= UNSTABLE_DROPS:
            # trades were missed while disconnected, so buyers / net SOL / dip are wrong
            return False, f"chain feed unstable ({n} drops in {UNSTABLE_SEC // 60} min, data incomplete)"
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
        recent = c.buyers_last(60, now)
        if recent < getattr(rn, "min_recent_buyers", 0):
            return False, f"only {recent} buyers in the last minute"
        if c.whale > getattr(rn, "max_wallet_sol", 99):
            return False, f"one wallet bought {c.whale:.1f} SOL (whale)"
        if c.dip_pct > getattr(rn, "max_dip_pct", 100):
            return False, f"price {c.dip_pct:.0f}% below its high (dumping)"
        if c.speed10 > rn.max_speed10_sec:
            return False, ("never got 10 buyers" if c.speed10 >= 999
                           else f"10 buyers took {c.speed10:.0f}s")
        if c.top3_share > rn.max_top3_share:
            return False, f"top 3 wallets did {c.top3_share:.0%} of buying"
        smart = self.smart.count(c.early - {c.dev})
        if smart < rn.min_smart_wallets:
            return False, f"{smart} smart wallets"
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
        smart = self.smart.count(c.early - {c.dev})
        speed = f"{c.speed10:.0f}s" if c.speed10 < 999 else "-"
        return (f"{len(c.buyers)} buyers ({self.real_buyers(c)} real) | 10 buyers in {speed} | "
                f"top3 {c.top3_share:.0%} | "
                + (f"🧠 {smart} smart wallet{'s' if smart != 1 else ''} early | " if smart else "") +
                f"{c.n_buys} buys / {c.n_sells} sells | dev buy {c.dev_buy:.2f} SOL"
                f"{' (dev sold)' if c.dev_sold else ''} | snipers {c.snipe_sol:.2f} SOL | "
                f"avg buy {c.avg_buy:.3f} SOL | net {c.net_sol:+.2f} SOL")

    def prune(self, now: float | None = None):
        now = now or time.time()
        with self.lock:
            for m in [m for m, c in self.coins.items() if now - c.created > KEEP_SEC]:
                c = self.coins.pop(m)
                early = {w for w in c.early if w != c.dev and not self.is_bot(w)}
                self.smart.credit(early, c.ran)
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
                ws = websocket.create_connection(self.rpc.url, timeout=30, skip_utf8_validation=True)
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
                    if self.rpc.time_to_go_back():
                        break                              # reconnect to your own RPC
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
                self.drops.append(time.time())
                if self.rpc.failed(e):
                    backoff = 1                            # switched RPC: reconnect right away
                n = self.recent_drops()
                if n >= UNSTABLE_DROPS:
                    log.warning("chain feed disconnected (%s), retry in %ss. %d drops in %d min: "
                                "runner buys paused until it is steady. If this keeps happening, "
                                "your RPC is dropping the stream or rate-limiting you (see README).",
                                self.error, backoff, n, UNSTABLE_SEC // 60)
                else:
                    log.warning("chain feed disconnected (%s), retry in %ss", self.error, backoff)
            finally:
                self.connected = False
                try:
                    ws and ws.close()
                except Exception:
                    pass
            self._stop.wait(backoff)
            backoff = min(max(backoff, 1.5) * 2, 60)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.live_since = None
        self.smart.save()

    def warming_up(self) -> bool:
        return self.live_since is None or time.time() - self.live_since < WARMUP_SEC

    def stats(self) -> str:
        dot = "🟢" if self.connected else "🔴"
        err = f" ({self.error})" if self.error and not self.connected else ""
        warm = ""
        if self.connected and self.warming_up():
            left = WARMUP_SEC - (time.time() - (self.live_since or time.time()))
            warm = f" | warming up, buys start in {left / 60:.0f} min"
        n = self.recent_drops()
        if n >= UNSTABLE_DROPS:
            warm += f" | ⚠️ unstable: {n} drops in {UNSTABLE_SEC // 60} min, runner buys paused"
        elif n:
            warm += f" | {n} drops in {UNSTABLE_SEC // 60} min"
        from .rpcpool import host
        via = f" via {host(self.rpc.url)}" + (" (backup: your RPC timed out)" if self.rpc.on_fallback else "")
        return (f"{dot} chain feed{via} | tracking {len(self.coins)} coins | seen {self.seen} | "
                f"🧠 {self.smart.known()} smart wallets{warm}{err}")
