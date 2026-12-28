"""Crash calls: when Bitcoin, ETH and SOL crash together, buy SOL or the coins that fell hardest, and sell
4 hours later. Alerts and practice money only: no keys, no orders, nothing is ever bought or sold for real.

In a sudden crash many traders are forced to sell at any price. Once that is over, prices usually spring
back within hours, as long as the whole market is rising (README, "Crash calls"). Once a minute, on
KuCoin's free public prices:

1. How far did each of the three fall in the last 1, 2 and 4 hours, measured in its usual hourly move of
   the last 30 days? 10 usual moves in 1 hour count as a score of 1, so do 8 x 1.4 in 2 hours and 7 x 2 in
   4 hours; a fall twice as deep counts as 2, and so on. The worst of the three times counts.
2. CRASH = the average score of the three coins reaches 1. Each coin counts with 2 at most, so one coin that
   falls alone, or one wrong price, is never a crash.
3. Buy half at once and half 10 minutes later, sell everything 4 hours after the call. No new call during
   these 4 hours. Three ways, each with its own practice account: SOL; the 3 big Solana coins that fell hardest
   in the last 4 hours; the 3 that fell hardest of the 20 most traded coins.
4. Only while Bitcoin is above its average price of the last 200 days. In falling markets crashes made about
   nothing in tests: those are shown and followed too, but only to watch, without practice money.

Runs inside the dip caller (/crash), or by itself:  python -m memebot.crash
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

from .gooddip import DAY, HOUR, SOL_MINT, KuCoin, clock, usd
from .telegram import esc, plain, swap_link
from .trend import pct

log = logging.getLogger("crash")

LOOK_BACK = 1200                # minutes looked at again after the bot was off
STATE_FILE = "crash_calls.json"
START_USD = 1000.0
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
# Big Solana coins and their addresses. A swap costs 0.1% to 0.7% there and back for $1,000 (December 2026)
SOLANA = {
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "PENGU": "2zMMhcVQEXDtdE6vsFS7S7D5oUodfJHE8vd1gnBouauv",
    "FARTCOIN": "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump",
    "PUMP": "pumpCmXqMfrsAkQ5r49WcJnRayYRqmXz6ae8H7H9Dfn",
    "TRUMP": "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN",
    "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
    "PYTH": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
    "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",
    "MEW": "MEW1gQWJ3nEXg2qgERiKu7FAFj79PHvQVREQUzScPP5",
    "RENDER": "rndrizKT3MK1iimdxRdWabcF7Zg7AR5T4nud4EkHBof",
}
WAYS = {"sol": ("1️⃣", "SOL"), "solana": ("2️⃣", "3 Solana coins"), "any": ("3️⃣", "3 of the 20 most traded")}


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24. Only calls after that day count as proof."""
    coins: tuple = ("BTC", "ETH", "SOL")
    falls: tuple = ((60, 10.0), (120, 8.0), (240, 7.0))     # minutes, usual hourly moves (x root of the hours)
    most: float = 2.0               # a coin's score counts with this at most (this changed none of the past calls)
    usual: int = 720                # hours for the usual hourly move
    hold: int = 240                 # minutes; also the shortest time between two calls
    market: int = 200               # days: money only while Bitcoin is above its average price of that time
    cost: float = 0.0015            # per trade in SOL
    too_late: int = 20              # minutes after which a missed call isn't worth following
    wait: int = 10                  # minutes between the first and the second half of the purchase
    pick: int = 3                   # coins that fell hardest: buy so many, in equal parts
    of: int = 20                    # out of so many most traded ones
    spare: int = 2                  # show so many more, in case an exchange doesn't have one of them
    fell: int = 240                 # minutes before the call in which they fell
    min_volume: float = 5e5         # dollars a day a Solana coin needs on KuCoin
    cost_coins: float = 0.003       # per trade in one of these coins


RULE = Rule()
# What the tests said (1-minute prices, half bought 1 minute after the call and half after 10, 0.3% cost per call, 0.6%
# for Solana's coins): 38 calls since July 2019 on KuCoin, and 26 from July 2016 to June 2019 on Coinbase, years the
# rule had not seen when it was frozen
TESTED = {"sol": "+4.0% on average, 75 of 100 won, the worst lost 13% (64 calls since 2016)",
          "solana": "+12% on average, but only 8 calls since 2024: too few to be sure",
          "any": "+7.7% on average, 92 of 100 won (38 calls since 2019). All bought at once, the worst lost 15%"}
WATCH = ("In tests, 28 crashes came while the market was falling like now: about half of them won, and the average "
         "over several coins was about zero. So this is only to watch. I'll tell you in 4 hours how it went.")


def usual_move(opens: list) -> float:
    """Usual hourly move: root mean square of the moves between these hourly opening prices (logs)."""
    q = [(b - a) ** 2 for a, b in zip(opens, opens[1:])]
    return min(0.2, max(0.002, math.sqrt(sum(q) / len(q))))


class Caller:
    """What crash calls and quick crashes (quick.py) share: the prices of some coins minute by minute, their usual
    hourly moves, Bitcoin against its 200-day average, the file with the practice money, and on, off and reset."""
    NAME, KEEP = "", ()             # the Telegram command, and what the file keeps

    def __init__(self, send, path: str | None, api: KuCoin | None, rule, coins: tuple, back: int):
        self.send, self.path, self.api = send, path, api or KuCoin()
        self.rule, self.coins, self.back = rule, coins, back     # back: minutes a rule looks back
        self.lock = threading.RLock()
        self.close: dict = {c: {} for c in coins}        # log of the closing price of each minute
        self.opens: dict = {c: {} for c in coins}        # log of the opening price of each hour
        self.usuals: dict = {c: {} for c in coins}       # {hour: its usual hourly move at that time}
        self.now: dict = {}                              # newest prices
        self.days: tuple = (0, [])                       # Bitcoin's daily opening prices (logs), and their day
        self.problem = ""
        self.new_account(START_USD)
        if path and Path(path).exists():
            try:
                self.read(json.loads(Path(path).read_text(encoding="utf-8")))
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
                log.error("%s can't be read (%s): starting a new practice account", path, type(e).__name__)
                os.replace(path, path + ".bad")
                self.new_account(START_USD)

    def save(self):
        if self.path:
            x = {k: getattr(self, k) for k in self.KEEP}
            Path(self.path + ".tmp").write_text(json.dumps(x), encoding="utf-8")
            os.replace(self.path + ".tmp", self.path)

    # ---------- looking at the market ----------
    def load(self, c: str, now: float):
        """The newest prices of a coin: minutes since the last look, hours once an hour."""
        minute, hour = int(now // 60) - 1, int(now // HOUR)
        old = self.close[c]
        first = minute - LOOK_BACK - self.back - 30      # KuCoin sends up to 1,500 minutes at once
        start = max(old) - 2 if old and max(old) > first else first
        q = self.api.candles(c, "1min", start * 60, now + 60, tries=2)
        if not q or q[-1][0] // 60 < minute - 5:
            raise ConnectionError(f"KuCoin: no fresh prices of {c}")
        self.now[c] = q[-1][2]
        old.update({int(t // 60): math.log(close) for t, _, close, _ in q if close > 0})
        for m in range(max(first, min(old)) + 1, minute + 2):
            if m not in old:
                old[m] = old[m - 1]                      # no trades: the price stays
        self.close[c] = {m: p for m, p in old.items() if m >= first}
        if hour not in self.opens[c]:
            q = self.api.candles(c, "1hour", (hour - self.rule.usual - 30) * HOUR, now + 60, tries=2)
            p, close = {}, None
            have = {int(t // HOUR): (o, cl) for t, o, cl, _ in q if o > 0 and cl > 0}
            for h in range(hour - self.rule.usual - 30, hour + 1):
                o, close = have.get(h, (close, close))
                if o:
                    p[h] = math.log(o)
            if len(p) < self.rule.usual:
                raise ConnectionError(f"KuCoin: prices of {c} are missing")
            self.opens[c], self.usuals[c] = p, {}

    def usual(self, c: str, hour: int) -> float:
        p, known = self.opens[c], self.usuals[c]
        if hour not in known:
            known[hour] = usual_move([p[h] for h in range(hour - self.rule.usual, hour + 1) if h in p])
        return known[hour]

    def score(self, minute: int) -> tuple[float, dict]:
        """How hard BTC, ETH and SOL crash together: (average score, {coin: (its score, minutes of its worst fall,
        that fall)}) at the end of this minute."""
        out = {}
        for c in RULE.coins:
            p, usual = self.close[c], self.usual(c, minute // 60)
            out[c] = max(((p[minute - w] - p[minute]) / (usual * math.sqrt(w / 60)) / k, w,
                          math.exp(p[minute] - p[minute - w]) - 1) for w, k in RULE.falls if minute - w in p)
        return sum(min(RULE.most, x[0]) for x in out.values()) / len(out), out

    def market(self, now: float) -> float:
        """How far Bitcoin is above its average price of the last 200 days, below zero = a falling market."""
        day, q = int(now // DAY), []
        if self.days[0] != day:
            try:
                q = self.api.candles("BTC", "1day", (day - self.rule.market + 1) * DAY, now + 60, tries=2)
            except ConnectionError:
                if not self.days[1]:
                    raise
            if len(q) >= 0.9 * self.rule.market:
                self.days = (day, [math.log(x[1]) for x in q])
            elif not self.days[1]:                       # yesterday's average is nearly the same
                raise ConnectionError("KuCoin: Bitcoin's prices are missing")
        return math.exp(math.log(self.now["BTC"]) - sum(self.days[1]) / len(self.days[1])) - 1

    def price_at(self, coins: set, t: float, now: float) -> dict:
        """The prices at that moment. More than 2 minutes ago (the bot was off): the closing prices of that minute."""
        if now - t < 120:
            q = self.api.prices(tries=2)
            return {c: q[c][0] for c in coins if c in q}
        q = {c: self.api.candles(c, "1min", t, t + 3600, tries=2) for c in coins}
        return {c: x[0][2] for c, x in q.items() if x}

    def lists(self, now: float):
        """More to load now and then, after the check of a minute."""

    # ---------- Telegram ----------
    def run(self, stop: threading.Event):
        while not stop.is_set():
            try:
                if self.on:
                    self.check()
                    self.lists(time.time())
            except Exception as e:
                if not self.problem:
                    log.warning("/%s: %s: %s, trying again every minute", self.NAME, type(e).__name__, e)
                self.problem = f"{type(e).__name__}: {e}"
            stop.wait(62 - time.time() % 60)             # 2 seconds after the next full minute

    def command(self, arg: str) -> str:
        a = arg.strip().lower().split()
        if a and a[0] in ("on", "off"):
            with self.lock:
                if a[0] == "on" and not self.on:
                    self.minute = type(self.minute)()    # don't look back at the time it was off
                self.on = a[0] == "on"
                self.save()
        elif a and a[0] == "reset":
            try:
                money = float(a[1].replace("$", "").replace(",", "")) if len(a) > 1 else START_USD
            except ValueError:
                money = 0
            if not 50 <= money <= 1e7:
                return f"Usage: /{self.NAME} reset 1000 (a new practice account with 1,000 dollars)"
            with self.lock:
                minute, last = self.minute, self.last
                self.new_account(money)
                self.minute, self.last = minute, last
                self.save()
            return f"🔄 New practice account with ${money:,.0f}."
        elif a:
            return f"Use /{self.NAME}, /{self.NAME} on, /{self.NAME} off or /{self.NAME} reset 1000"
        return self.status()


class CrashCalls(Caller):
    """Looks at the three coins once a minute, sends the calls, and follows them with practice money."""
    NAME, KEEP = "crash", ("on", "minute", "last", "usd0", "cash", "lot", "past")

    def __init__(self, send=print, path: str | None = STATE_FILE, api: KuCoin | None = None):
        self.top: list = []                              # the most traded coins
        self.solana: list = []                           # the big Solana coins with enough trades
        self.listed, self.again = 0, 0.0                 # day of these two lists, and when to try again
        super().__init__(send, path, api, RULE, RULE.coins, RULE.falls[-1][0])

    def new_account(self, usd_: float):
        self.on, self.minute, self.last = True, 0, 0.0   # minute: the last one looked at; last: time of the last call
        self.usd0 = usd_
        self.cash = {way: usd_ for way in WAYS}          # one practice account for each way
        self.lot: dict | None = None                     # the open call
        self.past: list = []                             # finished calls, and the ones missed

    def read(self, x: dict):
        self.on, self.minute, self.last, self.usd0, self.cash, self.lot, self.past = (
            bool(x["on"]), int(x["minute"]), float(x["last"]), float(x["usd0"]),
            {way: float(x["cash"][way]) for way in WAYS}, dict(x["lot"]) if x["lot"] else None, list(x["past"]))

    def check(self, now: float | None = None) -> bool:
        """The check of the last full minute, and of the ones before if the bot was off. False: already done."""
        now = now or time.time()
        minute = int(now // 60) - 1
        if minute <= self.minute:
            return False
        for c in RULE.coins:
            self.load(c, now)
        texts, above = [], self.market(now)
        with self.lock:
            if self.lot and self.lot["later"] and now >= self.lot["later"]:
                texts.append(self.second(now))
            if self.lot and now >= self.lot["due"]:
                texts.append(self.sell(now))
            first = max(self.minute, minute - LOOK_BACK) + 1 if self.minute else minute - RULE.too_late + 1
            for m in range(first, minute + 1):
                t = (m + 1) * 60.0                       # the moment this minute was over
                if t - self.last >= RULE.hold * 60 and (q := self.score(m))[0] >= 1:
                    self.last = t
                    if now - t <= RULE.too_late * 60:
                        texts.append(self.call(t, now, q[1], above))
                    elif above >= 0:
                        texts.append(self.missed(t))
            self.minute = minute
            self.save()
        self.problem = ""
        for text in filter(None, texts):
            self.send(text)
        return True

    # ---------- which coins ----------
    def lists(self, now: float):
        """Once a day, to have them ready in a crash: the most traded coins, and the Solana coins with enough trades."""
        if self.listed == int(now // DAY) or now < self.again:
            return
        self.again = now + 600
        try:
            self.top, volume = self.api.most_traded(now, RULE.of, tuple(SOLANA))
        except ConnectionError as e:
            log.warning("crash calls: the list of coins didn't load (%s), trying again in 10 minutes", e)
            return
        self.solana = [c for c in SOLANA if volume.get(c, 0) >= RULE.min_volume]
        self.listed = int(now // DAY)

    def hardest(self, t: float, now: float) -> dict:
        """{way: {coin: (its fall in the 4 hours before the call, its price now)}}, the hardest falls first: the
        coins to buy, and a few more."""
        if not self.top:
            self.lists(now)
        minute = int(t // 60) - 1                        # the minute that made the call

        def look(c: str) -> tuple | None:
            try:
                q = self.api.candles(c, "1min", (minute - RULE.fell - 30) * 60, now + 60, tries=2)
            except ConnectionError:
                return None
            before = [x[2] for x in q if x[0] // 60 <= minute - RULE.fell and x[2] > 0]
            call = [x[2] for x in q if x[0] // 60 <= minute and x[2] > 0]
            return (call[-1] / before[-1] - 1, q[-1][2]) if before else None

        names = list(dict.fromkeys(self.top + self.solana))
        with ThreadPoolExecutor(8) as pool:
            seen = {c: x for c, x in zip(names, pool.map(look, names)) if x}
        out = {}
        for way, coins, least in (("solana", self.solana, RULE.pick), ("any", self.top, RULE.of // 2)):
            have = sorted((c for c in coins if c in seen), key=lambda c: seen[c][0])
            if len(have) >= least:                       # too few prices: no advice for this way
                out[way] = {c: seen[c] for c in have[:RULE.pick + RULE.spare]}
        return out

    # ---------- calls and practice money ----------
    @staticmethod
    def cost(way: str) -> float:
        return RULE.cost if way == "sol" else RULE.cost_coins

    def gain(self, way: str, prices: list, px: float) -> float:
        """What became of 1 dollar, spread over the purchases at these prices and sold at px. After costs."""
        cost = self.cost(way)
        return sum(px * (1 - cost) / (p * (1 + cost)) for p in prices) / len(prices)

    def worth(self, way: str, px: dict) -> float:
        """The practice account of one way, the coins it holds at these prices."""
        x = self.lot or {"buy": {}}
        return self.cash[way] + sum(x["part"][way] * len(b) * self.gain(way, b, px.get(c, b[-1]))
                                    for c, b in x["buy"].get(way, {}).items())

    def call(self, t: float, now: float, falls: dict, above: float) -> str:
        """A crash: buy the first half with practice money (or only watch it), and write the message."""
        watch, late = above < 0, (now - t) / 60
        found = self.hardest(t, now)
        picks = {way: dict(list(coins.items())[:RULE.pick]) for way, coins in found.items()}
        later = (now // 60 + RULE.wait) * 60.0
        x = self.lot = dict(t=t, due=t + RULE.hold * 60, later=later, watch=watch, part={},
                            buy={"sol": {"SOL": [self.now["SOL"]]}}
                            | {way: {c: [px] for c, (_, px) in coins.items()} for way, coins in picks.items()})
        for way, coins in x["buy"].items():
            x["part"][way] = 0.0 if watch else self.cash[way] / len(coins) / 2       # dollars per coin and half
            self.cash[way] -= x["part"][way] * len(coins)
        log.info("crash%s: %s", " (only to watch)" if watch else "",
                 ", ".join(f"{c} {f:+.1%}" for c, (_, _, f) in falls.items()))
        fell = "\n".join(f"• {c} {f:+.1%} in {w // 60} hour{'s' if w > 60 else ''}, now {usd(self.now[c])}"
                         for c, (_, w, f) in falls.items())
        what = ("Bitcoin, ETH and SOL are crashing together" + (f" (since {late:.0f} minutes, I was off)" if late >= 2
                                                                else "") + f":\n{fell}\n\n")
        if watch:
            return (f"👀 <b>Crash in a falling market: only watch</b>\n{what}Bitcoin is {-above:.0%} below its average "
                    f"price of the last 200 days. {WATCH}")
        ways = [f"1️⃣ <b>SOL</b>: the simplest, and the best tested. 👉 {swap_link(USDC, SOL_MINT)}"]
        if "solana" in picks:
            ways.append("2️⃣ <b>The big Solana coins that fell hardest</b>, a third each:\n"
                        + "\n".join(f"• {c} {f:+.0%} 👉 {swap_link(USDC, SOLANA[c])}"
                                    for c, (f, _) in picks["solana"].items()))
        if "any" in picks:
            ways.append("3️⃣ <b>On an exchange, the coins that fell hardest</b> of the 20 most traded, a third each: "
                        + ", ".join(f"{esc(c)} {f:+.0%}" for c, (f, _) in picks["any"].items())
                        + ". If one isn't there, take the next: "
                        + ", ".join(f"{esc(c)} {f:+.0%}" for c, (f, _) in list(found["any"].items())[RULE.pick:]))
        return (f"💥 <b>CRASH: buy now</b>\n{what}"
                "<b>Buy with dollars you have ready: half now, half at "
                f"{time.strftime('%H:%M', time.localtime(later))}</b> (I'll remind you). After 20 minutes, leave it."
                + (" Choose one way:\n" if len(ways) > 1 else "\n") + "\n".join(ways)
                + f"\n\n<b>Sell all of it on {clock(x['due'])}</b> (4 hours). I'll tell you.\n"
                "It often falls further first, sometimes by a lot. Stop-losses made it worse.\n\n"
                "Tests in rising markets like now, after costs:\n"
                + "\n".join(f"{WAYS[way][0]} {TESTED[way]}" for way in x["buy"]) + "\nPractice first.")

    @staticmethod
    def links(way: str, coins, sell: bool = False) -> str:
        """The swaps of a way that needs only a Solana wallet."""
        mints = {"sol": {"SOL": SOL_MINT}, "solana": SOLANA}.get(way, {})
        return "".join(f"\n👉 {c}: {swap_link(mints[c], USDC) if sell else swap_link(USDC, mints[c])}"
                       for c in coins if c in mints)

    def second(self, now: float) -> str:
        """10 minutes later: buy the second half of the same coins."""
        x = self.lot
        px = self.price_at({c for coins in x["buy"].values() for c in coins}, x["later"], now)
        lines = []
        for way, coins in x["buy"].items():
            for c, prices in coins.items():
                prices.append(px.get(c, prices[0]))
            self.cash[way] -= x["part"][way] * len(coins)
            lines.append(f"{WAYS[way][0]} " + ", ".join(f"{esc(c)} {pct(b[1] / b[0] - 1)}" for c, b in coins.items())
                         + self.links(way, coins))
        late, x["later"] = now - x["later"] >= 300, None
        if x["watch"] or now >= x["due"]:
            return ""
        title = ("It was time to buy the second half, but I was off. If you don't have it yet, leave it" if late else
                 "Now buy the second half")
        return (f"⏰ <b>{title}</b>\nThe same coins, with the change since the first half:\n" + "\n".join(lines)
                + f"\n\nSell all of it on {clock(x['due'])}. I'll tell you.")

    def missed(self, t: float) -> str:
        self.past.append(dict(t=t, missed=True))
        return (f"⚪ You missed a crash call on {clock(t)}, while I was off: Bitcoin, ETH and SOL crashed together. "
                f"It's too late to follow, the bounce starts within minutes.")

    def sell(self, now: float) -> str:
        """4 hours are over: sell everything, and write how it went."""
        x = self.lot
        px = self.price_at({c for coins in x["buy"].values() for c in coins}, x["due"], now)
        lines, result = [], {}
        for way, coins in x["buy"].items():
            one = {c: self.gain(way, b, px.get(c, b[-1])) for c, b in coins.items()}
            self.cash[way] += sum(x["part"][way] * len(coins[c]) * g for c, g in one.items())
            result[way] = sum(one.values()) / len(one) - 1
            how = (", ".join(f"{esc(c)} {pct(g - 1)}" for c, g in one.items()) if way != "sol" else
                   f"SOL, bought at {' and '.join(map(usd, coins['SOL']))}, now {usd(px.get('SOL', coins['SOL'][-1]))}")
            lines.append(f"{WAYS[way][0]} {how}: <b>{pct(result[way])}</b>"
                         + ("" if x["watch"] else self.links(way, coins, True)))
        self.lot = None
        self.past.append(dict(t=x["t"], watch=x["watch"], result=result))
        text = "\n".join(lines) + "\nAll after costs.\n\n"
        if x["watch"]:
            return f"👀 <b>4 hours after the crash of {clock(x['t'])}</b> (only to watch)\n{text}{self.results(True)}"
        title = ("4 hours are over: sell all of it" if now - x["due"] < 900 else
                 f"It was time to sell on {clock(x['due'])}")
        return f"{'✅' if result['sol'] > 0 else '❌'} <b>{title}</b>\n{text}{self.accounts({})}"

    def results(self, watch: bool = False) -> str:
        """How the finished calls went, one line for each way."""
        out = []
        for way, (sign, name) in WAYS.items():
            r = [x["result"][way] for x in self.past if not x.get("missed") and x["watch"] == watch
                 and way in x["result"]]
            if r:
                out.append(f"{sign} {name}: {sum(q > 0 for q in r)} of {len(r)} won, {pct(sum(r) / len(r))} on "
                           "average")
        title = "Watched only, in falling markets:" if watch else "Finished calls:"
        return "\n".join([title] + out) if out else ""

    def accounts(self, px: dict) -> str:
        out = [f"Practice accounts, each started with ${self.usd0:,.0f}:"]
        for way, (sign, name) in WAYS.items():
            v = self.worth(way, px)
            out.append(f"{sign} {name}: ${v:,.2f} ({pct(v / self.usd0 - 1)})")
        return "\n".join(out + [x for x in (self.results(), self.results(True)) if x])

    def status(self) -> str:
        head = f"<b>💥 Crash calls</b> {'▶️ on' if self.on else '⏸ off'}\n"
        with self.lock:
            if not self.on or self.problem or not self.minute:
                lines = [head + ("Start with /crash on." if not self.on else f"No fresh prices ({self.problem}). It "
                                 "keeps trying." if self.problem else "Loading prices.")]
            else:
                mean, falls = self.score(self.minute)
                hour = {c: math.exp(self.close[c][self.minute] - self.close[c][self.minute - 60]) - 1 for c in falls}
                above = self.market((self.minute + 1) * 60)
                w, k = RULE.falls[0]
                need = {c: math.exp(-k * self.usual(c, self.minute // 60)) - 1 for c in falls}
                lines = [head + f"Crash meter: <b>{max(0.0, mean):.0%}</b>, a call comes at 100%.\nLast hour: "
                         + ", ".join(f"{c} {x:+.1%}" for c, x in hour.items()) + "\nNeeded: a fall like "
                         + ", ".join(f"{c} {x:.0%}" for c, x in need.items()) + " within one hour, or a bit more "
                         "within 2 to 4 hours.\n" + (
                             "🌤 The market is rising, so a crash would be a call to buy." if above >= 0 else
                             f"🌧 The market is falling (Bitcoin {-above:.0%} below its 200-day average): a crash now "
                             "would be only to watch, because in such markets they made about nothing.")]
            px = {}
            if x := self.lot:
                try:
                    px = {c: p for c, (p, _) in self.api.prices(tries=1).items()}
                except ConnectionError:
                    pass                                 # shown with the prices of the purchase
                lines.append(f"\n{'👀 Watched crash' if x['watch'] else '💥 Open call'} of {clock(x['t'])}, now: "
                             + ", ".join(f"{WAYS[way][0]} " + pct(sum(self.gain(way, b, px.get(c, b[-1]))
                                                                      for c, b in coins.items()) / len(coins) - 1)
                                         for way, coins in x["buy"].items()) + "."
                             + ("" if x["watch"] else " The second half is still to buy." if x["later"] else "")
                             + ("" if x["watch"] else f" Sell on {clock(x['due'])}."))
            lines.append("\n" + self.accounts(px))
            lines += [f"• {clock(x['t'])}: " + ("missed, the bot was off" if x.get("missed") else
                                               ", ".join(f"{WAYS[way][0]} {pct(r)}" for way, r in x["result"].items())
                                               + (" (only watched)" if x["watch"] else ""))
                      for x in self.past[-5:]]
        return "\n".join(lines) + "\n\n" + ABOUT


ABOUT = ("<b>How it works</b>: once a minute I look at Bitcoin, ETH and SOL. When all three crash together within 1 to "
         "4 hours, in a rising market, I call to buy SOL or the coins that fell hardest, and 4 hours later to sell. In "
         "tests that happened about 5 times a year. Have dollars (USDC) ready: the bounce starts within minutes.\n"
         "Test results: README, \"Crash calls\". Stop: /crash off, start again: /crash reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    calls, stop = CrashCalls(send=lambda text: print("\n" + plain(text) + "\n", flush=True)), threading.Event()
    log.info("crash calls (alerts and practice money only). Ctrl+C to stop.")
    try:
        calls.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
