"""Good dips: a call when many strongly rising coins fall hard at the same moment. Alerts and practice
money only: no keys, no orders, nothing is ever bought or sold for real.

A single coin that drops is close to a coin toss. But when a large part of ALL strongly rising coins
drops hard within the same 24 hours, they usually bounce over the next 3 days, as long as the whole market
is rising (README, "Good dips"). Once an hour, on KuCoin's free public prices (coins with at least 500,000
dollars of trades a day):

1. Trend score of each coin: how far it has risen over 14, 30 and 60 days, measured in its own usual
   daily moves, from -1 to +1. From 0.5 it counts as "strongly rising".
2. "Dipped" = it lost more than 1.5 of its usual daily moves in the last 24 hours.
3. Only while Bitcoin is above its average price of the last 200 days. In falling markets dips lost money.
4. FIRST HALF: at least a third of the strongly rising coins dipped, and at least 5 of them.
   SECOND HALF: at least half of them did.
   Buy the 5 most traded dipped coins in equal parts, sell them 3 days later.

Runs inside the dip caller (/gooddip), or by itself:  python -m memebot.gooddip
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import requests

from .telegram import esc
from .trend import pct

log = logging.getLogger("gooddip")

HOUR, DAY = 3600, 86400
WINDOW = 70                     # days of daily prices: 60 for the trend and some spare
WINDOW_BTC = 210                # Bitcoin: 200 for its long average and some spare
LOOK_BACK = 144                 # hours looked at again after the bot was off
STATE_FILE = "good_dips.json"
START_USD = 1000.0
SOL_MINT = "So11111111111111111111111111111111111111112"
JUPITER = ("https://api.jup.ag", "https://lite-api.jup.ag")      # the second is its old address, as a backup


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24. Only calls after that day count as proof."""
    horizons: tuple = (14, 30, 60)  # days
    min_age: int = 30               # days of prices
    min_volume: float = 5e5         # dollars a day, last 7 full days
    rising: float = 0.5             # trend score of a strongly rising coin
    fall: float = 1.5               # usual daily moves lost in 24 hours
    least: int = 5                  # dipped coins needed
    steps: tuple = (0.33, 0.5)      # share of the strongly rising coins: first half, second half
    market: int = 200               # days: only while Bitcoin is above its average price of that time
    hold: int = 72                  # hours; also the pause before the same step can be called again
    basket: int = 5                 # most traded dipped coins to buy
    part: float = 0.5               # of the practice account, per step
    cost: float = 0.003             # per trade, at least
    fee: float = 0.001              # KuCoin's fee; the real gap between buyers and sellers is added
    too_late: int = 6               # hours after which a missed call isn't worth following


RULE = Rule()
# What the tests said (KuCoin, hourly prices, 515 coins, bought 1 hour after the call, 0.3% cost per trade)
TESTED = {0: "74 calls like this since 2020: +4.2% on average, 69 of 100 won, the worst lost 16%.",
          1: "48 calls like this since 2020: +6.7% on average, 69 of 100 won, the worst lost 9%."}
WEAK = "The rule was found by looking at those same years, so practice first."
WAIT_IN_DOLLARS = ("Money that waits is safer in dollars (USDC) than in SOL until then: since August 2021, SOL lost "
                   "about 30% a year in falling markets and gained about 55% a year in rising ones.")


class Coin:
    """Daily prices of one coin. Days are counted in UTC."""

    def __init__(self, candles: list, start: int):
        """candles: [unix seconds, open, close, dollars], oldest first; start: first day asked for."""
        self.o, self.v = {}, {}
        q = [x for x in candles if x[1] > 0 and x[2] > 0]
        first = int(q[0][0] // DAY) if q else 10 ** 9
        self.first = first + 1 if first > start + 1 else first       # the listing day isn't a full day
        close = None
        days = {int(t // DAY): (o, c, v) for t, o, c, v in q}
        for d in range(first, max(days, default=0) + 2):             # +1: tomorrow opens at today's close
            o, c, v = days.get(d, (close, close, 0.0))               # no trades: the price stays
            self.o[d], self.v[d], close = math.log(o), v, c

    def volume(self, day: int) -> float:
        """Dollars a day over the 7 full days before this one."""
        return sum(self.v.get(d, 0.0) for d in range(day - 7, day)) / 7

    def clues(self, now: float, px: float, ago: float, rule: Rule = RULE) -> tuple | None:
        """(trend score, move of the last 24 hours in usual daily moves, volume). None: leave this coin out."""
        day, part = int(now // DAY), now % DAY / DAY
        volume = self.volume(day)
        if day - self.first < rule.min_age or volume < rule.min_volume or day - 1 not in self.o or px <= 0 or ago <= 0:
            return None
        p, last = math.log(px), math.log(px / ago)
        moves = [self.o[d + 1] - self.o[d] for d in range(max(day - 30, self.first), day - 1)]
        usual = math.sqrt((last ** 2 + sum(m * m for m in moves)) / (1 + len(moves)))
        usual = min(0.4, max(0.02, usual))
        score = 0.0
        for n in rule.horizons:
            a, b = self.o[max(day - n, self.first)], self.o[max(day - n + 1, self.first)]
            score += max(-1.0, min(1.0, (p - (1 - part) * a - part * b) / (usual * math.sqrt(n))))
        return score / len(rule.horizons), last / usual, volume


DOLLARS = {"USDC", "USDG", "USDE", "USD1", "FDUSD", "PYUSD", "TUSD", "DAI"}


class KuCoin:
    """Public prices, no account or key needed. The limit is 2,000 points per 30 seconds; this uses about half."""
    SPOT, FUTURES = "https://api.kucoin.com/api/v1", "https://api-futures.kucoin.com/api/v1"

    def __init__(self, session=None, gap: float = 0.1):
        self.s, self.gap = session or requests.Session(), gap
        self.last, self.lock = 0.0, threading.Lock()
        self.spread: dict = {}

    def ask(self, url: str, tries: int = 5, **q):
        why = ""
        for k in range(tries):
            with self.lock:                              # one request per gap, whoever asks
                self.last = max(time.time(), self.last + self.gap)
                wait = self.last - time.time()
            time.sleep(max(0.0, wait))
            try:
                r = self.s.get(url, params=q, timeout=20)
                if r.status_code == 200 and (x := r.json()).get("code") == "200000":
                    return x.get("data")
                why = f"HTTP {r.status_code}"
            except (requests.RequestException, ValueError) as e:
                why = type(e).__name__
            if k + 1 < tries:
                time.sleep(self.gap * 15 * (k + 1))
        raise ConnectionError(f"KuCoin: {why}")

    def coins(self) -> list:
        """Coins with a dollar pair that also have a futures contract: leaves out stocks, dollars and test coins."""
        pairs = {x["symbol"] for x in self.ask(self.SPOT + "/market/allTickers")["ticker"]}
        out = set()
        for c in self.ask(self.FUTURES + "/contracts/active"):
            if c.get("assetClass") != "CRYPTO" or c.get("marketStage") == "PRE_MARKET" or c["quoteCurrency"] != "USDT":
                continue
            b = {"XBT": "BTC"}.get(c["baseCurrency"], c["baseCurrency"])
            for many in ("1000000", "10000", "1000", "1M"):          # 1000BONK is BONK
                if b.startswith(many) and b[len(many):] + "-USDT" in pairs:
                    b = b[len(many):]
            if b + "-USDT" in pairs:
                out.add(b)
        return sorted(out)

    def prices(self, tries: int = 5) -> dict:
        """{coin: (price now, price 24 hours ago)}"""
        out = {}
        for x in self.ask(self.SPOT + "/market/allTickers", tries)["ticker"]:
            if x["symbol"].endswith("-USDT") and x.get("last") and x.get("open"):
                c, px = x["symbol"][:-5], float(x["last"])
                if px > 0 and float(x["open"]) > 0:
                    out[c] = (px, float(x["open"]))
                    buy, sell = float(x.get("buy") or px), float(x.get("sell") or px)
                    self.spread[c] = max(0.0, (sell - buy) / 2 / px)
        return out

    def most_traded(self, now: float, n: int, also: tuple = ()) -> tuple[list, dict]:
        """([the n coins with the most trades], {coin: dollars a day} of those and of the coins in `also`), both
        over the last 7 full days, without dollar coins. Only the 3 x n busiest of today are looked up."""
        known, day = set(self.coins()) - DOLLARS, int(now // DAY)
        today = {x["symbol"][:-5]: float(x.get("volValue") or 0)
                 for x in self.ask(self.SPOT + "/market/allTickers")["ticker"] if x["symbol"].endswith("-USDT")}
        look = sorted((c for c in known if c in today), key=lambda c: -today[c])[:3 * n]
        look += [c for c in also if c in today and c not in look]
        volume = {c: sum(x[3] for x in self.candles(c, "1day", (day - 7) * DAY, day * DAY)) / 7 for c in look}
        return sorted((c for c in look if c in known), key=lambda c: -volume[c])[:n], volume

    def candles(self, coin: str, kind: str, start: float, now: float, tries: int = 5) -> list:
        """[[unix seconds, open, close, dollars]], oldest first; kind: 1day, 1hour or 1min."""
        q = self.ask(self.SPOT + "/market/candles", tries, symbol=f"{coin}-USDT", type=kind, startAt=int(start),
                     endAt=int(now))
        return sorted([int(x[0]), float(x[1]), float(x[2]), float(x[6])] for x in q or [])


def on_solana(prices: dict, session=None, gap: float = 1.1, min_pool: float = 5e5) -> dict:
    """{coin: address} of the coins a Solana wallet can buy: a token Jupiter has verified, with the same
    symbol, the same price (within 2%) and enough money in its pools."""
    s, out = session or requests.Session(), {}
    for k, (c, px) in enumerate(prices.items()):
        if c == "SOL":
            out[c] = SOL_MINT
            continue
        for host in JUPITER:
            try:
                time.sleep(gap if k else 0)
                r = s.get(host + "/tokens/v2/search", params={"query": c}, timeout=15).json()
                fit = [t for t in r if t.get("isVerified") and str(t.get("symbol", "")).upper().lstrip("$") == c.upper()
                       and abs((t.get("usdPrice") or 0) / px - 1) < 0.02 and (t.get("liquidity") or 0) >= min_pool]
                if fit:
                    out[c] = max(fit, key=lambda t: t["liquidity"])["id"]
                break
            except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError) as e:
                log.debug("Jupiter search %s: %s", c, e)
    return out


def usd(px: float) -> str:
    """Price with 4 digits that matter, never as 1e-05."""
    return f"${px:,.{0 if px >= 1000 else max(2, 3 - math.floor(math.log10(px)))}f}"


def clock(t: float) -> str:
    x = time.localtime(t)
    return f"{time.strftime('%a', x)} {x.tm_mday} {time.strftime('%b %H:%M', x)}"


class GoodDips:
    """Checks the market once an hour, sends the calls, and follows them with practice money."""

    def __init__(self, send=print, path: str | None = STATE_FILE, api: KuCoin | None = None, solana=on_solana):
        self.send, self.path, self.api, self.solana = send, path, api or KuCoin(), solana
        self.lock = threading.RLock()
        self.coins: dict = {}
        self.btc: Coin | None = None                     # Bitcoin with a longer past
        self.day = None                                  # day of the loaded prices
        self.busy, self.problem = False, ""
        self.new_account(START_USD)
        if path and Path(path).exists():
            try:
                x = json.loads(Path(path).read_text(encoding="utf-8"))
                self.on, self.t0, self.hour, self.last, self.told, self.usd0, self.cash, self.lots, self.past = (
                    bool(x["on"]), float(x["t0"]), int(x["hour"]), [float(t) for t in x["last"]],
                    [x["told"][0], float(x["told"][1])], float(x["usd0"]), float(x["cash"]), list(x["lots"]),
                    list(x["past"]))
                self.last[len(RULE.steps) - 1]           # one time for each step
            except (ValueError, KeyError, TypeError, IndexError, OSError) as e:
                log.error("%s can't be read (%s): starting a new practice account", path, type(e).__name__)
                os.replace(path, path + ".bad")
                self.new_account(START_USD)

    def new_account(self, usd_: float):
        self.on, self.t0, self.hour = True, time.time(), 0
        self.last = [0.0] * len(RULE.steps)              # when each step was last called
        self.told: list = [None, 0.0]                    # the last message about the market: rising or not, when
        self.usd0 = self.cash = usd_
        self.lots: list = []                             # open calls
        self.past: list = []                             # finished calls, and the ones missed

    def save(self):
        if self.path:
            x = {k: getattr(self, k) for k in ("on", "t0", "hour", "last", "told", "usd0", "cash", "lots", "past")}
            Path(self.path + ".tmp").write_text(json.dumps(x), encoding="utf-8")
            os.replace(self.path + ".tmp", self.path)

    # ---------- looking at the market ----------
    def candles(self, names: list, kind: str, start: float, now: float) -> dict:
        """{coin: candles}, 4 coins at a time. Raises if more than 1 in 10 can't be loaded."""
        out, failed = {}, []

        def one(c):
            if len(failed) <= 0.1 * len(names):          # else: no connection, don't try them all
                try:
                    out[c] = self.api.candles(c, kind, start, now)
                except ConnectionError as e:
                    failed.append(e)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, names))
        if len(failed) > 0.1 * len(names):
            raise failed[-1]
        return out

    def load(self, now: float):
        """Daily prices of all coins, once a day."""
        day = int(now // DAY)
        if self.day != day:
            start, long_ago = day - WINDOW, day - WINDOW_BTC
            btc = Coin(self.api.candles("BTC", "1day", long_ago * DAY, now), long_ago)
            q = self.candles(self.api.coins(), "1day", start * DAY, now)
            self.coins, self.btc, self.day = {c: Coin(x, start) for c, x in q.items() if x}, btc, day

    def look(self, now: float, px: dict) -> tuple[dict, list]:
        """(clues of the strongly rising coins, those of them that dipped, most traded first)"""
        up = {}
        for c, coin in self.coins.items():
            if c in px and (q := coin.clues(now, *px[c])) and q[0] >= RULE.rising:
                up[c] = q
        return up, sorted((c for c, q in up.items() if q[1] < -RULE.fall), key=lambda c: -up[c][2])

    def line(self, now: float) -> float:
        """Bitcoin's average price of the last 200 days."""
        day = int(now // DAY)
        q = [self.btc.o[d] for d in range(day - RULE.market + 1, day + 1) if d in self.btc.o]
        if len(q) < 0.9 * RULE.market:
            raise ConnectionError("KuCoin: Bitcoin's prices are missing")
        return math.exp(sum(q) / len(q))

    def above(self, now: float, px: dict) -> float:
        """How far Bitcoin is above that average: 0.1 = 10% above, below zero = a falling market."""
        if "BTC" not in px:
            raise ConnectionError("KuCoin: no Bitcoin price")
        return px["BTC"][0] / self.line(now) - 1

    def fires(self, t: float, rising: int, dipped: int) -> list:
        """Steps called at this moment: true now, and not called within the last 3 days."""
        out = [k for k, share in enumerate(RULE.steps)
               if dipped >= RULE.least and dipped >= share * rising and t - self.last[k] >= RULE.hold * HOUR]
        for k in out:
            self.last[k] = t
        return out

    def look_back(self, hour: int) -> list:
        """The hours while the bot was off: [(steps, time, clues, dipped coins)] of the calls it would have sent."""
        a = max(self.hour + 1, hour - LOOK_BACK)
        busy = [c for c, x in self.coins.items()
                if c == "BTC" or any(x.volume(d) >= RULE.min_volume for d in range(a // 24, hour // 24 + 1))]
        opens = {}
        for c, q in self.candles(busy, "1hour", (a - 25) * HOUR, hour * HOUR).items():
            p, close = {}, None
            days = {t // HOUR: (o, cl) for t, o, cl, _ in q}
            for h in range(a - 25, hour + 1):
                o, close = days.get(h, (close, close))   # no trades: the price stays
                if o:
                    p[h] = o
            opens[c] = p
        out = []
        for h in range(a, hour):
            px = {c: (p[h], p[h - 24]) for c, p in opens.items() if h in p and h - 24 in p}
            up, dipped = self.look(h * HOUR, px)
            if self.above(h * HOUR, px) >= 0 and (steps := self.fires(h * HOUR, len(up), len(dipped))):
                out.append((steps, h * HOUR, up, dipped))
        return out

    def check(self, now: float | None = None) -> bool:
        """The hourly check. Returns False if this hour is already done."""
        now = now or time.time()
        hour = int(now // HOUR)
        if self.hour >= hour:
            return False
        self.busy, new, last = True, self.hour == 0, list(self.last)
        try:
            self.load(now)
            calls = self.look_back(hour) if self.hour < hour - 1 else []
            px = self.api.prices()
            due = [self.price_then(x, now) for x in self.lots]
            up, dipped = self.look(now, px)
            above = self.above(now, px)
            if above >= 0 and (steps := self.fires(now, len(up), len(dipped))):
                calls.append((steps, now, up, dipped))
            fresh = [x for x in calls if now - x[1] <= RULE.too_late * HOUR]
            mints = self.solana({c: px[c][0] for x in fresh for c in x[3][:20] if c in px}) if fresh else {}
            with self.lock:
                texts = self.sell_due(now, px, due)
                texts += [self.call(*x, now, px, mints) if x in fresh else self.too_late(*x)
                          for x in calls if x in fresh or not new]
                if (above >= 0) != self.told[0] and now - self.told[1] >= RULE.hold * HOUR:
                    texts.append(self.market_text(above, self.line(now)))
                    self.told = [above >= 0, now]
                self.hour = hour
                self.save()
        except Exception:
            self.last = last                             # the whole hour is tried again later
            raise
        finally:
            self.busy = False
        self.problem = ""
        for text in texts:
            self.send(text)
        return True

    # ---------- calls and practice money ----------
    def cost(self, c: str) -> float:
        return max(RULE.cost, RULE.fee + self.api.spread.get(c, 0.0))

    def worth(self, px: dict) -> float:
        return self.cash + sum(p["n"] * self.price(c, p, px) for x in self.lots for c, p in x["coins"].items())

    @staticmethod
    def price(c: str, p: dict, px: dict) -> float:
        return px[c][0] if c in px else p["last"]

    def call(self, steps: list, t: float, up: dict, dipped: list, now: float, px: dict, mints: dict) -> str:
        """A good dip: buy with practice money and write the message."""
        coins = [c for c in dipped if c in px][:RULE.basket]
        money = min(self.cash, self.worth(px) * RULE.part * len(steps))
        lot = dict(steps=steps, t=t, bought=now, due=now + RULE.hold * HOUR, usd=money, rising=len(up),
                   dipped=len(dipped), sol=[px["SOL"][0], "SOL" in up] if "SOL" in px else None, coins={})
        for c in coins:
            p = px[c][0]
            paid = p * (1 + self.cost(c))
            lot["coins"][c] = {"n": money / len(coins) / paid, "px": p, "paid": paid, "last": p}
        self.cash -= money
        self.lots.append(lot)
        log.info("good dip %s: %d of %d strongly rising coins, buying %s", steps, len(dipped), len(up),
                 ", ".join(coins))
        return self.call_text(lot, px, mints)

    def call_text(self, x: dict, px: dict, mints: dict) -> str:
        first, both, late = x["steps"] == [0], len(x["steps"]) > 1, (x["bought"] - x["t"]) / HOUR
        title = "GOOD DIP" + ("" if both else ": first half" if first else ": second half")
        others = "\n".join([f"• {esc(c)} <code>{esc(m)}</code>" for c, m in mints.items() if c != "SOL"][:6])
        sol = ("" if not x["sol"] else
               "SOL itself is the simplest choice. It's rising strongly, and on past dips like this it made +6% on "
               "average, 7 of 10 won." if x["sol"][1] else
               "SOL isn't rising strongly now, so better leave it: on past dips only 4 of 10 won.")
        wallet = [q for q in (sol, others and "Dropped coins you can buy there (+3% to +4% in tests):\n" + others) if q]
        how_much = ("Use all of the money you keep for dips: both steps came at once." if both else
                    "Use half of the money you keep for dips. If half of the rising coins drop, I call the other half."
                    if first else "This is for the other half of the money you keep for dips.")
        buy = [f"• {esc(c)} {px[c][0] / px[c][1] - 1:+.0%}, now {usd(p['px'])}" for c, p in x["coins"].items()]
        return (
            f"{'🟢' if first else '🟢🟢'} <b>{title}</b>\n"
            f"{x['dipped']} of {x['rising']} strongly rising coins dropped hard together in the last 24 hours, in a "
            "rising market."
            + (f" It started {late:.0f} hours ago, while I was off." if late >= 1 else "") + "\n\n"
            "<b>Buy in equal parts, best within 6 hours:</b>\n" + "\n".join(buy)
            + f"\n<b>Sell all of it on {clock(x['due'])}</b> (3 days). I'll tell you.\n{how_much}\n\n"
            + ("👛 <b>With a Solana wallet:</b> " + "\n".join(wallet) + "\n\n" if wallet else "")
            + f"Tests: {TESTED[x['steps'][-1]]} {WEAK}"
        )

    @staticmethod
    def market_text(above: float, line: float) -> str:
        """Are dips worth buying now? Sent at the first start and whenever that changes."""
        if above >= 0:
            return (f"🌤 <b>Good dips: the market is rising</b>\nBitcoin is {above:.0%} above its average price of "
                    f"the last 200 days ({usd(line)}). In such markets, hard drops of many strong coins usually "
                    "bounced, so I call them. That's rare: /gooddip shows how close one is.")
        return (f"🌧 <b>Good dips: better not now</b>\nBitcoin is {-above:.0%} below its average price of the last "
                f"200 days ({usd(line)}). In such falling markets even good-looking dips lost money in tests, so I "
                f"don't call any. {WAIT_IN_DOLLARS}\nI'll tell you when that changes. More: /gooddip")

    def too_late(self, steps: list, t: float, up: dict, dipped: list) -> str:
        self.past.append(dict(steps=steps, t=t, missed=True))
        return (f"⚪ You missed a good dip on {clock(t)}, while I was off: {len(dipped)} of {len(up)} strongly rising "
                f"coins dropped hard together. It's too late to follow: a good part of the bounce went to people who "
                f"bought within {RULE.too_late} hours.")

    def price_then(self, x: dict, now: float) -> dict:
        """Prices of the hour a call was due, if the bot was off at that time."""
        out = {}
        if now >= x["due"] + 2 * HOUR:
            for c in {*x["coins"], *(["SOL"] if x["sol"] else [])}:
                if q := self.api.candles(c, "1hour", x["due"], x["due"] + 6 * HOUR):
                    out[c] = (q[0][1], q[0][1])
        return out

    def sell_due(self, now: float, px: dict, then: list) -> list:
        """Sell the calls that are 3 days old and write how they went."""
        texts = []
        for x, old in zip(list(self.lots), then):
            for c, p in x["coins"].items():
                p["last"] = self.price(c, p, px)
            if now < x["due"]:
                continue
            at = {**px, **old}
            back = {c: self.price(c, p, at) * (1 - self.cost(c)) for c, p in x["coins"].items()}
            self.cash += sum(p["n"] * back[c] for c, p in x["coins"].items())
            self.lots.remove(x)
            done = dict(steps=x["steps"], t=x["t"],
                        result=sum(back[c] / p["paid"] - 1 for c, p in x["coins"].items()) / len(x["coins"]),
                        coins={c: round(self.price(c, p, at) / p["px"] - 1, 4) for c, p in x["coins"].items()},
                        sol=[round(at["SOL"][0] / x["sol"][0] - 1, 4), x["sol"][1]]
                        if x["sol"] and "SOL" in at else None)
            self.past.append(done)
            texts.append(self.result_text(done, px))
        return texts

    def result_text(self, d: dict, px: dict) -> str:
        sol = f"\nSOL itself: {pct(d['sol'][0])}" if d["sol"] and "SOL" not in d["coins"] else ""
        return (f"{'✅' if d['result'] > 0 else '❌'} <b>3 days are over: sell the coins of the good dip of "
                f"{clock(d['t'])}</b>\n" + ", ".join(f"{esc(c)} {pct(r)}" for c, r in d["coins"].items())
                + f"{sol}\nTogether, after costs: <b>{pct(d['result'])}</b>\n"
                f"Practice account: ${self.worth(px):,.2f}. {self.score()}")

    def score(self) -> str:
        r = [x["result"] for x in self.past if not x.get("missed")]
        if not r:
            return "No finished calls yet."
        return (f"{len(r)} finished call{'s' if len(r) > 1 else ''}: {sum(x > 0 for x in r)} won, "
                f"{pct(sum(r) / len(r))} on average.")

    # ---------- Telegram ----------
    def run(self, stop: threading.Event):
        while not stop.is_set():
            wait = 20.0
            try:
                now = time.time()
                if self.on and now % HOUR > 15 and now % DAY > 60 and self.hour < int(now // HOUR):
                    if self.day != int(now // DAY):
                        log.info("good dips: loading prices, takes about a minute")
                    self.check(now)
            except Exception as e:
                self.problem = f"{type(e).__name__}: {e}"
                log.warning("good dips: %s, trying again in 3 minutes", self.problem)
                wait = 180.0
            stop.wait(wait)

    def status(self) -> str:
        head = f"<b>🟢 Good dips</b> {'▶️ on' if self.on else '⏸ off'}\n"
        if self.day is None:
            return head + (f"No prices yet ({esc(self.problem)}). It keeps trying." if self.problem
                           else "Loading prices, about a minute." if self.on else "Start with /gooddip on.")
        try:
            now, px = time.time(), self.api.prices(tries=1)
            self.above(now, px)
        except Exception as e:
            return head + f"No fresh prices ({esc(e)}). Try again in a minute."
        with self.lock:
            up, dipped = self.look(now, px)
            need, above = max(RULE.least, math.ceil(RULE.steps[0] * len(up))), self.above(now, px)
            lines = [head + (f"🌤 Rising market: Bitcoin is {above:.0%} above its 200-day average." if above >= 0 else
                             f"🌧 Falling market: Bitcoin is {-above:.0%} below its 200-day average. No calls until "
                             f"it's above {usd(self.line(now))}, because dips lost money in such markets. "
                             + WAIT_IN_DOLLARS),
                     f"Now {len(up)} coin{'s rise' if len(up) != 1 else ' rises'} strongly, {len(dipped)} of them "
                     "dropped hard in the last 24 hours." + (f" A call needs {need}." if above >= 0 else "")]
            if up:
                lines.append("Rising: " + ", ".join(
                    f"{esc(c)}{'🔻' if c in dipped else ''}" for c in sorted(up, key=lambda c: -up[c][2])[:12])
                    + (f" and {len(up) - 12} more" if len(up) > 12 else ""))
            for x in self.lots:
                v = sum(self.price(c, p, px) / p["paid"] - 1 for c, p in x["coins"].items()) / len(x["coins"])
                lines.append(f"\nOpen call of {clock(x['t'])}: {', '.join(map(esc, x['coins']))}, now {pct(v)}. "
                             f"Sell on {clock(x['due'])}.")
            v = self.worth(px)
            lines.append(f"\nPractice account: ${v:,.2f} ({pct(v / self.usd0 - 1)}). {self.score()}")
            for x in self.past[-5:]:
                lines.append(f"• {clock(x['t'])}: " + ("missed, the bot was off" if x.get("missed") else
                                                       f"{pct(x['result'])} ({', '.join(map(esc, x['coins']))})"))
        return "\n".join(lines) + "\n\n" + ABOUT

    def command(self, arg: str) -> str:
        a = arg.strip().lower().split()
        if a and a[0] in ("on", "off"):
            with self.lock:
                self.on = a[0] == "on"
                self.save()
        elif a and a[0] == "reset":
            try:
                money = float(a[1].replace("$", "").replace(",", "")) if len(a) > 1 else START_USD
            except ValueError:
                money = 0
            if not 50 <= money <= 1e7:
                return "Usage: /gooddip reset 1000 (a new practice account with 1,000 dollars)"
            if self.busy:
                return "It's looking at the market right now. Try again in a minute."
            with self.lock:
                hour, last, told = self.hour, self.last, self.told
                self.new_account(money)
                self.hour, self.last, self.told = hour, last, told
                self.save()
            return f"🔄 New practice account with ${money:,.0f}."
        elif a:
            return "Use /gooddip, /gooddip on, /gooddip off or /gooddip reset 1000"
        return self.status()


ABOUT = ("<b>How it works</b>: once an hour I look at about 450 coins. When at least a third of the strongly rising "
         "ones drop hard within the same 24 hours, in a rising market, I call a dip to buy and tell you 3 days later "
         "to sell. In tests that happened 5 to 18 times a year, and not once in 2022, when the market fell all year.\n"
         "Test results: README, \"Good dips\". Stop: /gooddip off, start again: /gooddip reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    def show(text):
        for tag in ("<b>", "</b>", "<code>", "</code>"):
            text = text.replace(tag, "")
        print("\n" + text + "\n", flush=True)

    gd, stop = GoodDips(send=show), threading.Event()
    log.info("good dips (alerts and practice money only). Ctrl+C to stop.")
    try:
        gd.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
