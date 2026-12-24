"""Crash calls: when Bitcoin, ETH and SOL crash together, buy SOL and sell it 4 hours later. Alerts and
practice money only: no keys, no orders, nothing is ever bought or sold for real.

In a sudden crash many traders are forced to sell at any price. Once that is over, prices usually spring
back within hours, as long as the whole market is rising (README, "Crash calls"). Once a minute, on
KuCoin's free public prices:

1. How far did each of the three fall in the last 1, 2 and 4 hours, measured in its usual hourly move of
   the last 30 days? 10 usual moves in 1 hour count as a score of 1, so do 8 x 1.4 in 2 hours and 7 x 2 in
   4 hours; a fall twice as deep counts as 2, and so on. The worst of the three times counts.
2. CRASH = the average score of the three coins reaches 1. Each coin counts with 2 at most, so one coin that
   falls alone, or one wrong price, is never a crash.
3. Buy SOL at once and sell it 4 hours after the call. No new call during these 4 hours.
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
from dataclasses import dataclass
from pathlib import Path

from .gooddip import DAY, HOUR, KuCoin, clock, usd
from .trend import pct

log = logging.getLogger("crash")

LOOK_BACK = 1200                # minutes looked at again after the bot was off
STATE_FILE = "crash_calls.json"
START_USD = 1000.0


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24. Only calls after that day count as proof."""
    coins: tuple = ("BTC", "ETH", "SOL")
    falls: tuple = ((60, 10.0), (120, 8.0), (240, 7.0))     # minutes, usual hourly moves (x root of the hours)
    most: float = 2.0               # a coin's score counts with this at most (this changed none of the past calls)
    usual: int = 720                # hours for the usual hourly move
    hold: int = 240                 # minutes; also the shortest time between two calls
    market: int = 200               # days: money only while Bitcoin is above its average price of that time
    cost: float = 0.0015            # per trade
    too_late: int = 20              # minutes after which a missed call isn't worth following


RULE = Rule()
# What the tests said (1-minute prices, 0.3% cost per call, bought 5 minutes after it): 38 calls since July 2019 on
# KuCoin, and 26 from July 2016 to June 2019 on Coinbase, years the rule had not seen when it was frozen
TESTED = ("Tests: 64 crashes like this since 2016, in rising markets like now. Bought 5 minutes after the call and "
          "sold after 4 hours: +4.3% on average after costs, 70 of 100 won, the worst lost 13%. Practice first.")
WATCH = ("In tests, 28 crashes came while the market was falling like now: about half of them won, and the average "
         "over several coins was about zero. So this is only to watch. I'll tell you in 4 hours how it went.")


def usual_move(opens: list) -> float:
    """Usual hourly move: root mean square of the moves between these hourly opening prices (logs)."""
    q = [(b - a) ** 2 for a, b in zip(opens, opens[1:])]
    return min(0.2, max(0.002, math.sqrt(sum(q) / len(q))))


class CrashCalls:
    """Looks at the three coins once a minute, sends the calls, and follows them with practice money."""

    def __init__(self, send=print, path: str | None = STATE_FILE, api: KuCoin | None = None):
        self.send, self.path, self.api = send, path, api or KuCoin()
        self.lock = threading.RLock()
        self.close: dict = {c: {} for c in RULE.coins}   # log of the closing price of each minute
        self.opens: dict = {c: {} for c in RULE.coins}   # log of the opening price of each hour
        self.now: dict = {}                              # newest prices
        self.days: tuple = (0, [])                       # Bitcoin's daily opening prices (logs), and their day
        self.problem = ""
        self.new_account(START_USD)
        if path and Path(path).exists():
            try:
                x = json.loads(Path(path).read_text(encoding="utf-8"))
                self.on, self.minute, self.last, self.usd0, self.cash, self.lot, self.past = (
                    bool(x["on"]), int(x["minute"]), float(x["last"]), float(x["usd0"]), float(x["cash"]),
                    dict(x["lot"]) if x["lot"] else None, list(x["past"]))
            except (ValueError, KeyError, TypeError, OSError) as e:
                log.error("%s can't be read (%s): starting a new practice account", path, type(e).__name__)
                os.replace(path, path + ".bad")
                self.new_account(START_USD)

    def new_account(self, usd_: float):
        self.on, self.minute, self.last = True, 0, 0.0   # minute: the last one looked at; last: time of the last call
        self.usd0 = self.cash = usd_
        self.lot: dict | None = None                     # the open call
        self.past: list = []                             # finished calls, and the ones missed

    def save(self):
        if self.path:
            x = {k: getattr(self, k) for k in ("on", "minute", "last", "usd0", "cash", "lot", "past")}
            Path(self.path + ".tmp").write_text(json.dumps(x), encoding="utf-8")
            os.replace(self.path + ".tmp", self.path)

    # ---------- looking at the market ----------
    def load(self, now: float):
        """The newest prices: minutes since the last look, hours once an hour."""
        minute, hour = int(now // 60) - 1, int(now // HOUR)
        for c in RULE.coins:
            old = self.close[c]
            first = minute - LOOK_BACK - RULE.falls[-1][0] - 30      # KuCoin sends up to 1,500 minutes at once
            start = max(old) - 2 if old and max(old) > first else first
            q = self.api.candles(c, "1min", start * 60, now + 60, tries=2)
            if not q or q[-1][0] // 60 < minute - 5:
                raise ConnectionError(f"KuCoin: no fresh prices of {c}")
            self.now[c] = q[-1][2]
            old.update({int(t // 60): math.log(close) for t, _, close, _ in q if close > 0})
            for m in range(max(first, min(old)) + 1, minute + 2):
                if m not in old:
                    old[m] = old[m - 1]                  # no trades: the price stays
            self.close[c] = {m: p for m, p in old.items() if m >= first}
            if hour not in self.opens[c]:
                q = self.api.candles(c, "1hour", (hour - RULE.usual - 30) * HOUR, now + 60, tries=2)
                p, close = {}, None
                have = {int(t // HOUR): (o, cl) for t, o, cl, _ in q if o > 0 and cl > 0}
                for h in range(hour - RULE.usual - 30, hour + 1):
                    o, close = have.get(h, (close, close))
                    if o:
                        p[h] = math.log(o)
                if len(p) < RULE.usual:
                    raise ConnectionError(f"KuCoin: prices of {c} are missing")
                self.opens[c] = p

    def usual(self, c: str, hour: int) -> float:
        return usual_move([self.opens[c][h] for h in range(hour - RULE.usual, hour + 1) if h in self.opens[c]])

    def score(self, minute: int) -> tuple[float, dict]:
        """(average score, {coin: (its score, minutes of its worst fall, that fall)}) at the end of this minute."""
        out = {}
        for c in RULE.coins:
            p, usual = self.close[c], self.usual(c, minute // 60)
            out[c] = max(((p[minute - w] - p[minute]) / (usual * math.sqrt(w / 60)) / k, w,
                          math.exp(p[minute] - p[minute - w]) - 1) for w, k in RULE.falls if minute - w in p)
        return sum(min(RULE.most, x[0]) for x in out.values()) / len(out), out

    def market(self, now: float) -> float:
        """How far Bitcoin is above its average price of the last 200 days, below zero = a falling market."""
        day = int(now // DAY)
        if self.days[0] != day:
            q = self.api.candles("BTC", "1day", (day - RULE.market + 1) * DAY, now + 60, tries=2)
            if len(q) < 0.9 * RULE.market:
                raise ConnectionError("KuCoin: Bitcoin's prices are missing")
            self.days = (day, [math.log(x[1]) for x in q])
        return math.exp(math.log(self.now["BTC"]) - sum(self.days[1]) / len(self.days[1])) - 1

    def check(self, now: float | None = None) -> bool:
        """The check of the last full minute, and of the ones before if the bot was off. False: already done."""
        now = now or time.time()
        minute = int(now // 60) - 1
        if minute <= self.minute:
            return False
        self.load(now)
        texts, above = [], self.market(now)
        with self.lock:
            sold = self.sell(now) if self.lot and now >= self.lot["due"] else None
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
        for text in ([sold] if sold else []) + texts:
            self.send(text)
        return True

    # ---------- calls and practice money ----------
    def worth(self) -> float:
        return self.cash + (self.lot["n"] * self.now.get("SOL", self.lot["px"]) if self.lot else 0.0)

    def call(self, t: float, now: float, falls: dict, above: float) -> str:
        """A crash: buy SOL with practice money (rising market) or only watch it, and write the message."""
        px, watch, late = self.now["SOL"], above < 0, (now - t) / 60
        paid = px * (1 + RULE.cost)
        self.lot = dict(t=t, due=t + RULE.hold * 60, px=px, paid=paid, n=0.0 if watch else self.cash / paid,
                        watch=watch)
        self.cash = self.cash if watch else 0.0
        log.info("crash%s: %s, SOL at %s", " (only to watch)" if watch else "",
                 ", ".join(f"{c} {f:+.1%}" for c, (_, _, f) in falls.items()), usd(px))
        fell = "\n".join(f"• {c} {f:+.1%} in {w // 60} hour{'s' if w > 60 else ''}, now {usd(self.now[c])}"
                         for c, (_, w, f) in falls.items())
        what = ("Bitcoin, ETH and SOL are crashing together" + (f" (since {late:.0f} minutes, I was off)" if late >= 2
                                                                else "") + f":\n{fell}\n\n")
        if watch:
            return (f"👀 <b>Crash in a falling market: only watch</b>\n{what}Bitcoin is {-above:.0%} below its average "
                    f"price of the last 200 days. {WATCH}")
        return (f"💥 <b>CRASH: buy SOL now</b>\n{what}"
                "<b>Buy SOL with dollars (USDC) you have ready, best within 5 minutes.</b> After 20, leave it.\n"
                f"<b>Sell all of it on {clock(self.lot['due'])}</b> (4 hours). I'll tell you.\n"
                "It often falls further first: in 1 of 5 crashes by another 8% or more. Stop-losses made it worse.\n\n"
                + TESTED)

    def missed(self, t: float) -> str:
        self.past.append(dict(t=t, missed=True))
        return (f"⚪ You missed a crash call on {clock(t)}, while I was off: Bitcoin, ETH and SOL crashed together. "
                f"It's too late to follow, the bounce starts within minutes.")

    def sell(self, now: float) -> str:
        """4 hours are over: sell the SOL, and write how it went."""
        x, minute = self.lot, int(self.lot["due"] // 60)
        px = self.now["SOL"]
        if now - x["due"] >= 120:                        # the bot was off: the price of that time
            if minute in self.close["SOL"]:
                px = math.exp(self.close["SOL"][minute])
            elif q := self.api.candles("SOL", "1min", x["due"], x["due"] + 3600, tries=2):
                px = q[0][2]
        back = px * (1 - RULE.cost)
        self.cash, self.lot = self.cash + x["n"] * back, None
        r = back / x["paid"] - 1
        self.past.append(dict(t=x["t"], result=r, px=[x["px"], px], watch=x["watch"]))
        on_time = now - x["due"] < 900
        moved = f"SOL went from {usd(x['px'])} to {usd(px)}: <b>{pct(r)}</b> after costs."
        if x["watch"]:
            return (f"👀 <b>4 hours after the crash of {clock(x['t'])}</b> (only to watch)\n{moved}\n{self.results()}")
        title = "4 hours are over: sell the SOL" if on_time else f"It was time to sell the SOL on {clock(x['due'])}"
        return (f"{'✅' if r > 0 else '❌'} <b>{title}</b>\n{moved}\nPractice account: ${self.cash:,.2f}. "
                f"{self.results()}")

    def results(self) -> str:
        out = []
        for watch, name in ((False, "finished call"), (True, "watched only, in falling markets")):
            r = [x["result"] for x in self.past if not x.get("missed") and x["watch"] == watch]
            if r:
                out.append(f"{len(r)} {name}{'s' if len(r) > 1 and not watch else ''}: {sum(x > 0 for x in r)} won, "
                           f"{pct(sum(r) / len(r))} on average.")
        return " ".join(out) or "No finished calls yet."

    # ---------- Telegram ----------
    def run(self, stop: threading.Event):
        while not stop.is_set():
            try:
                if self.on:
                    self.check()
            except Exception as e:
                if not self.problem:
                    log.warning("crash calls: %s: %s, trying again every minute", type(e).__name__, e)
                self.problem = f"{type(e).__name__}: {e}"
            stop.wait(62 - time.time() % 60)             # 2 seconds after the next full minute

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
            if x := self.lot:
                r = self.now.get("SOL", x["px"]) * (1 - RULE.cost) / x["paid"] - 1
                lines.append(f"\n{'👀 Watched crash' if x['watch'] else '💥 Open call'} of {clock(x['t'])}: SOL was "
                             f"{usd(x['px'])}, now {pct(r)}. "
                             + ("" if x["watch"] else f"Sell on {clock(x['due'])}."))
            v = self.worth()
            lines.append(f"\nPractice account: ${v:,.2f} ({pct(v / self.usd0 - 1)}). {self.results()}")
            lines += [f"• {clock(x['t'])}: " + ("missed, the bot was off" if x.get("missed") else
                                               pct(x["result"]) + (" (only watched)" if x["watch"] else ""))
                      for x in self.past[-5:]]
        return "\n".join(lines) + "\n\n" + ABOUT

    def command(self, arg: str) -> str:
        a = arg.strip().lower().split()
        if a and a[0] in ("on", "off"):
            with self.lock:
                if a[0] == "on" and not self.on:
                    self.minute = 0                      # don't look back at the time it was off
                self.on = a[0] == "on"
                self.save()
        elif a and a[0] == "reset":
            try:
                money = float(a[1].replace("$", "").replace(",", "")) if len(a) > 1 else START_USD
            except ValueError:
                money = 0
            if not 50 <= money <= 1e7:
                return "Usage: /crash reset 1000 (a new practice account with 1,000 dollars)"
            with self.lock:
                minute, last = self.minute, self.last
                self.new_account(money)
                self.minute, self.last = minute, last
                self.save()
            return f"🔄 New practice account with ${money:,.0f}."
        elif a:
            return "Use /crash, /crash on, /crash off or /crash reset 1000"
        return self.status()


ABOUT = ("<b>How it works</b>: once a minute I look at Bitcoin, ETH and SOL. When all three crash together within 1 to "
         "4 hours, in a rising market, I call to buy SOL, and 4 hours later to sell it. In tests that happened about 5 "
         "times a year. Have dollars (USDC) ready: the bounce starts within minutes.\n"
         "Test results: README, \"Crash calls\". Stop: /crash off, start again: /crash reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    def show(text):
        for tag in ("<b>", "</b>"):
            text = text.replace(tag, "")
        print("\n" + text + "\n", flush=True)

    calls, stop = CrashCalls(send=show), threading.Event()
    log.info("crash calls (alerts and practice money only). Ctrl+C to stop.")
    try:
        calls.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
