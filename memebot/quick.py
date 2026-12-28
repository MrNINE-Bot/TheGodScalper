"""Quick crashes: when one big coin crashes within an hour, buy it at once and sell it 90 minutes later. Alerts and
practice money only: no keys, no orders, nothing is ever bought or sold for real.

When a price falls that fast, many traders are forced to sell at any price, and part of the fall comes back within
the next hour or two (README, "Quick crashes"). Once a minute, on KuCoin's free public prices, for each coin alone:

1. How far is the price below its highest price of the last 60 minutes, measured in the usual hourly move of that
   coin in the last 30 days? 10 usual moves or more = a quick crash. It must also be 3 usual moves below the
   middle price of that hour, so that one wrong price before a normal one is no crash.
2. Bitcoin must be falling with it: 3 of its own usual moves or more below its high of that hour. And the coin must
   not have fallen 4 times as far as the other coins. One that crashes alone often has a reason (a hack, a big owner
   who sells everything) and may never come back: one lost 71% within an hour in June 2022, another 60% in November.
3. Buy, and buy more if the price is 14 and then 18 usual moves below that high within the next 60 minutes. The bigger
   the fall since that high, the more came back in tests, so the more money: an eighth of it after a fall of less
   than 10%, a quarter up to 15%, half from there on, and at most three quarters in one coin.
4. Sell all of it 90 minutes after the first call, whatever the price is then.
5. In rising and in falling markets. That's the difference to the crash calls (crash.py), which need three coins at
   once and a rising market. If one of those is open when the 90 minutes are over, the coin is sold with it.

The practice account pays real prices: Jupiter's offer for the same swap on Solana at that moment. It buys only if
that is at most 1% above the exchange price of the call, and waits 10 minutes for it.

Runs inside the dip caller (/quick), or by itself:  python -m memebot.quick
"""
from __future__ import annotations

import logging
import math
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

from .crash import LOOK_BACK, USDC, Caller
from .gooddip import JUPITER, SOL_MINT, KuCoin, clock, usd
from .telegram import plain, swap_link
from .trend import pct

log = logging.getLogger("quick")

STATE_FILE = "quick_calls.json"
# Big coins with a cheap swap on Solana (0.01% to 0.1% there and back for $1,000 in December 2026), their address
# there and its decimals. Left out on purpose after the tests: Solana's memecoins (their crashes didn't come back
# in falling markets) and Bitcoin (only +1% on average)
COINS = {
    "SOL": (SOL_MINT, 9),
    "ETH": ("7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs", 8),
    "DOGE": ("DoGEV7LASBkQbibMc5k5vKnTZoMg423GpJ5QtJEGfm7R", 8),
    "ZEC": ("A7bdiYdS5GjqGFtxf17ppRHtDKPkkRqbKtR27dxvQXaS", 8),
    "NEAR": ("3ZLekZYq2qkZiSpnSvabjit34tUkjSwD1JFuW9as9wBG", 9),
    "SUI": ("suifhC9gU1VbJAPYPTBkHJyyyStKGLLYPVDTmPoqbvA", 8),
    "PEPE": ("PEPEqnuuCDbBC89p1u9vpnP1KQ2oj1xTcQBsjt9X55m", 4),
    "HYPE": ("98sMhvDwXj1RQi5c5Mndm3vPe9cBqPrbLaufMXFNMh5g", 9),
}


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24, the sizes and `alone` on 2026-12-28. Only calls after that day count as proof."""
    steps: tuple = (10.0, 14.0, 18.0)   # usual hourly moves below the high: buy at each of them
    back: int = 60                  # minutes in which that high was
    middle: float = 3.0             # so many usual moves below the middle price of that hour, too
    bitcoin: float = 3.0            # so many of its own usual moves Bitcoin must be below its high of that hour
    alone: float = 4.0              # hands off a coin that fell so many times as far (in %) as the middle one
    usual: int = 720                # hours for the usual hourly move
    hold: int = 90                  # minutes from the first call to the sale
    more: int = 60                  # minutes from the first call in which it buys more
    parts: int = 8                  # the money is spent in eighths:
    sizes: tuple = ((0.15, 4), (0.10, 2), (0.0, 1))     # so many for one purchase after a fall of at least so much,
    most: int = 6                   # and at most so many for one coin
    market: int = 200               # days: a rising market is Bitcoin above its average price of that time
    above: float = 0.01             # buy only up to this much above the price of the call
    wait: int = 10                  # minutes to wait for such a price
    cost: float = 0.001             # per swap, used when Jupiter doesn't answer
    too_late: int = 5               # minutes after which a missed call isn't worth following


RULE = Rule()


def size(fall: float) -> int:
    """Eighths of the money for one purchase after such a fall (0.1 is 10%)."""
    return next(n for least, n in RULE.sizes if fall >= least)


class Swaps:
    """Jupiter's offers for a swap on Solana: the real price at this moment. It only asks, it never swaps."""
    URLS = tuple(host + "/swap/v1/quote" for host in JUPITER)

    def __init__(self, session=None, gap: float = 1.1):
        self.s, self.gap, self.last = session or requests.Session(), gap, 0.0

    def offer(self, give: str, get: str, amount: float, tries: int = 2) -> int | None:
        """So much of `get` for this amount of `give`, both in the smallest unit of the coin. None: no answer."""
        for k in range(tries):
            time.sleep(max(0.0, self.last + self.gap - time.time()))         # about 1 question a second is free
            self.last = time.time()
            try:
                r = self.s.get(self.URLS[k % len(self.URLS)], timeout=10,
                               params=dict(inputMint=give, outputMint=get, amount=int(amount), slippageBps=50))
                if r.status_code == 200 and (got := int(r.json()["outAmount"])) > 0:
                    return got
            except (requests.RequestException, ValueError, KeyError, TypeError) as e:
                log.debug("Jupiter: %s", type(e).__name__)
        return None


class QuickCrashes(Caller):
    """Looks at each coin once a minute, sends the calls, and follows them with practice money."""
    NAME, KEEP = "quick", ("on", "minute", "last", "usd0", "cash", "lots", "past")

    def __init__(self, send=print, path: str | None = STATE_FILE, api: KuCoin | None = None,
                 swaps: Swaps | None = None, crash=None):
        self.swaps, self.crash = swaps or Swaps(), crash     # crash: the crash calls running next to this one
        self.checked = 0                                 # the last minute that was looked at
        super().__init__(send, path, api, RULE, (*COINS, "BTC"), RULE.back)

    def new_account(self, usd_: float):
        self.on = True
        self.minute: dict = {}                           # {coin: the last minute looked at}
        self.last: dict = {}                             # {coin: time of its last crash}
        self.usd0 = self.cash = usd_
        self.lots: dict = {}                             # {coin: its open call}
        self.past: list = []                             # finished calls, and the ones missed

    def read(self, x: dict):
        self.on, self.minute, self.last, self.usd0, self.cash, self.lots, self.past = (
            bool(x["on"]), {c: int(m) for c, m in x["minute"].items()}, {c: float(t) for c, t in x["last"].items()},
            float(x["usd0"]), float(x["cash"]), {c: dict(lot) for c, lot in x["lots"].items() if c in COINS},
            list(x["past"]))

    # ---------- looking at the market ----------
    def fetch(self, now: float) -> list:
        """The coins with fresh prices. One that KuCoin doesn't answer for is looked at again a minute later."""
        def one(c: str) -> str:
            try:
                self.load(c, now)
                return ""
            except ConnectionError as e:
                return str(e)
        with ThreadPoolExecutor(5) as pool:
            trouble = dict(zip(self.coins, pool.map(one, self.coins)))
        fresh = [c for c in COINS if not trouble[c]]
        if not fresh or trouble["BTC"]:                  # without Bitcoin's prices there is nothing to decide
            raise ConnectionError(next(filter(None, trouble.values())))
        return fresh

    def depth(self, c: str, m: int) -> tuple | None:
        """(usual moves below the highest price of the hour before, that price, the usual move, minutes since that
        price, usual moves below the middle price of that hour) at the end of this minute. Prices are logs."""
        p = self.close[c]
        hour = [p.get(k) for k in range(m - RULE.back, m)]
        if m not in p or None in hour or not self.opens[c]:
            return None
        high, usual = max(hour), self.usual(c, m // 60)
        since = hour[::-1].index(high) + 1
        return (high - p[m]) / usual, high, usual, since, (statistics.median(hour) - p[m]) / usual

    def alone(self, c: str, m: int, high: float) -> bool:
        """Did this coin fall 4 times as far below its high as the others? Then it may have a reason of its own."""
        others = [1 - math.exp(self.close[o][m] - q[1]) for o in self.coins if o != c and (q := self.depth(o, m))]
        return (len(others) > 1 and
                1 - math.exp(self.close[c][m] - high) >= RULE.alone * max(0.01, statistics.median(others)))

    def used(self, only: str = "") -> int:
        """Eighths of the money in the open calls, or in that of one coin."""
        return sum(len(x["px"]) for c, x in self.lots.items() if only in ("", c))

    def check(self, now: float | None = None) -> bool:
        """The check of the last full minute, and of the ones before if the bot was off. False: already done."""
        now = now or time.time()
        minute = int(now // 60) - 1
        if minute <= self.checked:
            return False
        fresh, new, more = self.fetch(now), {}, {}
        with self.lock:
            sold = self.sell(now)
            for m in range(min(self.first(c, minute) for c in fresh), minute + 1):
                t, seen = (m + 1) * 60.0, []             # the moment this minute was over
                market = self.depth("BTC", m)
                for c in fresh:
                    if m < self.first(c, minute) or not market or market[0] < RULE.bitcoin:
                        continue
                    if x := self.lots.get(c):
                        deep = (x["high"] - self.close[c][m]) / x["usual"]
                        if ((n := sum(deep >= s for s in RULE.steps)) > x["steps"] and t <= x["t"] + RULE.more * 60
                                and not self.alone(c, m, x["high"])):
                            seen.append((c, n - x["steps"], deep, x["high"], x["usual"], 0))
                            x["steps"] = n
                    elif t >= self.last.get(c, 0) + (RULE.hold + 1) * 60 and (q := self.depth(c, m)):
                        deep, high, usual, since, middle = q
                        if deep >= RULE.steps[0] and middle >= RULE.middle and not self.alone(c, m, high):
                            seen.append((c, sum(deep >= s for s in RULE.steps), deep, high, usual, since))
                            self.last[c] = t
                # the biggest falls first, in case the money isn't enough for all of them
                for c, n, deep, high, usual, since in sorted(seen, key=lambda q: self.close[q[0]][m] - q[3]):
                    x, price = self.lots.get(c), math.exp(self.close[c][minute])
                    each = size(1 - math.exp(self.close[c][m] - high))
                    n = min(n * each, RULE.most - self.used(c), RULE.parts - self.used())
                    if now - t > RULE.too_late * 60 or n < 1:
                        if not x:
                            why = "off" if now - t > RULE.too_late * 60 else "money"
                            self.past.append(dict(t=t, coin=c, missed=why))
                        continue
                    if not x:
                        x = self.lots[c] = dict(t=t, due=t + RULE.hold * 60, high=high, usual=usual, since=since,
                                                steps=sum(deep >= s for s in RULE.steps), px=[], parts=0, usd=0.0,
                                                tokens=0)
                    x["px"] += [price] * n
                    x |= dict(todo=x.get("todo", 0) + n, limit=math.exp(self.close[c][m]) * (1 + RULE.above),
                              until=now + RULE.wait * 60, deep=deep, each=each)
                    if c in new or len(x["px"]) == n:
                        new[c] = len(x["px"])
                    else:
                        more[c] = n
            self.minute |= {c: minute for c in fresh}
            self.checked = minute
            self.save()
        self.problem = ""
        for text in filter(None, (sold, self.call(new), self.deeper(more))):
            self.send(text)
        if any(x.get("todo") for x in self.lots.values()):
            with self.lock:
                self.buy(now)
                self.save()
        return True

    def first(self, c: str, minute: int) -> int:
        """The first minute of a coin that wasn't looked at yet. A new bot looks back a few minutes only."""
        return max(self.minute.get(c, minute - RULE.too_late), minute - LOOK_BACK) + 1

    # ---------- calls ----------
    @staticmethod
    def fell(x: dict) -> str:
        return f"{x['px'][-1] / math.exp(x['high']) - 1:+.1%}"

    @staticmethod
    def paid(x: dict) -> str:
        """The prices of a call's purchases: $100.00, $95.00 and $92.00"""
        return names(dict.fromkeys(map(usd, x["px"])))

    def call(self, new: dict) -> str:
        """The message for coins that crashed just now: {coin: eighths of the money to buy with}."""
        if not new:
            return ""
        lots = {c: self.lots[c] for c in new}
        lines = [f"• <b>{c}</b> {self.fell(x)} in {x['since']} minutes, now {usd(x['px'][-1])}: "
                 f"<b>{EIGHTHS[new[c]]}</b> of your money, below <b>{usd(x['limit'])}</b>\n👉 {buy_link(c)}"
                 for c, x in lots.items()]
        due = max(x["due"] for x in lots.values())
        again = any(x["steps"] < len(RULE.steps) and self.used(c) < RULE.most for c, x in lots.items())
        small = all(x["each"] == 1 for x in lots.values())
        return (f"⚡ <b>QUICK CRASH: buy {names(new)} now</b>\n" + "\n".join(lines)
                + "\n\nYour money is all you set aside for quick crashes, in dollars (USDC). If the price is higher, "
                f"wait up to {RULE.wait} minutes for it, then leave it.\n"
                f"<b>Sell all of it on {clock(due)}</b> ({RULE.hold} minutes). I'll tell you.\n"
                "It may fall further first. " + "If it gets much deeper, I call again to buy more. " * again
                + "No stop-loss.\n\n" + tested(lots.values())
                + " That's little, so you can also leave this one out." * small + " Practice first.")

    def deeper(self, more: dict) -> str:
        """The message for coins that fell further since their call."""
        if not more:
            return ""
        lots = {c: self.lots[c] for c in more}
        return (f"⚡⚡ <b>{names(more)} fell further: buy more</b>\n"
                + "\n".join(f"• <b>{c}</b> {self.fell(x)}, now {usd(x['px'][-1])}: <b>{EIGHTHS[more[c]]}</b> of your "
                            f"money, below <b>{usd(x['limit'])}</b>. Sell it with the first purchase, on "
                            f"{clock(x['due'])}\n👉 {buy_link(c)}" for c, x in lots.items())
                + f"\n\n{tested(lots.values())}")

    # ---------- practice money ----------
    def worth(self) -> float:
        """The practice account, its coins at the newest exchange prices."""
        return self.cash + sum(x["tokens"] / 10 ** COINS[c][1] * self.now.get(c, x["px"][-1])
                               for c, x in self.lots.items())

    def buy(self, now: float):
        """Buy what was called, at Jupiter's offer, as soon as it isn't more than 1% above the price of the call."""
        for c, x in sorted(self.lots.items(), key=lambda q: q[1]["px"][-1] / math.exp(q[1]["high"])):
            n, (mint, digits) = x["todo"], COINS[c]
            if not n:
                continue
            dollars = self.cash * n / max(n, RULE.parts - sum(q["parts"] for q in self.lots.values()))
            if now > x["until"] or dollars < 1:
                x["todo"] = 0
                continue
            got = self.swaps.offer(USDC, mint, dollars * 1e6)
            if got is None:
                got = dollars * (1 - RULE.cost) / self.now[c] * 10 ** digits
            if dollars / (got / 10 ** digits) <= x["limit"]:
                self.cash -= dollars
                x |= dict(usd=x["usd"] + dollars, tokens=x["tokens"] + got, parts=x["parts"] + n, todo=0)

    def sell(self, now: float) -> str:
        """The 90 minutes are over: sell, and write how it went. With a crash call still open: keep it until its end."""
        due, big = {c: x for c, x in self.lots.items() if now >= x["due"]}, self.crash and self.crash.lot
        keep = bool(due and big and not big["watch"] and big["due"] > now)
        if not due:
            return ""
        px = {c: q[c] for c, x in due.items() if c in (q := self.price_at({c}, x["due"], now))}
        lines, results = [], []
        for c, x in due.items():
            end = px.get(c, x["px"][-1])
            result = sum(end * (1 - RULE.cost) / (p * (1 + RULE.cost)) for p in x["px"]) / len(x["px"]) - 1
            lines.append(f"• {c} bought at {self.paid(x)}, now {usd(end)}: <b>{pct(result)}</b>")
            if keep:
                x["due"] = big["due"]
                continue
            real = None
            if x["usd"]:
                mint, digits = COINS[c]
                got = self.swaps.offer(mint, USDC, x["tokens"]) if now - x["due"] < 120 else None
                back = got / 1e6 if got else x["tokens"] / 10 ** digits * end * (1 - RULE.cost)
                self.cash, real = self.cash + back, back / x["usd"] - 1
                lines[-1] += f" (practice account, on Solana: {pct(real)})"
            else:
                lines[-1] += " (practice account: not bought, on Solana it stayed too expensive)"
            lines[-1] += f"\n👉 {swap_link(COINS[c][0], USDC)}"
            results.append(result)
            self.past.append(dict(t=x["t"], coin=c, parts=len(x["px"]), result=result, real=real))
            del self.lots[c]
        text = "\n".join(lines) + "\nAfter costs.\n\n"
        if keep:
            return (f"⏳ <b>90 minutes are over, but keep {names(due)}</b>\n{text}A crash call is open: sell it "
                    f"together with that one, on {clock(big['due'])}. In tests that made about 1% more.")
        late = max(now - x["due"] for x in due.values()) >= 900
        title = f"It was time to sell {names(due)}" if late else f"90 minutes are over: sell {names(due)} now"
        return f"{'✅' if sum(results) > 0 else '❌'} <b>{title}</b>\n{text}{self.account()}"

    def account(self) -> str:
        r = [x["result"] for x in self.past if not x.get("missed")]
        q = [x["real"] for x in self.past if x.get("real") is not None]
        v = self.worth()
        return (f"Practice account: ${v:,.2f} ({pct(v / self.usd0 - 1)}), started with ${self.usd0:,.0f}."
                + (f"\nFinished calls: {sum(x > 0 for x in r)} of {len(r)} won, {pct(sum(r) / len(r))} on average"
                   + (f"; at the real prices on Solana {pct(sum(q) / len(q))} ({len(q)} bought)" if q else "") + "."
                   if r else ""))

    # ---------- Telegram ----------
    def near(self) -> list:
        """How close the coins are to a call."""
        deep = {c: q for c in COINS if (q := self.depth(c, self.checked))} if self.checked else {}
        if self.problem or not deep:
            return [f"No fresh prices ({self.problem}). It keeps trying." if self.problem else "Loading prices."]
        btc = self.depth("BTC", self.checked)
        return ["How far below its high of the last hour each coin is. 10 = a call, but only with Bitcoin at "
                f"{RULE.bitcoin:.0f} or more:\n"
                + ", ".join(f"{c} {max(0.0, q[0]):.1f}" for c, q in sorted(deep.items(), key=lambda q: -q[1][0]))
                + (f". Bitcoin {max(0.0, btc[0]):.1f}." if btc else "."),
                "10 means a fall like " + ", ".join(f"{c} {math.exp(-RULE.steps[0] * q[2]) - 1:.0%}"
                                                    for c, q in deep.items()) + " within an hour."]

    def status(self) -> str:
        out = [f"<b>⚡ Quick crashes</b> {'▶️ on' if self.on else '⏸ off'}"]
        with self.lock:
            out += self.near() if self.on else ["Start with /quick on."]
            for c, x in self.lots.items():
                now = self.now.get(c, x["px"][-1])
                out.append(f"⚡ {c}, called {clock(x['t'])} at {self.paid(x)}, now {usd(now)} "
                           f"({pct(sum(now / p for p in x['px']) / len(x['px']) - 1)}). Sell on {clock(x['due'])}.")
            out.append("\n" + self.account())
            why = {"off": "missed, the bot was off", "money": "not called, all the money was in use"}
            out += [f"• {clock(x['t'])} {x['coin']}: " + (why[x["missed"]] if x.get("missed") else pct(x["result"]))
                    for x in self.past[-6:]]
        return "\n".join(out) + "\n\n" + ABOUT


def buy_link(c: str) -> str:
    return swap_link(USDC, COINS[c][0])


def names(coins) -> str:
    """SOL, ETH and BTC"""
    x = list(coins)
    return x[0] if len(x) == 1 else ", ".join(x[:-1]) + " and " + x[-1]


EIGHTHS = {1: "an eighth", 2: "a quarter", 3: "three eighths", 4: "half", 5: "five eighths", 6: "three quarters"}
# By eighths of the money. Bought 1 to 10 minutes after the call, never above the limit, 0.2% cost, August 2019 to
# December 2026, 225 purchases
TESTED = {1: "less than 10%: +0.6% on average, 65 of 100 won", 2: "10% to 15%: +2.8% on average, 74 of 100 won",
          4: "15% or more: +10.9% on average, 89 of 100 won"}


def tested(lots) -> str:
    """What such purchases made in tests, by the size of the fall."""
    return ("In tests since 2019, purchases after a fall of " + "; ".join(
        TESTED[n] for n in sorted({x["each"] for x in lots})) + " (after costs, the worst lost 15%).")


ABOUT = ("<b>How it works</b>: once a minute I look at " + names(COINS) + ". When one of them crashes within an hour "
         "while Bitcoin falls, too, I call to buy it, and 90 minutes later to sell it. That also worked in falling "
         "markets. If it falls 4 times as far as the other coins, I leave it alone: then it often has a reason of its "
         "own and doesn't come back.\n"
         "The bigger the fall, the more came back. So the call says how much of your money to use: an eighth after a "
         "fall of less than 10%, a quarter up to 15%, half after a bigger one.\n"
         "Swap on jup.ag in Manual mode (no fee). The swap button inside the Phantom app takes 0.85% each time. "
         "Use the links in the calls: by name, you may get a fake coin.\n"
         "Test results: README, \"Quick crashes\". Stop: /quick off, start again: /quick reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    calls = QuickCrashes(send=lambda text: print("\n" + plain(text) + "\n", flush=True))
    stop = threading.Event()
    log.info("quick crashes (alerts and practice money only). Ctrl+C to stop.")
    try:
        calls.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
