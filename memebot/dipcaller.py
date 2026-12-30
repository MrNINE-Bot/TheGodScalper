"""Dip caller: a separate, alert-only Telegram bot. It never buys or sells.

It watches pump.fun coins after they graduate to PumpSwap (from the chain, free
RPC websocket) and calls out a dip when a coin that ran up has pulled back and
buyers are stepping in again. Every call is followed up 15 and 60 minutes later
and scored, so /stats shows how good the calls really are. It also makes graduation
calls (see gradcalls.py): coins with strong real demand right as they graduate, good-dip calls
(see gooddip.py): rare days in rising markets when many strong bigger coins fall hard together,
crash calls (see crash.py): hours in which Bitcoin, ETH and SOL crash together, and quick crashes
(see quick.py): one big coin crashes within an hour, in any market. Then calls for token sales that many
people want (see sales.py). And it answers questions: send it a coin's address, and it tells you if the
coin looks like a trap (see trapcheck.py).

Run:  python -m memebot.dipcaller        (Windows: start_dipcaller.bat)
Needs its OWN Telegram bot token (a second bot from @BotFather), in
dipcaller_token.txt or env MEMEBOT_DIPCALLER_TOKEN. Without one it prints calls
to the console.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import logging
import os
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .crash import CrashCalls
from .gooddip import GoodDips
from .gradcalls import GradCaller, is_graduation
from .quick import QuickCrashes
from .sales import TokenSales
from .telegram import any_window, plain
from .trapcheck import FirstBuyers, TrapCheck
from .trend import TrendAccount

log = logging.getLogger("dipcaller")

PROG = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"      # PumpSwap
WSOL = "So11111111111111111111111111111111111111112"
BUY = bytes([103, 244, 82, 31, 44, 245, 119, 119])       # BuyEvent (pump_amm IDL)
SELL = bytes([62, 47, 55, 10, 165, 3, 220, 42])          # SellEvent
CREATE_POOL = bytes([177, 49, 12, 210, 160, 118, 167, 116])
CALLS_FILE = "dipcalls.jsonl"
POOLS_FILE = "dipcaller_pools.json"   # watched coins, so a restart keeps them


SLOT_S, SLOW_S = 0.22, 3               # seconds per block; a feed this far behind gets replaced
PRICE_VERSION = 2                      # 2 = prices include virtual_quote_reserves (see below)


def b58(b: bytes) -> str:
    from .solkeys import b58encode
    return b58encode(b)


def virtual_quote(b: bytes, buy: bool) -> int:
    """The signed `virtual_quote_reserves` of a PumpSwap Buy/SellEvent, in lamports.

    PumpSwap prices every swap against (SOL in the pool + this amount), not against the SOL in
    the pool alone. On graduated coins it is about +17.6 SOL, so leaving it out makes dips and
    bounces look much bigger than they are. Older, shorter events don't have it: 0."""
    o = 392
    if buy:                            # BuyEvent has a variable-length string before it
        if len(b) < 405:
            return 0
        o = 405 + struct.unpack_from("<I", b, 401)[0] + 32
    if len(b) < o + 16:
        return 0
    v = int.from_bytes(b[o:o + 16], "little", signed=True)
    return v if abs(v) < 10 ** 15 else 0


def after_trade(b: bytes, buy: bool) -> tuple[int, int, int]:
    """(tokens in the pool, SOL that sets the price, SOL really in the pool) right after the trade
    in a PumpSwap Buy/SellEvent. Matches the next trade's starting reserves exactly."""
    amt = struct.unpack_from("<Q", b, 16)[0]
    pb, pq = struct.unpack_from("<QQ", b, 48)
    moved = struct.unpack_from("<Q", b, 104)[0]       # SOL that entered / left the pool, after fees
    sign = 1 if buy else -1
    return pb - sign * amt, pq + virtual_quote(b, buy) + sign * moved, pq + sign * moved


@dataclass
class DipRules:
    min_age_min: float = 10      # coin graduated at least this long ago
    max_age_h: float = 24        # stop watching a coin after this
    min_run_x: float = 1.5       # it must have run to 1.5x its graduation market cap
    dip_min: float = 35          # % down from its high ...
    dip_max: float = 70          # ... but not dead
    bounce_min: float = 5        # % up from the low since the high (buyers stepping in)
    window_min: float = 3        # look at the last 3 minutes of trades:
    min_buyers: int = 6          #   at least this many different buyers
    min_liq_sol: float = 40      # SOL in the pool (thin pools can't be traded)
    min_buy_sol: float = 0.05    # smaller buys don't count as a real buyer (dust / volume bots)
    max_fake_pct: float = 40     # skip if more than this % of the volume is fake (wash or bot trades)
    cooldown_min: float = 30     # don't call the same coin again for this long
    max_calls: int = 2           # per coin


RULE_HELP = {
    "minage": ("min_age_min", "minutes since graduation"),
    "run": ("min_run_x", "must have run to this x of its graduation mcap"),
    "dipmin": ("dip_min", "min % down from the high"),
    "dipmax": ("dip_max", "max % down from the high"),
    "bounce": ("bounce_min", "min % up from the low"),
    "buyers": ("min_buyers", "different buyers in the last minutes"),
    "window": ("window_min", "minutes of trades to look at"),
    "liq": ("min_liq_sol", "min SOL in the pool"),
    "minbuy": ("min_buy_sol", "smallest buy (SOL) that counts as a real buyer"),
    "maxfake": ("max_fake_pct", "max % fake volume (wallets buying AND selling, bot-sized trades)"),
    "cooldown": ("cooldown_min", "minutes before the same coin can be called again"),
}


@dataclass
class Pool:
    pool: str
    mint: str
    created: float
    mcap0: float
    price: float = 0.0           # market cap in SOL (1B supply), after the last trade
    liq: float = 0.0             # SOL in the pool
    peak: float = 0.0
    peak_t: float = 0.0
    low_since_peak: float = 0.0
    trades: deque = field(default_factory=lambda: deque(maxlen=3000))  # (t, sol, buy, user)
    calls: int = 0
    last_call: float = 0.0
    canon: bool = False          # pump.fun itself made this pool (a real graduation)
    move: str = ""               # signature of the transaction that made it


@dataclass
class Call:
    mint: str
    pool: str
    t: float
    price: float
    dip: float
    name: str = ""
    hi: float = 0.0              # best price since the call
    lo: float = 0.0              # worst price since the call
    p15: float | None = None
    p60: float | None = None
    outcome: str = ""            # "win" (+20% before -20%), "loss", "flat" after 60 min
    sent15: bool = False
    pv: int = 1                  # price version: 1 = old calls measured with wrong prices

    def chg(self, p: float) -> float:
        return (p / self.price - 1) * 100 if self.price else 0.0


class DipCaller:
    def __init__(self, rules: DipRules | None = None, send=print, calls_path: str | None = CALLS_FILE,
                 lookup=None, pools_path: str | None = None, grads=None, first=None):
        self.rules = rules or DipRules()
        self.send = send
        self.lookup = lookup          # mint -> (name, symbol), optional
        self.first = first            # who bought a coin first (trapcheck.FirstBuyers), optional
        self.traps: set[str] = set()  # not called, because their maker bought them alone
        self.pools: dict[str, Pool] = {}
        self.calls: list[Call] = []
        self.calls_path = calls_path
        self.paused = False
        self.dips_on = True
        self.grads = grads            # graduation calls (None = off)
        self.lock = threading.RLock()
        self.feed_ok = False
        self.last_gap = 0.0           # when the feed last dropped or came back
        self.down_since = 0.0         # 0 = connected (or not started yet)
        self.gaps = deque(maxlen=50)  # (from, to) times the feed was down: those trades were missed
        self.slot = 0                 # block of the latest message
        self.delay = 0.0              # seconds the feed runs behind the chain
        self.slow = False             # True: leave this connection for a fresh one
        self.drops = deque(maxlen=50)
        self.pools_path = pools_path
        self._saved_at = 0.0
        self._load()
        self._load_pools()

    # ---------- persistence ----------
    def _load(self):
        if not self.calls_path or not Path(self.calls_path).exists():
            return
        byid, old = {}, set()
        for line in Path(self.calls_path).read_text(encoding="utf-8").splitlines():
            try:
                c = Call(**json.loads(line))
            except Exception:
                continue
            if c.pv < PRICE_VERSION:
                old.add((c.mint, c.t))
            else:
                byid[(c.mint, c.t)] = c
        if old:
            log.info("%d older calls are not counted: their prices were measured wrong", len(old))
        self.calls = sorted(byid.values(), key=lambda c: c.t)

    def _load_pools(self):
        if not self.pools_path or not Path(self.pools_path).exists():
            return
        try:
            data = json.loads(Path(self.pools_path).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("pv") != PRICE_VERSION:
                log.info("watched coins from an older version had wrong prices: starting a fresh list")
                return
            self.dips_on = data.get("on", {}).get("dips", True)
            if self.grads:
                self.grads.on = data.get("on", {}).get("grads", True)
            for d in data["pools"]:
                d["trades"] = deque((tuple(x) for x in d["trades"]), maxlen=3000)
                p = Pool(**d)
                self.pools[p.pool] = p
        except Exception as e:
            log.warning("could not read %s (%s), starting fresh", self.pools_path, e)

    def save_pools(self, now: float):
        if not self.pools_path or now - self._saved_at < 60:
            return
        self._saved_at = now
        with self.lock:
            data = [dict(dataclasses.asdict(p), trades=list(p.trades)) for p in self.pools.values()]
            on = {"dips": self.dips_on, "grads": self.grads.on if self.grads else True}
        tmp = self.pools_path + ".tmp"
        Path(tmp).write_text(json.dumps({"pv": PRICE_VERSION, "on": on, "pools": data}), encoding="utf-8")
        os.replace(tmp, self.pools_path)

    def _save(self, c: Call):
        if self.calls_path:
            with open(self.calls_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(dataclasses.asdict(c)) + "\n")

    # ---------- chain events ----------
    def on_create_pool(self, b: bytes, now: float, signature: str = ""):
        if len(b) < 205 or b58(b[82:114]) != WSOL or b[114] != 6:
            return
        pb, pq = struct.unpack_from("<QQ", b, 132)
        if not pb or pq / 1e9 < 30:            # graduations put ~80 SOL in; skip hand-made pools
            return
        mcap = pq / pb * 1e6
        p = Pool(pool=b58(b[173:205]), mint=b58(b[50:82]), created=now, mcap0=mcap, price=mcap,
                 liq=pq / 1e9, peak=mcap, peak_t=now, low_since_peak=mcap,
                 canon=is_graduation(b[50:82], b[18:50]), move=signature)
        with self.lock:
            self.pools[p.pool] = p

    def on_trade(self, b: bytes, now: float, buy: bool):
        if len(b) < 184:
            return
        p = self.pools.get(b58(b[120:152]))
        if not p:
            return
        q = struct.unpack_from("<Q", b, 64)[0]
        pb, eff, pq = after_trade(b, buy)
        if pb <= 0 or eff <= 0:
            return
        with self.lock:
            p.price, p.liq = eff / pb * 1e6, pq / 1e9
            p.trades.append((now, q / 1e9, buy, b58(b[152:184])))
            if p.price > p.peak:
                p.peak, p.peak_t, p.low_since_peak = p.price, now, p.price
            p.low_since_peak = min(p.low_since_peak, p.price)

    def handle_logs(self, logs: list[str], now: float, signature: str = ""):
        for line in logs:
            if not line.startswith("Program data: "):
                continue
            try:
                b = base64.b64decode(line[14:])
            except Exception:
                continue
            head = b[:8]
            if head == CREATE_POOL:
                self.on_create_pool(b, now, signature)
            elif head == BUY:
                self.on_trade(b, now, True)
            elif head == SELL:
                self.on_trade(b, now, False)

    # ---------- fake volume ----------
    def flow(self, p: Pool, now: float) -> dict:
        """Who really traded in the window. Fake volume = wallets that both bought and sold
        (wash trading / volume bots) + dust buys + many trades of the exact same size (bots)."""
        r = self.rules
        recent = [x for x in p.trades if x[0] >= now - r.window_min * 60]
        per: dict[str, list[float]] = {}
        sizes: dict[float, int] = {}
        for t, sol, buy, user in recent:
            b_s = per.setdefault(user, [0.0, 0.0])
            b_s[0 if buy else 1] += sol
            sizes[round(sol, 3)] = sizes.get(round(sol, 3), 0) + 1
        total = sum(x[1] for x in recent) or 1e-9
        wash = sum(2 * min(b, s) for b, s in per.values())           # bought AND sold
        dust = sum(x[1] for x in recent if x[2] and x[1] < r.min_buy_sol)
        top_size, top_n = max(sizes.items(), key=lambda kv: kv[1], default=(0, 0))
        same = top_size * top_n if top_n >= 8 and top_n >= 0.3 * len(recent) else 0  # bot-sized trades
        fake = min(total, wash + dust + same)
        real = {u for u, (b, s) in per.items() if b >= r.min_buy_sol and s < 0.5 * b}
        return {"buyers": len(real), "fake_pct": 100 * fake / total,
                "in": sum(per[u][0] for u in real), "out": sum(s for b, s in per.values() if s > b),
                "net": sum(per[u][0] for u in real) - sum(s - b for b, s in per.values() if s > b)}

    # ---------- the dip rule ----------
    def why_not(self, p: Pool, now: float) -> str | None:
        """None if this is a dip worth calling, else the reason it is not."""
        r = self.rules
        if now - p.created < r.min_age_min * 60:
            return "too young"
        if p.peak < r.min_run_x * p.mcap0:
            return "never ran"
        dip = (1 - p.price / p.peak) * 100
        if not r.dip_min <= dip <= r.dip_max:
            return f"dip {dip:.0f}%"
        if p.low_since_peak <= 0 or (p.price / p.low_since_peak - 1) * 100 < r.bounce_min:
            return "no bounce"
        if p.liq < r.min_liq_sol:
            return "thin pool"
        f = self.flow(p, now)
        if f["fake_pct"] > r.max_fake_pct:
            return "fake volume"
        if f["buyers"] < r.min_buyers:
            return "few buyers"
        if f["net"] <= 0:
            return "more selling"
        if p.calls >= r.max_calls or now - p.last_call < r.cooldown_min * 60:
            return "called already"
        return None

    def check(self, now: float | None = None):
        now = now or time.time()
        with self.lock:
            for key, p in list(self.pools.items()):
                if now - p.created > self.rules.max_age_h * 3600:
                    del self.pools[key]
                    continue
                if self.dips_on and not self.paused and self.why_not(p, now) is None:
                    who = self.first(p.mint, p.move) if self.first else "others"
                    if who == "maker" and p.mint not in self.traps:
                        self.traps.add(p.mint)
                        log.info("no call for the dip of %s: its maker bought the whole coin alone", p.mint)
                    elif who in ("others", "?"):                       # "" = I'm still looking: see you in 3 seconds
                        self._call(p, now, who)
            self._follow_up(now)
        self.save_pools(now)

    def check_grads(self, now: float | None = None):
        """Graduation calls are timed in seconds, so this runs every second."""
        if self.grads is None:
            return
        now = now or time.time()
        with self.lock:
            gaps = [*self.gaps, (self.down_since, now)] if self.down_since else list(self.gaps)
            out = self.grads.check(self.pools, now, gaps,
                                   now - self.down_since if self.down_since else 0.0, self.paused)
        for text in out:
            self.send(text)

    def _call(self, p: Pool, now: float, who: str = "others"):
        p.calls += 1
        p.last_call = now
        name = ""
        if self.lookup:
            try:
                name = self.lookup(p.mint) or ""
            except Exception:
                name = ""
        dip = (1 - p.price / p.peak) * 100
        c = Call(mint=p.mint, pool=p.pool, t=now, price=p.price, dip=round(dip, 1), name=name,
                 hi=p.price, lo=p.price, pv=PRICE_VERSION)
        self.calls.append(c)
        self._save(c)
        f = self.flow(p, now)
        st = self.stats_line()
        self.send(
            f"📉➡️📈 <b>SMALL-COIN DIP CALL</b> {esc(name) or p.mint[:6]}\n"
            f"Down <b>{dip:.0f}%</b> from its high, bouncing "
            f"+{(p.price / p.low_since_peak - 1) * 100:.0f}% off the low\n"
            f"Market cap {p.price:,.0f} SOL (high {p.peak:,.0f}) | pool {p.liq:,.0f} SOL\n"
            f"Last {self.rules.window_min:g} min: {f['buyers']} real buyers, "
            f"{f['in']:.1f} SOL in / {f['out']:.1f} SOL out, fake volume {f['fake_pct']:.0f}% (ignored)\n"
            f"Graduated {(now - p.created) / 60:.0f} min ago\n"
            + ("❓ I couldn't see who bought it first. Send me its address, and I check it for traps.\n"
               if who == "?" else "") +
            f"<code>{p.mint}</code>\n"
            f"https://dexscreener.com/solana/{p.mint}\n"
            f"⚠️ Watch only: on past coins, dip calls lost about 5% each after fees. {st}."
        )

    def _follow_up(self, now: float):
        for c in self.calls:
            if c.outcome:
                continue
            p = self.pools.get(c.pool)
            if p is None:                   # stopped tracking: settle with what we know
                c.outcome = "win" if c.chg(c.hi) >= 20 else "loss" if c.chg(c.lo) <= -20 else "flat"
                self._save(c)
                continue
            c.hi, c.lo = max(c.hi, p.price), min(c.lo, p.price)
            # first to hit +20% / -20% decides it (checked every few seconds)
            if c.chg(c.hi) >= 20 and c.chg(c.lo) > -20:
                c.outcome = "win"
            elif c.chg(c.lo) <= -20 and c.chg(c.hi) < 20:
                c.outcome = "loss"
            age = now - c.t
            if c.p15 is None and age >= 15 * 60:
                c.p15 = round(c.chg(p.price), 1)
            if c.p60 is None and age >= 60 * 60:
                c.p60 = round(c.chg(p.price), 1)
                c.outcome = c.outcome or "flat"
            if c.p15 is not None and not c.sent15:
                c.sent15 = True
                self.send(f"⏱ 15 min after the call on {esc(c.name) or c.mint[:6]}: "
                          f"<b>{c.p15:+.0f}%</b> (best {c.chg(c.hi):+.0f}%, worst {c.chg(c.lo):+.0f}%)")
            if c.outcome:
                self._save(c)
                icon = {"win": "✅", "loss": "❌", "flat": "➖"}[c.outcome]
                self.send(f"{icon} Call on {esc(c.name) or c.mint[:6]} scored <b>{c.outcome}</b>: "
                          f"best {c.chg(c.hi):+.0f}%, worst {c.chg(c.lo):+.0f}%. {self.stats_line()}")

    # ---------- reporting ----------
    def stats_line(self) -> str:
        done = [c for c in self.calls if c.outcome]
        if not done:
            return "no scored calls yet"
        w = sum(c.outcome == "win" for c in done)
        l = sum(c.outcome == "loss" for c in done)
        return f"{w} wins / {l} losses / {len(done) - w - l} flat from {len(done)} scored calls"

    def stats(self) -> str:
        done = [c for c in self.calls if c.outcome]
        lines = ["<b>📊 Dip call scorecard</b>",
                 "A win = it went +20% before -20% (within 60 min).", self.stats_line()]
        p60 = [c.p60 for c in done if c.p60 is not None]
        if p60:
            lines.append(f"Average 60 min after a call: {sum(p60) / len(p60):+.1f}%")
        for c in self.calls[-8:][::-1]:
            res = c.outcome or "open"
            lines.append(f"• {esc(c.name) or c.mint[:6]} dip {c.dip:.0f}% → {res}, "
                         f"best {c.chg(c.hi):+.0f}% worst {c.chg(c.lo):+.0f}%")
        return "\n".join(lines)

    def status(self, now: float | None = None) -> str:
        now = now or time.time()
        with self.lock:
            n = len(self.pools)
            near = []
            for p in self.pools.values():
                why = self.why_not(p, now)
                if why in ("no bounce", "few buyers", "more selling", "fake volume"):
                    near.append(f"{p.mint[:6]} ({why})")
        drops = sum(1 for t in self.drops if t > now - 300)
        rpc = getattr(self, "rpc", None)
        via = ""
        if rpc is not None:
            from .rpcpool import host
            via = f" via {host(rpc.url)}" + (" (backup: your RPC timed out)" if rpc.on_fallback else "")
        g = self.grads
        return (f"<b>🔎 Dip caller</b> {'⏸ paused' if self.paused else '▶️ watching'}\n"
                f"Chain feed: {f'ok, {self.delay:.0f} s behind the chain' if self.feed_ok else 'connecting'}{via}"
                f"{f', {drops} drops in 5 min' if drops else ''}\n"
                f"Graduated coins watched: {n}\n"
                f"Graduation calls: {'on' if g and g.on else 'off'} | dip calls: {'on' if self.dips_on else 'off'}\n"
                f"Close to a dip call: {', '.join(near[:6]) or 'none'}\n"
                f"Dips: {self.stats_line()}" + (f"\n{g.stats_line()}" if g else ""))

    def show_rules(self) -> str:
        lines = ["<b>Dip rules</b> (change with /set NAME VALUE)"]
        for k, (f, what) in RULE_HELP.items():
            lines.append(f"{k} = {getattr(self.rules, f):g} — {what}")
        return "\n".join(lines)

    def set_rule(self, arg: str) -> str:
        parts = arg.split()
        if len(parts) != 2 or parts[0].lower() not in RULE_HELP:
            return "Usage: /set NAME VALUE, e.g. /set dipmin 40\n\n" + self.show_rules()
        f = RULE_HELP[parts[0].lower()][0]
        try:
            v = float(parts[1].replace(",", ".").rstrip("%"))
        except ValueError:
            return f"'{esc(parts[1])}' is not a number."
        if v < 0:
            return "Use a positive number."
        cur = getattr(self.rules, f)
        setattr(self.rules, f, type(cur)(v))
        return f"✅ {parts[0].lower()} = {getattr(self.rules, f):g}"

    def grads_command(self, arg: str) -> str:
        if self.grads is None:
            return "Graduation calls are not available."
        if arg.strip().lower() in ("on", "off"):
            self.grads.on = arg.strip().lower() == "on"
        return self.grads.stats()

    def dips_command(self, arg: str) -> str:
        if arg.strip().lower() in ("on", "off"):
            self.dips_on = arg.strip().lower() == "on"
        return (f"📉 Small-coin dip calls are {'on' if self.dips_on else 'off'}. Switch with /dips on or /dips off. "
                "The better tested calls: /quick, /crash and /gooddip")

    # ---------- chain stream ----------
    def stream(self, url: str, stop: threading.Event):
        import websocket
        from .rpcpool import WsFailover, host
        rpc = WsFailover(url)          # your RPC first; the public one when it times out / 429s
        self.rpc = rpc
        threading.Thread(target=self._watch_delay, args=(stop,), daemon=True).start()
        while not stop.is_set():
            ws = None
            try:
                # checking the text byte by byte (pure Python) took 95% of the feed's CPU time
                ws = websocket.create_connection(rpc.url, timeout=30, skip_utf8_validation=True)
                ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
                                    "params": [{"mentions": [PROG]}, {"commitment": "confirmed"}]}))
                ack = json.loads(ws.recv())
                if "error" in ack:
                    raise RuntimeError(ack["error"].get("message", "logsSubscribe refused"))
                self.gaps.append((self.down_since, time.time()))       # the first one: everything before now
                self.feed_ok, self.last_gap, self.down_since = True, time.time(), 0.0
                self.slot, self.slow = 0, False
                log.info("chain feed: watching PumpSwap via %s", host(rpc.url))
                while not stop.is_set() and not self.slow and not rpc.time_to_go_back():
                    r = json.loads(ws.recv())["params"]["result"]
                    self.slot, v = r.get("context", {}).get("slot", 0), r["value"]
                    if not v.get("err"):
                        self.handle_logs(v.get("logs") or [], time.time(), v.get("signature") or "")
                self.down_since = time.time()                          # leaving on purpose
            except Exception as e:
                # the free public RPC cuts every stream about once every 2 minutes: come straight back
                worked = self.feed_ok and time.time() - self.last_gap > 15
                self.feed_ok, self.last_gap = False, time.time()
                self.down_since = self.down_since or time.time()
                self.drops.append(time.time())
                wait = 1 if rpc.failed(e) else 0.2 if worked else 3
                log.warning("chain feed disconnected (%s), retry in %ss", str(e)[:80], wait)
                stop.wait(wait)
            finally:
                try:
                    ws and ws.close(timeout=0)                         # don't wait for a goodbye
                except Exception:
                    pass

    def _watch_delay(self, stop: threading.Event, every: float = 10):
        """Some connections of free RPCs run 3-7 s behind the chain, a fresh one usually about 1 s."""
        from .rpcpool import newest_slot
        late, last_swap = 0, 0.0
        while not stop.wait(every):
            slot = self.slot
            if not self.feed_ok or not slot:
                late = 0
                continue
            try:
                self.delay = max(0.0, (newest_slot() - slot) * SLOT_S)
            except Exception:
                continue
            late = late + 1 if self.delay > SLOW_S else 0
            if late >= 2 and time.time() - last_swap > 120:
                log.info("chain feed runs %.0f s behind: switching to a fresh connection", self.delay)
                self.slow, late, last_swap = True, 0, time.time()


def esc(s) -> str:
    import html
    return html.escape(str(s or ""), quote=False)


HELP = ("<b>Dip caller</b> — alerts only, it never trades.\n\n<b>The best tested calls:</b>\n"
        "⚡ <b>Quick crashes</b>: one big coin crashes within an hour. Buy it within minutes, and sell 90 minutes "
        "later. The only call here that also earned in falling markets.\n"
        "💥 <b>Crash calls</b>: Bitcoin, ETH and SOL crash together within hours. Buy SOL or the coins that fell "
        "hardest within minutes, and sell 4 hours later. Rare, and only to watch while the market falls.\n"
        "🟢 <b>Good dips</b>: many strongly rising bigger coins fell hard on the same day, in a rising market. Buy, "
        "and sell 3 days later. Rare, and none while the market falls.\n"
        "📈 <b>Trend accounts</b>: practice money that follows the one idea that held up over years of "
        "tests. One message a day.\n\n<b>Young idea, only few cases tested:</b>\n"
        "🪙 <b>Token sales</b>: a new project sells its coins at one price, and people pay in 3 times the money it "
        "needs. Join by hand, and sell 24 hours after trading started. One or two a month.\n\n"
        "🔎 <b>Trap check</b>: send me a coin's address or a link to it, and I tell you if it looks like a trap.\n\n"
        "<b>Only for fun:</b>\n"
        "🎓 <b>Graduation calls</b>: a coin just moved to PumpSwap with strong real demand. Buy within "
        "30 seconds or skip it, and sell when I tell you (about 4 minutes at most). About zero after costs.\n"
        "📉 <b>Small-coin dips</b>: a pump.fun coin that ran up has pulled back and buyers are coming back. "
        "Watch only: on past coins these lost money.\n"
        "I leave out coins that their maker bought alone.\n\n"
        "/check ADDRESS - is this coin a trap? The address or a link alone works, too\n"
        "/status - what it's watching\n/quick - how close a quick crash is, and the results (/quick off, on)\n"
        "/crash - how close a crash call is, and its results (/crash off, on)\n"
        "/gooddip - how close a good dip is, and its results (/gooddip off, on)\n"
        "/trend - the practice accounts (/trend off, /trend on)\n"
        "/sales - token sales that run now, and the results (/sales off, on)\n"
        "/grads - graduation call scorecard (/grads off, /grads on)\n"
        "/dips off - stop small-coin dip calls (/dips on)\n/stats - how good those have been\n"
        "/rules - the small-coin dip rules\n/set NAME VALUE - change a rule, e.g. /set dipmin 40\n"
        "/pause - stop calling\n/resume - start again\n/help - this message")
MENU = [("check", "🔎 Is this coin a trap? /check ADDRESS"), ("status", "What it's watching"),
        ("quick", "⚡ Quick crashes: how close, and the results"),
        ("crash", "💥 Crash calls: how close, and the results"),
        ("gooddip", "🟢 Good dips: how close, and the results"),
        ("trend", "📈 Trend accounts (practice money)"), ("sales", "🪙 Token sales: running now, and the results"),
        ("grads", "Graduation call scorecard, on/off"),
        ("dips", "Small-coin dip calls on/off"), ("stats", "How good those have been"),
        ("rules", "The small-coin dip rules"), ("set", "Change a rule, e.g. /set dipmin 40"),
        ("pause", "Stop calling"), ("resume", "Start again"), ("help", "All commands")]


def name_lookup(mint: str) -> str:
    from .dexscreener import DexScreener
    s = DexScreener().best_pairs([mint]).get(mint)
    return f"{s.name} (${s.symbol})" if s and s.name else (f"${s.symbol}" if s else "")


def main():
    any_window()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")
    rpc = os.getenv("MEMEBOT_RPC_URL", "").strip()
    if not rpc and Path("rpc_url.txt").exists():
        rpc = Path("rpc_url.txt").read_text(encoding="utf-8-sig").strip()
    if not rpc:
        rpc = "https://api.mainnet-beta.solana.com"
        log.info("Using the free public RPC (drops often). A free Helius RPC in rpc_url.txt fixes that.")
    else:
        from urllib.parse import urlparse
        host = urlparse(rpc).hostname
        if not rpc.startswith(("https://", "http://")) or not host:
            log.error("rpc_url.txt doesn't look like a URL. It should be ONE line like "
                      "https://mainnet.helius-rpc.com/?api-key=... (the Mainnet RPC URL from Helius).")
        else:
            log.info("Using your RPC: %s (key hidden)", host)
    url = rpc.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    token = os.getenv("MEMEBOT_DIPCALLER_TOKEN")
    if not token and Path("dipcaller_token.txt").exists():
        token = Path("dipcaller_token.txt").read_text(encoding="utf-8-sig").strip() or None
    main_token = os.getenv("MEMEBOT_TELEGRAM_TOKEN")
    if not main_token and Path("telegram_token.txt").exists():
        main_token = Path("telegram_token.txt").read_text(encoding="utf-8-sig").strip()
    tg = None
    if token and token == main_token:
        log.error("dipcaller_token.txt has the SAME token as memebot. Telegram lets only one "
                  "program read a bot's messages, so make a second bot with @BotFather "
                  "(/newbot) and put that token in dipcaller_token.txt. Printing calls here for now.")
    elif token:
        from .telegram import Telegram
        tg = Telegram(token, os.getenv("MEMEBOT_DIPCALLER_CHAT_ID"), claim_file="dipcaller_chat.txt")
        tg.help, tg.menu, tg.name = HELP, MENU, "the dip caller"
    send = tg.send if tg else (lambda text: print("\n" + plain(text) + "\n", flush=True))
    first = FirstBuyers(rpc)
    dc = DipCaller(send=send, lookup=name_lookup, pools_path=POOLS_FILE, grads=GradCaller(first=first), first=first)
    trend, good, crash = TrendAccount(send=send), GoodDips(send=send), CrashCalls(send=send)
    quick, sales = QuickCrashes(send=send, crash=crash), TokenSales(send=send)
    if tg:
        tg.command("trend")(trend.command)
        tg.command("gooddip")(good.command)
        tg.command("crash")(crash.command)
        tg.command("quick")(quick.command)
        tg.command("sales")(sales.command)
        trap = TrapCheck(send, own=rpc)
        tg.command("check")(trap.command)
        tg.on_message = trap.message
        tg.command("status")(lambda a: dc.status())
        tg.command("stats")(lambda a: dc.stats())
        tg.command("grads")(dc.grads_command)
        tg.command("dips")(dc.dips_command)
        tg.command("rules")(lambda a: dc.show_rules())
        tg.command("set")(lambda a: dc.set_rule(a))
        tg.command("help")(lambda a: HELP)
        tg.command("start")(lambda a: HELP)

        def pause(a):
            dc.paused = True
            return "⏸ Paused. /resume to start calling again."

        def resume(a):
            dc.paused = False
            return "▶️ Watching again."
        tg.command("pause")(pause)
        tg.command("resume")(resume)
        if tg.start() and not tg.chat_id:
            log.info("Open your dip-caller bot in Telegram and send /start to link it.")
    else:
        log.info("No dip-caller Telegram token: calls print here. See README to add one.")
    stop = threading.Event()
    threading.Thread(target=dc.stream, args=(url, stop), daemon=True).start()
    threading.Thread(target=trend.run, args=(stop,), daemon=True).start()
    threading.Thread(target=good.run, args=(stop,), daemon=True).start()
    threading.Thread(target=crash.run, args=(stop,), daemon=True).start()
    threading.Thread(target=quick.run, args=(stop,), daemon=True).start()
    threading.Thread(target=sales.run, args=(stop,), daemon=True).start()
    log.info("dip caller running (alerts only, never trades). Ctrl+C to stop.")
    try:
        tick = 0
        while True:
            dc.check_grads()
            if tick % 3 == 0:
                dc.check()
            tick += 1
            time.sleep(1)
    except KeyboardInterrupt:
        stop.set()
        if tg:
            tg.stop()


if __name__ == "__main__":
    main()
