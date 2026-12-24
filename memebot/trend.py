"""Trend accounts: practice money only. No keys, no orders, nothing is ever bought or sold for real.

They follow, on Hyperliquid's free public prices, the one idea that held up over years of data
(README, "Trend accounts"). Once a day, just after 00:00 UTC:

FULL VERSION (would need a futures account)
1. Trends. The 30 most traded coins: bet on a rise if a coin has been rising over the last 14, 30 and
   60 days, on a fall if it has been falling. Jumpy coins get less money, and all bets are scaled so
   that they would have swung the account by a steady amount over the last 40 days.
2. New coins. Bet on a fall of every coin listed 4 to 63 days ago, unless people who bet on falls are
   already paying to do so (negative funding over the last 3 days). The same amount of money goes into
   BTC, ETH and SOL, so a rise of the whole market doesn't hurt.

SIMPLE VERSION (plain coins, no futures): the trend rule for BTC, ETH and SOL only, and only on rises.
While a coin isn't rising, its money waits in dollars. All of it waits while the whole market is falling:
while Bitcoin is below its average price of the last 200 days.

Fees, slippage and hourly funding are charged like in real life. Runs inside the dip caller (/trend),
or by itself:  python -m memebot.trend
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

import requests

from .telegram import esc

log = logging.getLogger("trend")

API = "https://api.hyperliquid.xyz/info"
DAY = 86400
WINDOW = 100                    # days of prices needed: 60 for the trend, 5 to smooth it, and some spare
STATE_FILE = "trend_account.json"
START_USD = 1000.0


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24. Only results after that day count as proof."""
    horizons: tuple = (14, 30, 60)   # days
    top: int = 30                    # most traded coins
    min_age: int = 30                # days listed, for the trend part
    min_volume: float = 1e6          # dollars a day, last 7 days
    coin_cap: float = 0.10           # largest bet per coin, before scaling
    smooth: int = 5                  # average the bets of the last 5 days: fewer trades
    risk: float = 0.20               # yearly swing the trend part is scaled to,
    risk_days: int = 40              # measured by putting today's bets on the prices of these days
    max_scale: float = 2.0
    new_from: int = 4                # days after listing
    new_days: int = 60
    new_size: float = 0.03           # of the account, for a coin that moves 8% a day
    new_min_volume: float = 3e5
    trend_share: float = 0.6
    new_share: float = 0.8
    max_gross: float = 2.0           # all bets together, times the account
    band: float = 0.25               # leave a bet alone until it is this far off
    min_order: float = 10.0          # dollars, Hyperliquid's smallest order
    cost: float = 0.0010             # fee + slippage per trade, at least
    cost_big: float = 0.0007         # the same for BTC, ETH, SOL
    fee: float = 0.00045             # Hyperliquid's fee; the real gap between buyers and sellers is added
    hedge: tuple = ("BTC", "ETH", "SOL")
    only: tuple = ()                 # just these coins instead of the most traded ones
    falls: bool = True               # bet on falls too
    market: int = 0                  # days: hold coins only while BTC is above its average price of that time


RULE = Rule()
SIMPLE = Rule(only=("BTC", "ETH", "SOL"), falls=False, coin_cap=0.40, risk=0.40, max_scale=4.0,
              trend_share=1.0, new_share=0.0, max_gross=1.0, min_order=1.0, cost=0.003, cost_big=0.003,
              market=200)


class Series:
    """Daily history of one coin. Index i = day - start; the last index is today, whose open is known."""

    def __init__(self, candles: list, start: int, today: int, first: int | None = None,
                 funding: dict | None = None):
        """candles: [unix seconds, open, close, dollar volume]; first: listing day, None = long ago."""
        n = today - start + 1
        self.o, self.c, self.v = [None] * n, [None] * n, [0.0] * n
        for t, o, c, v in candles:
            i = int(t // DAY) - start
            if 0 <= i < n and o > 0 and c > 0 and v > 0:
                self.o[i], self.c[i], self.v[i] = o, c, v
        self.first = -10 ** 6 if first is None else first - start
        self.funding = funding or {}
        self.start = start
        self.r = [0.0] * n                               # open to next open
        for i in range(n):
            if self.o[i]:
                nxt = self.o[i + 1] if i + 1 < n and self.o[i + 1] else self.c[i]
                self.r[i] = nxt / self.o[i] - 1
        self.lr = [math.log(min(50.0, max(0.02, 1 + x))) for x in self.r]

    def age(self, i: int) -> int:
        return i - self.first

    def ret(self, i: int, days: int) -> float:
        return sum(self.lr[max(0, i - days):i])

    def swing(self, i: int) -> float:
        """Typical daily move over the last 30 days (or since listing)."""
        a = max(i - 30, self.first, 0)
        return math.sqrt(sum(x * x for x in self.lr[a:i]) / max(1, i - a))

    def volume(self, i: int, days: int) -> float:
        a = max(0, i - days)
        return sum(self.v[a:i]) / max(1, i - a)

    def funding3(self, i: int) -> float | None:
        """Funding of the last 3 full days added up; None if it isn't known."""
        days = [self.funding.get(self.start + k) for k in range(i - 3, i)]
        return None if any(x is None for x in days) else sum(days)


def trend_bets(S: dict, i: int, rule: Rule = RULE) -> dict:
    """Raw bets of the trend part on day i, before scaling."""
    ok = [c for c, s in S.items()
          if s.o[i] and s.age(i) >= rule.min_age and s.volume(i, 7) >= rule.min_volume
          and (not rule.only or c in rule.only)]
    ok = sorted(ok, key=lambda c: -S[c].volume(i, 30))[:rule.top]
    out = {}
    for c in ok:
        s = S[c]
        vol = min(0.4, max(0.02, s.swing(i)))
        z = sum(max(-1.0, min(1.0, s.ret(i, n) / (vol * math.sqrt(n)))) for n in rule.horizons) / len(rule.horizons)
        w = z / vol * 0.02 / math.sqrt(len(ok)) / 2
        out[c] = max(-rule.coin_cap if rule.falls else 0.0, min(rule.coin_cap, w))
    return out


def trend_part(S: dict, today: int, rule: Rule = RULE) -> tuple[dict, float]:
    """(bets today as shares of the account, scale used)."""
    bets: dict = {}
    for i in range(today - rule.smooth + 1, today + 1):
        for c, w in trend_bets(S, i, rule).items():
            bets[c] = bets.get(c, 0.0) + w / rule.smooth
    bets = {c: w for c, w in bets.items() if w and S[c].o[today]}
    if not bets:
        return {}, 0.0
    past = [sum(w * S[c].r[i] for c, w in bets.items()) for i in range(today - rule.risk_days, today)]
    mean = sum(past) / len(past)
    swing = math.sqrt(sum((x - mean) ** 2 for x in past) / len(past)) * math.sqrt(365)
    k = min(rule.max_scale, rule.risk / swing) if swing > 0 else 0.0
    return {c: w * k for c, w in bets.items()}, k


def new_part(S: dict, today: int, rule: Rule = RULE) -> dict:
    """Bets on a fall of new coins (negative numbers)."""
    out = {}
    for c, s in S.items():
        if (c in rule.hedge or not s.o[today] or not rule.new_from <= s.age(today) < rule.new_from + rule.new_days
                or s.volume(today, 7) < rule.new_min_volume):
            continue
        f = s.funding3(today)
        if f is None or f < 0:
            continue
        out[c] = -min(rule.new_size * 0.08 / max(s.swing(today), 0.03), 2 * rule.new_size)
    return out


def targets(S: dict, today: int, rule: Rule = RULE, above: float = 0.0) -> tuple[dict, dict]:
    """Share of the account to hold in every coin today (+ = bet on a rise, - = on a fall), and the parts.
    above: how far BTC is above its long average (see TrendAccount.market), for rules that ask for it."""
    if rule.market and above < 0:
        return {}, {"new": {}, "scale": 0.0}
    tr, k = trend_part(S, today, rule)
    new = new_part(S, today, rule) if rule.new_share else {}
    out: dict = {}
    for c, w in tr.items():
        out[c] = out.get(c, 0.0) + rule.trend_share * w
    for c, w in new.items():
        out[c] = out.get(c, 0.0) + rule.new_share * w
    big = [c for c in rule.hedge if new and c in S and S[c].o[today]]
    for c in big:
        out[c] = out.get(c, 0.0) - rule.new_share * sum(new.values()) / len(big)
    gross = sum(abs(w) for w in out.values())
    if gross > rule.max_gross:
        out = {c: w * rule.max_gross / gross for c, w in out.items()}
    return out, {"new": new, "scale": k}


class Hyperliquid:
    """The exchange's free public price API. No account or key; paced under its limit."""

    def __init__(self, session: requests.Session | None = None, gap: float = 1.15):
        self.s, self.gap, self.next = session or requests.Session(), gap, 0.0
        self.spread: dict = {}       # {coin: how much worse than the middle price a real trade is}

    def ask(self, tries: int = 6, **body):
        err = None
        for attempt in range(tries):
            time.sleep(max(0.0, self.next - time.time()))
            self.next = time.time() + self.gap
            try:
                r = self.s.post(API, json=body, timeout=20)
                if r.status_code == 200:
                    return r.json()
                err = f"HTTP {r.status_code}"
            except (requests.RequestException, ValueError) as e:
                err = type(e).__name__
            if self.gap and attempt + 1 < tries:
                time.sleep(3 * (attempt + 1))
        raise ConnectionError(f"Hyperliquid prices: {err}")

    def coins(self, tries: int = 6) -> dict:
        """{coin: current price} of everything still listed."""
        meta, ctx = self.ask(tries, type="metaAndAssetCtxs")
        out = {}
        for u, c in zip(meta["universe"], ctx):
            px = float(c.get("midPx") or c.get("markPx") or 0)
            if px > 0 and not u.get("isDelisted"):
                out[u["name"]] = px
                bid, ask = c.get("impactPxs") or (px, px)      # real prices for a few thousand dollars
                self.spread[u["name"]] = (float(ask) - float(bid)) / 2 / px
        return out

    def candles(self, coin: str, start: int, now: float) -> list:
        q = self.ask(type="candleSnapshot", req=dict(coin=coin, interval="1d", startTime=start * DAY * 1000,
                                                     endTime=int(now * 1000)))
        return [[x["t"] / 1000, float(x["o"]), float(x["c"]), float(x["v"]) * float(x["c"])] for x in q or []]

    def funding(self, coin: str, since: float, now: float) -> list:
        """[[unix seconds, rate]], hourly. People betting on a rise pay the rate, the others receive it."""
        out, t = [], int(since * 1000)
        while True:
            q = self.ask(type="fundingHistory", coin=coin, startTime=t, endTime=int(now * 1000)) or []
            out += [[x["time"] / 1000, float(x["fundingRate"])] for x in q]
            if len(q) < 500:
                return out
            t = q[-1]["time"] + 1


def pct(x: float) -> str:
    return f"{0.0 if abs(x) < 0.0005 else x:+.1%}".replace("+0.0%", "0.0%")


class Book:
    """One practice account: cash, open bets, and what they cost."""

    def __init__(self, rule: Rule = RULE, usd: float = START_USD, saved: dict | None = None):
        self.rule = rule
        self.usd0 = self.cash = usd
        self.pos: dict = {}              # {coin: {"n": number of coins, below 0 = bet on a fall, "last": price}}
        self.fees = self.funding = 0.0
        self.trades = 0
        self.curve: list = []            # [day, worth]
        self.__dict__.update(saved or {})

    def saved(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "rule"}

    def value(self, px: dict) -> float:
        return self.cash + sum(p["n"] * px.get(c, p["last"]) for c, p in self.pos.items())

    def trade(self, coin: str, n: float, px: float, spread: float = 0.0) -> float:
        """Buy (n > 0) or sell n coins. Costs what the tests assumed, or today's real cost if that's worse."""
        r = self.rule
        fee = abs(n) * px * max(r.cost_big if coin in r.hedge else r.cost, r.fee + spread)
        left = self.pos.get(coin, {"n": 0.0})["n"] + n
        self.pos[coin] = {"n": left, "last": px}
        if abs(left) * px < 1e-6:
            del self.pos[coin]
        self.cash -= n * px + fee
        self.fees += fee
        self.trades += 1
        return fee

    def rebalance(self, want: dict, px: dict, spread: dict | None = None) -> list:
        """Move the account to the wanted shares. Returns [(coin, dollars traded)], sales first."""
        r, total, todo = self.rule, self.value(px), []
        if total <= 0:
            return []
        for c in sorted(set(want) | set(self.pos)):
            p = self.pos.get(c)
            price = px.get(c) or (p and p["last"])
            if not price:
                continue
            t, h = want.get(c, 0.0), (p["n"] * price / total if p else 0.0)
            if t == 0 and p:
                todo.append((-p["n"] * price, c, price))
            elif abs(t - h) > r.band * abs(t) and abs(t - h) * total > r.min_order:
                todo.append(((t - h) * total, c, price))
        done = []
        for usd, c, price in sorted(todo):
            if usd > 0 and not r.falls:                  # plain coins: only with money that is there
                usd = min(usd, self.cash * 0.99)
                if usd < r.min_order:
                    continue
            self.trade(c, usd / price, price, (spread or {}).get(c, 0.0))
            done.append((c, usd))
        return done

    def close_day(self, today: int, px: dict):
        for c, p in self.pos.items():
            p["last"] = px.get(c, p["last"])
        self.curve.append([today, round(self.value(px), 4)])

    def worst_drop(self) -> float:
        top, low = self.usd0, 0.0
        for _, v in self.curve:
            top = max(top, v)
            low = min(low, v / top - 1)
        return low


class TrendAccount:
    """Loads the prices once a day, runs both accounts, and talks to Telegram."""
    NAMES = {"full": ("Full version", RULE), "simple": ("Simple version", SIMPLE)}

    def __init__(self, send=print, path: str | None = STATE_FILE, api: Hyperliquid | None = None):
        self.send, self.path, self.api = send, path, api or Hyperliquid()
        self.lock = threading.RLock()
        self.px: dict = {}
        self.busy = False
        self.problem = ""
        self.new_account(START_USD)
        if path and Path(path).exists():
            try:
                x = json.loads(Path(path).read_text(encoding="utf-8"))
                self.books = {k: Book(rule, saved=x["books"][k]) for k, (_, rule) in self.NAMES.items()}
                self.on, self.t0, self.day, self.t_fund, self.btc0, self.new, self.above = (
                    x["on"], x["t0"], x["day"], x["t_fund"], x["btc0"], x["new"], x.get("above"))
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
                log.error("%s can't be read (%s): starting new practice accounts", path, type(e).__name__)
                os.replace(path, path + ".bad")
                self.new_account(START_USD)

    def new_account(self, usd: float):
        self.books = {k: Book(rule, usd) for k, (_, rule) in self.NAMES.items()}
        self.on, self.t0 = True, time.time()
        self.day = self.t_fund = self.btc0 = None        # last day done, last funding time, first BTC price
        self.new: list = []                              # new coins it bets against
        self.above = None                                # how far BTC was above its long average

    def save(self):
        if self.path:
            x = {k: getattr(self, k) for k in ("on", "t0", "day", "t_fund", "btc0", "new", "above")}
            x["books"] = {k: b.saved() for k, b in self.books.items()}
            Path(self.path + ".tmp").write_text(json.dumps(x), encoding="utf-8")
            os.replace(self.path + ".tmp", self.path)

    # ---------- once a day ----------
    def load(self, now: float) -> tuple[dict, int]:
        """Prices of all coins. Raises if too many are missing, so a bad connection never causes trades."""
        today = int(now // DAY)
        start = today - WINDOW + 1
        S, missing = {}, 0
        for c, price in self.api.coins().items():
            try:
                q = [x for x in self.api.candles(c, start, now) if x[3] > 0]
            except ConnectionError:
                missing += 1
                if missing > 5:
                    raise
                continue
            if not q:
                continue
            if q[-1][0] < today * DAY:                   # nobody has traded it yet today
                q.append([today * DAY, price, price, 1.0])
            first = int(q[0][0] // DAY)
            first = first if first > start + 2 else None      # older than the window: listed long ago
            fund = {}
            if first is not None and RULE.new_from <= today - first < RULE.new_from + RULE.new_days:
                for t, rate in self.api.funding(c, (today - 3) * DAY + 60, today * DAY + 60):
                    d = int((t - 60) // DAY)
                    fund[d] = fund.get(d, 0.0) + rate
            S[c] = Series(q, start, today, first, fund)
        if any(c not in S for c in RULE.hedge) or len(S) < 40:
            raise ConnectionError(f"only {len(S)} coins loaded")
        return S, today - start

    def market(self, now: float) -> float:
        """How far BTC opened above its average price of the last 200 days (0.1 = 10%). Below 0: a falling market."""
        days = SIMPLE.market
        opens = [x[1] for x in self.api.candles("BTC", int(now // DAY) - days + 1, now) if x[1] > 0]
        if len(opens) < 0.9 * days:
            raise ConnectionError("BTC's prices of the last 200 days are missing")
        return opens[-1] / math.exp(sum(map(math.log, opens)) / len(opens)) - 1

    def funding_due(self, now: float) -> dict:
        """{coin: funding rates added up since the last time}. Slow: one request per bet."""
        since = self.t_fund
        if not since:
            return {}
        return {c: sum(rate for t, rate in self.api.funding(c, since + 1, now) if t > since)
                for c in list(self.books["full"].pos)}

    def charge_funding(self, due: dict, now: float, px: dict) -> float:
        """Bets on a rise pay the funding rate, bets on a fall receive it (or the other way round)."""
        b, paid = self.books["full"], 0.0
        for c, rate in due.items():
            p = b.pos[c]
            paid += rate * p["n"] * (p["last"] + px.get(c, p["last"])) / 2
        self.t_fund = now
        b.cash -= paid
        b.funding -= paid
        return paid

    def daily(self, now: float | None = None) -> bool:
        """Work out today's bets and trade. Returns False if today is already done."""
        now = now or time.time()
        today = int(now // DAY)
        if self.day == today:
            return False
        self.busy = True
        try:
            S, i = self.load(now)
            above = self.market(now)
            want = {k: targets(S, i, rule, above) for k, (_, rule) in self.NAMES.items()}
            t = max(now, time.time())
            due = self.funding_due(t)
            px = self.api.coins()
            with self.lock:
                before = {k: b.curve[-1][1] for k, b in self.books.items() if b.curve}
                self.charge_funding(due, t, px)
                for k, b in self.books.items():
                    b.rebalance(want[k][0], px, self.api.spread)
                    b.close_day(today, px)
                self.px, self.day, self.new, self.above = px, today, sorted(want["full"][1]["new"]), above
                self.btc0 = self.btc0 or px.get("BTC")
                self.save()
        finally:
            self.busy = False
        self.problem = ""
        self.send(self.daily_text(before))
        return True

    def run(self, stop: threading.Event):
        while not stop.is_set():
            wait = 30.0
            try:
                now = time.time()
                if self.on and self.day != int(now // DAY) and now % DAY > 60:
                    log.info("trend accounts: loading prices, takes about 4 minutes")
                    self.daily()
                    log.info("trend accounts: %s", ", ".join(
                        f"{k} ${b.value(self.px):,.2f}" for k, b in self.books.items()))
            except Exception as e:
                self.problem = f"{type(e).__name__}: {e}"
                log.warning("trend accounts: %s, trying again in 10 minutes", self.problem)
                wait = 600.0
            stop.wait(wait)

    # ---------- messages ----------
    def bets(self, b: Book) -> str:
        total = b.value(self.px)
        q = sorted(((p["n"] * self.px.get(c, p["last"]) / total, c) for c, p in b.pos.items()),
                   key=lambda z: -abs(z[0]))
        lines = []
        for title, sign in (("📈 On a rise" if b.rule.falls else "Holds", 1), ("📉 On a fall", -1)):
            part = [(v, c) for v, c in q if v * sign > 0]
            if part:
                show = ", ".join(f"{esc(c)}{'🆕' if c in self.new else ''} {abs(v):.0%}" for v, c in part[:8])
                lines.append(f"{title}: {show}{f' and {len(part) - 8} more' if len(part) > 8 else ''}")
        if not lines and b.rule.market and (self.above or 0) < 0:
            return f"All in dollars: the market is falling (BTC is {-self.above:.0%} below its 200-day average)."
        if not lines:
            return "No bets open." if b.rule.falls else "All in dollars: BTC, ETH and SOL aren't rising."
        if not b.rule.falls and b.cash > 0.01 * total:
            lines[0] += ", the rest in dollars"
        return "\n".join(lines)

    def just_btc(self) -> str:
        now = self.px.get("BTC")
        return f"Just holding BTC since the start: {pct(now / self.btc0 - 1)}\n" if now and self.btc0 else ""

    def daily_text(self, before: dict) -> str:
        lines = ["<b>📈 Trend accounts</b> (practice money)" + ("" if before else ": started")]
        for k, b in self.books.items():
            v = b.value(self.px)
            change = "" if k not in before else (f" ({pct(v / before[k] - 1)} since the last update, "
                                                 f"{pct(v / b.usd0 - 1)} since the start)")
            lines += [f"<b>{self.NAMES[k][0]}: ${v:,.2f}</b>{change}", self.bets(b)]
        if before:
            return "\n".join(lines) + "\n" + self.just_btc() + "Details: /trend"
        return "\n".join(lines) + ("\nThey trade once a day, just after 00:00 UTC, and I send you the result. "
                                   "Details: /trend, stop: /trend off")

    def status(self) -> str:
        with self.lock:
            if self.day is not None and not self.busy:
                try:
                    self.px = self.api.coins(tries=1)
                except Exception as e:
                    log.debug("trend prices: %s", e)
            head = f"<b>📈 Trend accounts</b> (practice money) {'▶️ on' if self.on else '⏸ off'}\n"
            if self.day is None:
                return head + (f"No prices yet ({esc(self.problem)}). It tries again every 10 minutes." if self.problem
                               else "Loading prices, about 4 minutes." if self.on else "Start with /trend on.")
            lines = []
            for k, b in self.books.items():
                v = b.value(self.px)
                work = sum(abs(p["n"] * self.px.get(c, p["last"])) for c, p in b.pos.items()) / v
                lines += [f"<b>{self.NAMES[k][0]}: ${v:,.2f}</b> ({pct(v / b.usd0 - 1)} since the start)",
                          self.bets(b),
                          f"Money at work {work:.0%}, worst drop so far {pct(b.worst_drop())}, trades {b.trades}, "
                          f"fees ${b.fees:.2f}" + (f", funding {b.funding:+.2f}$" if b.rule.falls else ""), ""]
            day = int((time.time() - self.t0) / DAY) + 1
            return (head + f"Day {day}, each started with ${self.books['full'].usd0:,.0f}\n\n" + "\n".join(lines)
                    + self.just_btc() + "\n" + ABOUT)

    def command(self, arg: str) -> str:
        a = arg.strip().lower().split()
        if a and a[0] in ("on", "off"):
            with self.lock:
                self.on = a[0] == "on"
                self.save()
        elif a and a[0] == "reset":
            try:
                usd = float(a[1].replace("$", "").replace(",", "")) if len(a) > 1 else START_USD
            except ValueError:
                usd = 0
            if not 50 <= usd <= 1e7:
                return "Usage: /trend reset 1000 (new practice accounts with 1,000 dollars each)"
            if self.busy:
                return "It's working out today's bets. Try again in 5 minutes."
            with self.lock:
                self.new_account(usd)
                self.save()
            return f"🔄 New practice accounts with ${usd:,.0f} each. The first bets come in about 5 minutes."
        elif a:
            return "Use /trend, /trend on, /trend off or /trend reset 1000"
        return self.status()


ABOUT = ("<b>Full version</b>: bets on 2-8 week trends, up and down, in the 30 most traded coins, and on falls of "
         "brand-new coins 🆕. For real it would need a futures account.\n"
         "<b>Simple version</b>: holds BTC, ETH and SOL only while they rise, and nothing while the whole market "
         "falls (BTC below its 200-day average). Plain coins are enough.\n"
         "Test results: README, \"Trend accounts\". Stop: /trend off, start again: /trend reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    def show(text):
        for tag in ("<b>", "</b>"):
            text = text.replace(tag, "")
        print("\n" + text + "\n", flush=True)

    acc, stop = TrendAccount(send=show), threading.Event()
    log.info("trend accounts (practice money only). Ctrl+C to stop.")
    if acc.day is not None:
        show(acc.status())
    try:
        acc.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
