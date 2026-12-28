"""The plan of the crash trader (trader.py): its four parts, what each of them buys and sells, when, and how they share
the money. The rules are those of the dip caller, unchanged:

  Quick crashes (quick.py), at all times. Each purchase takes an eighth, a quarter or half of the money that no other
  part holds: the bigger the fall, the more.
  Crash calls (crash.py): SOL, half at the call and half 10 minutes later, sold 4 hours after the call. Quick crashes
  whose 90 minutes are over while such a call is open are kept until it ends.
  Good dips (gooddip.py): SOL, and only if SOL itself is one of the strongly rising coins. Sold 3 days later.
  Trend (trend.py, the simple version): BTC, ETH and SOL while they rise. Looked at once a day, after 00:00 UTC.

The last three buy only while Bitcoin is above its average price of the last 200 days. Half of the money is for the
trend, the other half for crash calls and good dips. A quick crash may borrow what the trend doesn't need at that
moment, so dips and trend wait with their purchases until it is sold. No dollar is used twice.
"""
from __future__ import annotations

import logging
import math
import threading
import time

from .crash import LOOK_BACK, SOL_MINT
from .crash import RULE as BIG
from .gooddip import DAY, HOUR, GoodDips, KuCoin, clock
from .gooddip import RULE as DIP
from .jupiter import SwapError
from .quick import COINS, RULE, QuickCrashes, names
from .trend import SIMPLE, WINDOW, Series, targets

log = logging.getLogger("trader")

PARTS = {"quick": ("⚡", "Quick crashes"), "crash": ("💥", "Crash calls"), "dip": ("🟢", "Good dips"),
         "trend": ("📈", "Trend")}
# What the trader can swap: the coins of the quick crashes, and Bitcoin for the trend (cbBTC, Coinbase's token of it)
WALLET = COINS | {"BTC": ("cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij", 8)}
SHARE = 0.5                     # of the money for the trend part, the rest is for crash calls and good dips
LEAST = 5.0                     # dollars: smaller changes of the trend part aren't worth the network fee
NEVER = 4e9                     # a time that doesn't come: the trend part has no fixed day for its sales
assert WALLET["SOL"][0] == SOL_MINT


def part(x: dict) -> str:
    """Which part of the plan a lot or a finished trade belongs to."""
    return x.get("part", "quick")


def coin(key: str, x: dict) -> str:
    return x.get("coin", key)


def shares(api, now: float) -> tuple[dict, float]:
    """(how much of the trend part's money BTC, ETH and SOL should get today, how far Bitcoin opened above its average
    price of the last 200 days). The simple version of trend.py, on KuCoin's prices."""
    today = int(now // DAY)

    def days(c: str, n: int) -> list:
        q = api.candles(c, "1day", (today - n + 1) * DAY, now + 60)
        if len(q) < 0.9 * n or q[-1][0] // DAY != today:
            raise ConnectionError(f"KuCoin: daily prices of {c} are missing")
        return q

    coins = {c: Series(days(c, WINDOW), today - WINDOW + 1, today) for c in SIMPLE.only}
    opens = [math.log(x[1]) for x in days("BTC", SIMPLE.market)]
    above = math.exp(opens[-1] - sum(opens) / len(opens)) - 1
    return targets(coins, WINDOW - 1, SIMPLE, above)[0], above


class Dips(GoodDips):
    """The good dips, only to hear when one comes. The trader keeps the money and the messages."""

    def __init__(self, api, found):
        super().__init__(lambda text: None, None, api, lambda prices: {})
        self.found, self.seen = found, None              # seen: (strongly rising coins, those that dipped), newest

    def look(self, now: float, px: dict) -> tuple[dict, list]:
        up, dipped = super().look(now, px)
        self.seen = len(up), len(dipped)
        return up, dipped

    def call(self, steps: list, t: float, up: dict, dipped: list, now: float, px: dict, mints: dict) -> str:
        self.found(len(steps), t, now, len(up), len(dipped), "SOL" in up)
        return ""

    def too_late(self, steps: list, t: float, up: dict, dipped: list) -> str:
        return ""


class Plan(QuickCrashes):
    """What the trader buys and sells, when, and with how much of the money. How it swaps is in trader.py.

    self.lots: what it holds or is about to buy. The key of a quick crash is its coin; a lot of another part says in
    "part" and "coin" what it is, because several parts can hold the same coin."""

    def __init__(self, send, path, api, swaps):
        super().__init__(send, path, api, swaps)
        self.pause: dict = {}                            # {part: when to try again}
        self.moves: list = []                            # [when, real money, what the trend part did], for one message
        # its own, slower questions: 450 coins must not hold up the quick crashes
        self.dips = Dips(api or KuCoin(gap=0.25), self.dip_call)
        self.dips.hour, self.dips.last = self.heard["hour"], list(self.heard["last"])

    def new_account(self, usd_: float):
        super().new_account(usd_)
        self.whole = True                                # all four parts, or only the quick crashes
        self.big = dict(looked=0, t=0.0, due=0.0)        # crash calls: last minute looked at, last call, end of an
                                                         # open one
        self.day, self.above = 0, None                   # trend: the last day done, and where Bitcoin was that day
        self.heard = dict(hour=0, last=[0.0, 0.0])       # dips: last hour looked at, when each step was called last

    def read(self, x: dict):
        super().read(x)
        self.lots = {k: dict(lot) for k, lot in x["lots"].items() if coin(k, lot) in WALLET}
        if "whole" in x:                                 # files from before December 28, 2026 don't have these
            self.whole, self.day, self.above = bool(x["whole"]), int(x["day"]), x["above"]
            self.big, self.heard = dict(x["big"]), dict(x["heard"])

    # ---------- the money ----------
    def used(self, only: str = "") -> int:
        """Eighths of the quick crashes in use. What couldn't be spent in time is free again for the next one."""
        return sum(x["parts"] + x.get("todo", 0) for k, x in self.lots.items()
                   if only in ("", k) and part(x) == "quick" and not x.get("test"))

    def value(self, key: str, x: dict) -> float:
        """What a lot is worth at the newest exchange price."""
        c = coin(key, x)
        return x["tokens"] / 10 ** WALLET[c][1] * self.now.get(c, x["px"][-1])

    def money(self, live: bool) -> tuple[float, float, dict, int]:
        """(all the money, dollars free now, {part: dollars in it}, free eighths of the quick crashes) of the
        practice account or of the real money. The coins of the trend part count with today's price, all others with
        what they cost, because they are sold soon. Real money: neither what the coins cost nor what they are worth may
        be more than the limit."""
        held, flying, eighths, cost = dict.fromkeys(PARTS, 0.0), 0.0, RULE.parts, 0.0
        for k, x in self.lots.items():
            if x.get("live", self.live) != live or x.get("test"):
                continue
            w = x.get("swap") or {}
            way = w["give"] / 1e6 if w.get("side") == "buy" else 0.0         # sent, but not known yet if it's done
            flying += way
            cost += way + x["usd"]
            held[part(x)] += way + (self.value(k, x) if part(x) == "trend" else x["usd"])
            if part(x) == "quick":
                eighths -= x["parts"] + (w["n"] if way else 0)
        cash, coins = (self.usdc if live else self.cash) - flying, sum(held.values())
        total = min(self.limit, cash + coins) if live else cash + coins
        free = min(total - coins, self.limit - cost) if live else cash
        return total, max(0.0, min(cash, free)), held, eighths

    def split(self, buying: list, real: int) -> dict:
        """{key: how many dollars to buy this lot with now}. buying: [(key, lot)], the most urgent first; real: for
        so many purchases with real money the SOL for the network fees is enough."""
        out = {}
        for live in (False, True):
            total, cash, held, eighths = self.money(live)
            # the second half of a crash call isn't free for anything else
            later = sum(x["half"] for x in self.lots.values() if part(x) == "crash" and x["live"] == live
                        and (x["later"] or x["todo"]))
            for k, x in buying:
                if x["live"] != live or x.get("test"):
                    continue
                real -= live
                if live and real < 0:
                    out[k] = 0.0
                    continue
                n, calls = x["todo"], total * (1 - SHARE) - held["quick"] - held["crash"] - held["dip"]
                if part(x) == "quick":
                    d = (cash - later) * n / max(n, eighths)
                    eighths -= n
                elif part(x) == "crash":
                    d = min(cash, n * (x["half"] or min(cash, calls) / 2))
                elif part(x) == "dip":
                    d = min(cash - later, calls, total * (1 - SHARE) * DIP.part * x["steps"])
                else:
                    d = min(cash - later, x["buy"])
                out[k] = d = max(0.0, d)
                held[part(x)], cash = held[part(x)] + d, cash - d
        return out

    def ready(self, x: dict, now: float) -> bool:
        """Is there something to swap for this lot now?"""
        if x.get("later") and now >= x["later"]:
            x |= dict(todo=x["todo"] + 1, later=0)       # the second half of a crash call
        if x.get("swap") or now >= x["due"]:
            return True
        if not x.get("todo"):
            return False
        if part(x) in ("quick", "crash") or now > x["until"]:
            return True
        # Dips and trend wait until the quick crashes are sold, and the trend buys after its own sales
        for y in self.lots.values():
            if y is not x and y["live"] == x["live"] and (
                    part(y) == "quick" and (y["tokens"] or y.get("todo")) and not y.get("test") or
                    part(x) == part(y) == "trend" and (y["due"] <= now or y.get("swap"))):
                x["why"] = "the quick crashes come first" if part(y) == "quick" else "the sales come first"
                return False
        return True

    def lot(self, kind: str, c: str, t: float, **more) -> dict:
        """Something new to buy, for a part that doesn't work with eighths."""
        return dict(part=kind, coin=c, t=t, px=[self.now[c]], usd=0.0, tokens=0, parts=0, todo=1,
                    live=self.live) | more

    # ---------- crash calls: once a minute ----------
    def check(self, now: float | None = None) -> bool:
        now = now or time.time()
        done = super().check(now)
        if done and self.whole:
            above = self.market(now)
            with self.lock:
                if self.crash_calls(now, above):
                    self.save()
        return done

    def crash_calls(self, now: float, above: float) -> bool:
        """Did BTC, ETH and SOL crash together in one of the minutes since the last look? In a falling market that
        only counts for the pause until the next call."""
        b, minute, last = self.big, self.checked, self.big["t"]
        if any(self.minute.get(c) != minute for c in BIG.coins if c in COINS):
            return False                                 # not all prices came: next minute
        for m in range(max(b["looked"], minute - LOOK_BACK if b["looked"] else minute - BIG.too_late) + 1, minute + 1):
            t = (m + 1) * 60.0
            if t - b["t"] < BIG.hold * 60 or (q := self.score(m))[0] < 1:
                continue
            b["t"] = t
            log.info("crash call%s: %s", " in a falling market, not bought" if above < 0 else "",
                     ", ".join(f"{c} {x[2]:+.1%}" for c, x in q[1].items()))
            if above < 0:
                continue
            if now - t > BIG.too_late * 60:
                self.past.append(dict(t=t, part="crash", coin="SOL", missed="off"))
                continue
            b["due"], later = t + BIG.hold * 60, (now // 60 + BIG.wait) * 60.0
            self.lots[f"crash {t:.0f}"] = self.lot("crash", "SOL", t, due=b["due"], later=later, until=later + 300,
                                                   half=0.0, fell=[x[2] for x in q[1].values()])
        b["looked"] = minute
        return b["t"] != last

    def keep(self, now: float) -> str:
        """The 90 minutes of a quick crash are over while a crash call is open: it is sold together with that one."""
        end = self.big["due"]
        kept = {k: x for k, x in self.lots.items() if part(x) == "quick" and x["due"] <= now < end and x["tokens"]
                and x["live"] == self.live and not (x.get("any") or x.get("test") or x.get("swap"))}
        for x in kept.values():
            x["due"] = end
        if not kept:
            return ""
        self.save()
        return (f"⏳ <b>90 minutes are over, but I keep {names(kept)}</b>\nA crash call is open, so I sell "
                f"{'it' if len(kept) == 1 else 'them'} when that ends, on {clock(end)}. In tests that made more.")

    # ---------- good dips and trend: in a thread of their own, they don't hurry ----------
    def slow(self, stop: threading.Event):
        while not stop.wait(15):
            self.look_slowly(time.time())

    def look_slowly(self, now: float):
        for name, look in (("trend", self.daily), ("good dips", self.hourly)):
            try:
                if now >= self.pause.get(name, 0):
                    look(now)
            except (ConnectionError, SwapError) as e:
                log.warning("%s: %s, trying again in 5 minutes", name, e)
                self.pause[name] = now + 300
            except Exception:
                log.exception("%s", name)
                self.pause[name] = now + 900

    def hourly(self, now: float) -> bool:
        """Good dips. Only looked for in a rising market, there are none in a falling one. After a pause the hours in
        between are looked at, too."""
        if not (self.whole and self.on) or self.dips.hour >= now // HOUR or "BTC" not in self.now:
            return False
        if self.market(now) < 0:
            return False
        self.dips.check(now)
        with self.lock:
            self.heard = dict(hour=self.dips.hour, last=list(self.dips.last))
            self.save()
        return True

    def dip_call(self, steps: int, t: float, now: float, rising: int, dipped: int, strong: bool):
        """A good dip. steps: 1, or 2 if both halves are called at once. strong: SOL is one of the rising coins."""
        log.info("good dip: %d of %d strongly rising coins fell, SOL is %s", dipped, rising,
                 "one of the strong ones" if strong else "not strong, so it isn't bought")
        with self.lock:
            if strong and self.whole and self.on:
                self.lots[f"dip {t:.0f}"] = self.lot("dip", "SOL", t, due=now + DIP.hold * HOUR, steps=steps,
                                                     until=t + DIP.too_late * HOUR, fell=[dipped, rising])
                self.save()

    def daily(self, now: float) -> bool:
        """The trend part, once a day (or as soon as the PC is on again): what to buy and to sell for today's shares."""
        mine, today = [x for x in self.lots.values() if part(x) == "trend"], int(now // DAY)
        if self.day == today or now % DAY < 60 or not (self.whole and self.on or mine):
            return False
        if any(x.get("swap") or x.get("last") or x.get("any") for x in mine):
            return False                                 # first finish what is going on
        want, above = shares(self.dips.api, now)
        px = {c: p[0] for c, p in self.api.prices(tries=2).items() if c in self.coins}
        if any(c not in px for c in SIMPLE.only):
            raise ConnectionError("KuCoin: a price is missing")
        if self.live:
            self.look()                                  # in trader.py: what is in the wallet now
        with self.lock:
            if any(x.get("swap") or x.get("last") or x.get("any") for x in mine):
                return False                             # you sent something in the meantime
            self.now |= px
            money = self.money(self.live)[0] * SHARE
            for c in SIMPLE.only:
                k = f"trend {c}" + " real" * self.live
                x, goal = self.lots.get(k), want.get(c, 0.0) * money
                if x:
                    x |= dict(todo=0, buy=0.0, less=0, due=NEVER)            # what is left from yesterday is over
                gap = goal - (self.value(k, x) if x else 0.0)
                if not goal:
                    if x:
                        x["due"] = now
                elif abs(gap) <= SIMPLE.band * goal or abs(gap) < LEAST:
                    continue
                elif gap < 0:
                    x |= dict(due=now, less=int(x["tokens"] * gap / (gap - goal)))
                elif self.whole and self.on:
                    x = self.lots.setdefault(k, self.lot("trend", c, now, due=NEVER, less=0, won=0.0, paid=0.0))
                    x |= dict(todo=1, buy=gap, until=(today + 1) * DAY, why="")
            self.day, self.above = today, above
            self.save()
        return True

    def end_trend(self, live: bool) -> list:
        """Sell everything of the trend part now. Which coins it is about."""
        q = {k: x for k, x in self.lots.items() if part(x) == "trend" and x["live"] == live}
        for k, x in q.items():
            x |= dict(todo=0, buy=0.0, less=0, due=time.time(), last=True)
        self.tidy()
        return [x["coin"] for x in q.values() if x["tokens"]]

    def tidy(self):
        """Forget what was called, but isn't bought any more."""
        self.lots = {k: x for k, x in self.lots.items() if part(x) == "quick" or x["tokens"] or x["todo"]
                     or x.get("later") or x.get("swap")}
