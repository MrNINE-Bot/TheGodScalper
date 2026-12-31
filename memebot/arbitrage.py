"""Arbitrage finder: looks for coins that cost less on one exchange than buyers pay on another. A program of its own,
with its own Telegram bot. Alerts and practice money only: no keys, no orders, nothing is ever bought or sold for real.

    python -m memebot.arbitrage            Windows: start_arbitrage.bat

Every 20 seconds it compares all prices of KuCoin, Gate, Bitget and HTX (exchanges.py). Most price gaps aren't real, so
each one has to pass all of this:

1. Is it the same coin? Different coins often share a name. The address on the blockchain must be the same.
2. Can it be moved? The first exchange must send it and the second one receive it, on the same network. Big gaps are
   often there just because that is switched off.
3. Does anybody trade it on both sides? And is the gap below 30%? Otherwise something is wrong that can't be seen here.
4. Is there enough for sale? It reads the real offers on both sides and works out what different amounts would bring,
   after both trading fees, the fee for sending the coin, and the fee for bringing the dollars back.

What is left is a call. The practice account then does what a person could do: a minute later it buys, if the gap is
still there, waits as long as the transfer takes, and sells for what buyers pay at that moment. README, "Arbitrage
finder", shows what came out of it.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .exchanges import ALL, Net, same_coin
from .gooddip import clock, usd
from .quick import names
from .telegram import Telegram, any_window, esc, plain
from .trader import dollars_, only_one, secret, stay_awake
from .trend import pct

log = logging.getLogger("arbitrage")

STATE_FILE, TOKEN_FILE = "arbitrage.json", "arbitrage_token.txt"


@dataclass(frozen=True)
class Rule:
    every: int = 20                 # seconds between two looks at all prices (each one loads half a megabyte)
    crowd: float = 10_000           # dollars a day that must change hands on both sides
    silly: float = 0.30             # a gap this big is never real
    dollars: float = 1.0            # a call must bring at least this much
    person: int = 60                # seconds a person needs to buy after a call
    again: int = 3 * 3600           # seconds until the same gap can be a call again
    pause: int = 600                # a gap that is away for so many seconds counts as a new one
    late: int = 300                 # after so many seconds it's too late to buy: the bot was off
    rest: int = 120                 # seconds until offers that weren't good enough are read again,
    wider: float = 0.003            # or until the gap has grown by this much
    most: int = 25                  # gaps whose offers are read at the same look
    lists: int = 600                # seconds after which it asks again what can be moved,
    old: int = 1800                 # and after which an answer is too old to trust
    patience: int = 1800            # seconds it tries to get the prices for a sale
    sizes: tuple = (50, 100, 200, 300, 500, 1000, 2000, 5000, 10_000)     # dollars


RULE = Rule()
# About how many minutes a coin needs from one exchange to the other: sending, the network, and the confirmations
# they ask for (December 2026)
MINUTES = {"sol": 5, "bsc": 5, "trx": 5, "avaxc": 5, "sui": 5, "apt": 5, "ton": 5, "near": 5, "xlm": 5, "arb": 10,
           "op": 10, "matic": 12, "base": 15, "eth": 18, "btc": 45}
OTHERS = 10                         # minutes on every other network
# Fee for sending a coin when no exchange publishes it, in dollars
FEES = {"eth": 4.0, "btc": 4.0}
WHY = {"other": "another coin with the same name", "unknown": "I can't see if it's the same coin",
       "blocked": "it can't be sent or received right now", "dead": "hardly anybody trades it on one side",
       "silly": "too big to be real", "thin": "too few coins for sale, or the fees are higher",
       "soon": "I haven't read its offers yet"}


# ---------- what a trade really brings ----------
def buy(asks: list, dollars: float, fee: float) -> float | None:
    """So many coins for these dollars, the fee included. None: not that many for sale."""
    left, got = dollars / (1 + fee), 0.0
    for px, n in asks:
        take = min(n, left / px)
        got, left = got + take, left - take * px
        if left <= dollars * 1e-9:
            return got
    return None


def sell(bids: list, coins: float, fee: float) -> tuple[float, float]:
    """(dollars for these coins after the fee, coins that nobody wants)"""
    left, got = coins, 0.0
    for px, n in bids:
        take = min(n, left)
        got, left = got + take * px, left - take
        if left <= coins * 1e-9:
            return got * (1 - fee), 0.0
    return got * (1 - fee), left


@dataclass
class Gap:
    """One coin, cheaper on exchange a than buyers pay on b."""
    coin: str
    a: str
    b: str
    size: float                     # 0.02: 2% before all costs
    why: str = ""                   # why it isn't real, "" if nothing speaks against it
    net: Net | None = None          # the network to send it on
    fee: float = 0.0                # for sending it, in coins
    home: float = 0.0               # for bringing the dollars back
    usd: float = 0.0                # the best amount to use,
    coins: float = 0.0              # the coins that arrive for it,
    gain: float = 0.0               # and what is left in the end, in dollars
    pay: float = 0.0                # the highest price paid for that amount

    @property
    def key(self) -> str:
        return f"{self.coin} {self.a} {self.b}"

    @property
    def minutes(self) -> int:
        return MINUTES.get(self.net.chain, OTHERS) if self.net else OTHERS


class Finder:
    KEEP = ("on", "usd", "least", "use", "usd0", "cash", "lots", "past", "called")

    def __init__(self, send=print, path: str | None = STATE_FILE, exchanges=None):
        self.send, self.path = send, path
        self.x = {e.name: e for e in (exchanges or [e() for e in ALL])}
        self.pool = ThreadPoolExecutor(2 * len(self.x) + 4)
        self.lock = threading.RLock()
        self.nets: dict = {}                             # {exchange: {coin: [Net]}},
        self.asked: dict = {}                            # when it said so,
        self.retry: dict = {}                            # and when to ask it again
        self.tried: dict = {}                            # {gap: (time its offers were read, its size then)}
        self.since: dict = {}                            # {real gap: (when it was first seen, and when last)}
        self.down: dict = {}                             # {exchange: why there are no prices from it}
        self.gaps: list = []                             # of the last look, the biggest first
        self.looked = 0.0
        self.on, self.usd, self.least, self.use = True, 200.0, 0.005, list(self.x)
        self.new_account(1000.0)
        if path and Path(path).exists():
            try:
                self.read(json.loads(Path(path).read_text(encoding="utf-8")))
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
                log.error("%s can't be read (%s): starting a new practice account", path, type(e).__name__)
                os.replace(path, path + ".bad")
                self.new_account(1000.0)

    def new_account(self, dollars: float):
        self.usd0 = self.cash = dollars
        self.lots: list = []                             # practice trades that aren't finished
        self.past: list = []                             # finished ones, and gaps that closed before the purchase
        self.called: dict = {}                           # {gap: time of its last call}

    def read(self, x: dict):
        new = dict(on=bool(x["on"]), usd=float(x["usd"]), least=float(x["least"]),
                   use=[e for e in x["use"] if e in self.x], usd0=float(x["usd0"]), cash=float(x["cash"]),
                   lots=[dict(q) for q in x["lots"] if q["a"] in self.x and q["b"] in self.x],
                   past=[dict(q) for q in x["past"]], called={k: float(t) for k, t in x["called"].items()})
        for k, v in new.items():
            setattr(self, k, v)

    def save(self):
        if self.path:
            Path(self.path + ".tmp").write_text(json.dumps({k: getattr(self, k) for k in self.KEEP}),
                                                encoding="utf-8")
            os.replace(self.path + ".tmp", self.path)

    # ---------- looking for gaps ----------
    def lists(self, now: float):
        """Which coins can be moved where. An exchange that doesn't answer keeps its last answer for 30 minutes."""
        def one(e: str):
            self.retry[e] = now + 60
            try:
                self.nets[e], self.asked[e], self.retry[e] = self.x[e].coins(), now, now + RULE.lists
            except (ConnectionError, KeyError, TypeError, ValueError, AttributeError) as err:
                log.info("%s doesn't say what can be moved (%s)", e, err)
                if now - self.asked.get(e, 0) > RULE.old:
                    self.nets.pop(e, None)
        list(self.pool.map(one, [e for e in self.use if now >= self.retry.get(e, 0)]))

    def prices(self) -> dict:
        def one(e: str) -> dict:
            try:
                x = self.x[e].prices()
                self.down.pop(e, None)
                return x
            except (ConnectionError, KeyError, TypeError, ValueError, AttributeError) as err:
                self.down[e] = str(err) if isinstance(err, ConnectionError) else f"{e}: strange answer"
                return {}
        return dict(zip(self.use, self.pool.map(one, self.use)))

    def route(self, coin: str, a: str, b: str, price: float) -> tuple[str, Net | None, float]:
        """(why it can't be moved or "", the cheapest network, the fee in coins)"""
        out, into = self.nets.get(a, {}).get(coin), self.nets.get(b, {}).get(coin)
        if not out or not into:
            return "unknown", None, 0.0
        same = [(x, y) for x in out for y in into if same_coin(coin, x, y)]
        if not same:
            return "other", None, 0.0
        ways = [(x, self.fee(coin, x, price)) for x, y in same if x.out and y.into]
        if not ways:
            return "blocked", None, 0.0
        net, fee = min(ways, key=lambda w: (round(w[1] * price + w[0].share * self.usd, 1),
                                            MINUTES.get(w[0].chain, OTHERS)))
        return "", net, fee

    def fee(self, coin: str, net: Net, price: float) -> float:
        """For sending the coin. Gate doesn't publish it: then the highest one of the others counts."""
        if net.fee is not None:
            return net.fee
        known = [n.fee for x in self.nets.values() for n in x.get(coin, [])
                 if n.fee is not None and same_coin(coin, net, n)]
        return max(known) if known else FEES.get(net.chain, 1.0) / price

    def home(self, a: str, b: str) -> float:
        """What it costs to bring the dollars (USDT) back from b to a, where the next purchase starts."""
        why, _, fee = self.route("USDT", b, a, 1.0)
        return 1.0 if why else fee

    def compare(self, prices: dict) -> list:
        """All gaps that are bigger than the two trading fees, the biggest first."""
        out = []
        for a, cheap in prices.items():
            for b, dear in prices.items():
                if a == b:
                    continue
                for coin in cheap.keys() & dear.keys():
                    p, q = cheap[coin], dear[coin]
                    size = q.bid / p.ask - 1
                    if size <= self.x[a].cost(coin) + self.x[b].cost(coin):
                        continue
                    why, net, fee = self.route(coin, a, b, p.ask)
                    if not why and size >= RULE.silly:
                        why = "silly"
                    if not why and min(p.day, q.day) < RULE.crowd:
                        why = "dead"
                    out.append(Gap(coin, a, b, size, why, net, fee, self.home(a, b) if not why else 0.0))
        return sorted(out, key=lambda g: -g.size)

    def offers(self, g: Gap, most: float, books: tuple | None = None) -> Gap:
        """Reads the real offers on both sides and finds the amount that brings the most."""
        (_, asks), (bids, _) = books or self.pool.map(lambda e: self.x[e].book(g.coin), (g.a, g.b))
        g.usd = g.coins = g.gain = 0.0
        for n in sorted({*(s for s in RULE.sizes if s < most), most}):
            got = buy(asks, n, self.x[g.a].cost(g.coin))
            if got is None:
                break
            sent = got * (1 - g.net.share) - g.fee
            if sent <= 0 or got < g.net.least:
                continue
            back, left = sell(bids, sent, self.x[g.b].cost(g.coin))
            if left:
                break
            if not g.usd or back - n - g.home > g.gain:
                g.usd, g.coins, g.gain = n, sent, back - n - g.home
                paid, g.pay = 0.0, 0.0
                for px, many in asks:                    # up to which price that goes
                    paid, g.pay = paid + many, px
                    if paid >= got * (1 - 1e-9):
                        break
        g.why = "" if g.gain > 0 else "thin"
        return g

    def good(self, g: Gap) -> bool:
        return not g.why and g.gain >= max(RULE.dollars, self.least * g.usd)

    def look(self, now: float | None = None) -> list:
        """One look at all prices. Answers with the new calls."""
        now = now or time.time()
        self.lists(now)
        gaps = self.compare(self.prices())
        rest = {k: x for k, x in self.tried.items() if now - x[0] < RULE.rest}
        check = [g for g in gaps if not g.why
                 and (g.key not in rest or g.size > rest[g.key][1] + RULE.wider)][:RULE.most]

        def one(g: Gap):
            try:
                self.offers(g, self.usd)
            except (ConnectionError, KeyError, TypeError, ValueError, IndexError) as e:
                log.debug("%s: %s", g.key, e)
                g.why = "thin"
        with ThreadPoolExecutor(4) as pool:              # not the shared one: offers() waits for that
            list(pool.map(one, check))
        seen = {g.key for g in check}
        for g in gaps:
            if not g.why and g.key not in seen:
                g.why = "thin" if g.key in rest else "soon"
        new = []
        with self.lock:
            self.tried = rest | {g.key: (now, g.size) for g in check if g.why}
            self.gaps, self.looked = gaps, now
            self.since = {k: x for k, x in self.since.items() if now - x[1] < RULE.pause}
            self.since |= {g.key: (self.since.get(g.key, (now,))[0], now) for g in gaps if not g.why}
            self.called = {k: t for k, t in self.called.items() if now - t < RULE.again}
            busy, free = {q["coin"] for q in self.lots}, self.cash - sum(q["usd"] for q in self.lots if not q["bought"])
            for g in sorted(check, key=lambda g: -g.gain):
                if self.good(g) and g.key not in self.called and g.coin not in busy:
                    busy.add(g.coin)
                    self.called[g.key] = now
                    if own := free >= g.usd:
                        free -= g.usd
                        self.lots.append(dict(t=now, coin=g.coin, a=g.a, b=g.b, hope=g.gain, usd=g.usd, bought=False,
                                              due=now + RULE.person))
                    new.append((g, own))
            if new:
                self.save()
        for g, own in new:
            self.send(self.call(g, own))
        return [g for g, _ in new]

    # ---------- practice money ----------
    def follow(self, now: float | None = None):
        """What is due now: purchases a minute after the call, and sales when the coins have arrived."""
        now = now or time.time()
        for q in [q for q in self.lots if now >= q["due"]]:
            try:
                text = (self.sold if q["bought"] else self.purchase)(q, now)
            except (ConnectionError, KeyError, TypeError, ValueError, IndexError) as e:
                if now - q["due"] < RULE.patience:
                    log.debug("%s: %s, trying again", q["coin"], e)
                    continue
                text = self.lost(q)
            with self.lock:
                self.save()
            if text:
                self.send(text)

    def finish(self, q: dict, **result) -> dict:
        self.lots.remove(q)
        done = dict(t=q["t"], coin=q["coin"], a=q["a"], b=q["b"], usd=q["usd"], hope=q["hope"]) | result
        self.past.append(done)
        return done

    def purchase(self, q: dict, now: float) -> str:
        """A minute after the call. If the gap is gone, a sensible person doesn't buy any more."""
        if now - q["due"] > RULE.late:
            with self.lock:
                if any(x is q for x in self.lots):
                    self.finish(q, missed=True)
            return ""
        if not self.nets.get(q["a"]) or not self.nets.get(q["b"]):
            raise ConnectionError("just started, it isn't known yet what can be moved")
        price = self.x[q["a"]].book(q["coin"])[1][0][0]
        why, net, fee = self.route(q["coin"], q["a"], q["b"], price)
        g = Gap(q["coin"], q["a"], q["b"], 0.0, why, net, fee, self.home(q["a"], q["b"]))
        if not why:
            self.offers(g, q["usd"])
        with self.lock:
            if not any(x is q for x in self.lots):       # /reset in the meantime
                return ""
            if g.why or g.gain < RULE.dollars / 2:
                self.finish(q, gone=True)
                return (f"💨 <b>{esc(q['coin'])}: too late, don't buy.</b> The gap between {q['a']} and {q['b']} is "
                        "gone, or too small for the costs now.")
            self.cash -= g.usd
            q |= dict(bought=True, usd=g.usd, coins=g.coins, home=g.home, hope=g.gain, due=now + g.minutes * 60)
        return ""

    def sold(self, q: dict, now: float) -> str:
        back, left = sell(self.x[q["b"]].book(q["coin"])[0], q["coins"], self.x[q["b"]].cost(q["coin"]))
        with self.lock:
            if not any(x is q for x in self.lots):
                return ""
            gain = back - q["home"] - q["usd"]
            self.cash += q["usd"] + gain
            self.finish(q, gain=gain)
        return (f"{'✅' if gain > 0 else '❌'} <b>{esc(q['coin'])} arrived on {q['b']} and was sold: {dollars_(gain)} "
                f"({pct(gain / q['usd'])})</b>\nPractice money: ${q['usd']:,.0f} from {q['a']}, "
                f"{(now - q['t']) / 60:.0f} minutes after the call. Hoped for: {dollars_(q['hope'])}."
                + (" Not all of it found a buyer." if left else "") + f"\n\n{self.account()}")

    def lost(self, q: dict) -> str:
        with self.lock:
            if not any(x is q for x in self.lots):
                return ""
            if q["bought"]:
                self.cash += q["usd"]
            self.finish(q, missed=True)
        return f"🤷 {esc(q['coin'])}: {q['b' if q['bought'] else 'a']} gives no prices, so I don't count this one."

    # ---------- messages ----------
    def call(self, g: Gap, own: bool = True) -> str:
        a, b, coin = self.x[g.a], self.x[g.b], esc(g.coin)
        lost = g.fee + g.net.share * g.coins
        return (f"💱 <b>{coin}: {dollars_(g.gain)} with ${g.usd:,.0f} ({pct(g.gain / g.usd)})</b>\n"
                f"1. Buy it on <a href=\"{esc(a.link(g.coin))}\">{g.a}</a> for ${g.usd:,.0f}. Pay at most "
                f"{usd(g.pay)}.\n"
                f"2. Send it to your {g.b} account, network <b>{esc(g.net.chain.upper())}</b>. That costs about "
                f"{many(lost)} {coin} and takes about {g.minutes} minutes.\n"
                f"3. Sell it on <a href=\"{esc(b.link(g.coin))}\">{g.b}</a>. Now you'd get "
                f"${g.usd + g.gain + g.home:,.2f}.\n"
                + (f"The address of the coin, the same on both exchanges: <code>{esc(g.net.shown)}</code>\n"
                   if g.net.address else "")
                + "All fees are counted. <b>The gap can close while the coins are on the way.</b> Look at both prices "
                  "again before you buy."
                + (" I follow it with practice money." if own else " My practice money is all in use right now."))

    def account(self) -> str:
        done, gone = [q for q in self.past if "gain" in q], sum(1 for q in self.past if q.get("gone"))
        worth = self.cash + sum(q["usd"] for q in self.lots if q["bought"])
        out = [f"Practice account: ${worth:,.2f} ({pct(worth / self.usd0 - 1)}), started with ${self.usd0:,.0f}."]
        if done:
            total, spent = sum(q["gain"] for q in done), sum(q["usd"] for q in done)
            out.append(f"Finished: {sum(q['gain'] > 0 for q in done)} of {len(done)} won, {dollars_(total)} together, "
                       f"{pct(total / spent)} on average. Hoped for: {dollars_(sum(q['hope'] for q in done))}.")
        if gone:
            out.append(f"{gone} more closed before a person could buy.")
        return "\n".join(out)

    def line(self, g: Gap) -> str:
        head = f"{esc(g.coin)} {g.size:+.1%}, {g.a} → {g.b}: "
        if g.why:
            return head + WHY[g.why]
        first, last = self.since.get(g.key, (0, 0))
        return head + f"<b>{dollars_(g.gain)} with ${g.usd:,.0f}</b>" + (
            f", open for {(last - first) / 60:.0f} minutes" if last - first >= 60 else "")

    def now(self, arg: str = "") -> str:
        with self.lock:
            gaps = list(self.gaps)
        if not self.looked:
            return "I'm still loading the prices. Try again in a minute."
        real, fake, seen = sorted((g for g in gaps if not g.why), key=lambda g: -g.gain), [], Counter()
        for g in gaps:                                   # two of each kind, without coins that only share a name
            if g.why and g.why != "soon" and g.size < 1 and seen[g.why] < 2:
                seen[g.why] += 1
                fake.append(g)
        out = ["<b>Real after all costs</b>"] + ([f"• {self.line(g)}" for g in real[:8]] or ["None right now."])
        out.append(f"\nA call comes from {pct(self.least)} and ${RULE.dollars:.0f}.\n\n<b>Some that aren't real, and "
                   "why</b>")
        return "\n".join(out + ([f"• {self.line(g)}" for g in fake] or ["None right now."]))

    def status(self, arg: str = "") -> str:
        with self.lock:
            why = Counter(g.why for g in self.gaps)
            out = [f"<b>💱 Arbitrage finder</b> {'▶️ on' if self.on else '⏸ off'}",
                   f"I compare {names(self.use)}. A call comes from {pct(self.least)}, with at most ${self.usd:,.0f}."]
            if self.on and self.looked:
                out.append(f"Last look {max(0, time.time() - self.looked):.0f} seconds ago: {len(self.gaps)} price "
                           f"gaps, <b>{why.pop('', 0)} of them real after all costs</b>.")
                out += [f"• {n}: {WHY[k]}" for k, n in why.most_common()]
            out += [f"⚠️ No prices from {esc(e)}. I keep trying." for e in self.down if e in self.use]
            for q in self.lots:
                out.append(f"🚚 {esc(q['coin'])}, {q['a']} → {q['b']}, ${q['usd']:,.0f}: " + (
                    f"arrives {clock(q['due'])}" if q["bought"] else "just called"))
            out.append("\n" + self.account())
            out += [f"• {clock(q['t'])} {esc(q['coin'])}, {q['a']} → {q['b']}: " + (
                "closed too soon" if q.get("gone") else "not counted" if q.get("missed") else
                f"{dollars_(q['gain'])} with ${q['usd']:,.0f}") for q in self.past[-6:]]
        return "\n".join(out)

    # ---------- commands ----------
    def money(self, arg: str) -> str:
        x = amount(arg)
        if x is None or not 20 <= x <= 10_000:
            return f"At most ${self.usd:,.0f} for one trade. Change it with /money 500 (from 20 to 10000)."
        with self.lock:
            self.usd, self.tried = x, {}
            self.save()
        return f"✅ From now on I work out each gap with at most ${x:,.0f}."

    def percent(self, arg: str) -> str:
        x = amount(arg)
        if x is None or not 0.1 <= x <= 20:
            return (f"I call gaps that bring at least {pct(self.least)} after all costs. Change it with /least 0.5 "
                    "(percent, from 0.1 to 20).")
        with self.lock:
            self.least = x / 100
            self.save()
        return f"✅ From now on I call gaps that bring at least {pct(self.least)} after all costs."

    def exchanges(self, arg: str) -> str:
        known = {e.lower(): e for e in self.x}
        words = arg.lower().replace(",", " ").split()
        pick = list(known.values()) if words == ["all"] else [e for k, e in known.items() if k in words]
        if len(pick) < 2 or (words != ["all"] and set(words) - set(known)):
            return (f"I compare {names(self.use)}. Only some of them? Send for example /use kucoin gate, and /use all "
                    f"for all of them. I know {names(self.x)}.")
        with self.lock:
            self.use, self.gaps, self.looked = pick, [], 0.0
            self.down = {e: why for e, why in self.down.items() if e in pick}
            self.save()
        return f"✅ From now on I compare {names(pick)}."

    def switch(self, on: bool) -> str:
        with self.lock:
            self.on = on
            self.save()
        return ("▶️ I'm looking for gaps again." if on else
                "⏸ No new calls. What is on the way is still followed. /on starts again.")

    def reset(self, arg: str) -> str:
        x = amount(arg) if arg.strip() else 1000.0
        if x is None or not 100 <= x <= 1_000_000:
            return "Send for example /reset 1000 for a new practice account with $1,000."
        with self.lock:
            self.new_account(x)
            self.save()
        return f"✅ New practice account with ${x:,.0f}."

    def commands(self) -> dict:
        return {"status": self.status, "now": self.now, "money": self.money, "least": self.percent,
                "use": self.exchanges, "on": lambda a: self.switch(True), "off": lambda a: self.switch(False),
                "reset": self.reset, "help": lambda a: HELP, "start": lambda a: HELP}

    def run(self, stop: threading.Event):
        again, trouble = 0.0, ""
        while not stop.wait(1):
            try:
                self.follow()
                if self.on and time.time() >= again:
                    again = time.time() + RULE.every
                    self.look()
                trouble = ""
            except Exception as e:                       # it must go on, whatever an exchange sends
                if trouble != (trouble := f"{type(e).__name__}: {e}"):
                    log.exception("looking for gaps")
                again = time.time() + 30


def many(coins: float) -> str:
    """18,250 or 0.0305, never 1.8e+04"""
    return f"{coins:,.0f}" if coins >= 100 else f"{coins:.6f}".rstrip("0").rstrip(".")


def amount(text: str) -> float | None:
    try:
        x = float(text.strip().strip("$%").replace(",", ""))
        return x if x == x else None
    except ValueError:
        return None


HELP = ("💱 <b>Arbitrage finder</b>\nI look for coins that cost less on one exchange than buyers pay on another: "
        "KuCoin, Gate, Bitget and HTX. I check if it's the same coin, if it can be sent right now, how much is for "
        "sale, and all fees. I only tell you, and follow each call with practice money. I never trade.\n\n"
        "/now - the gaps of this moment, and why most of them aren't real\n/status - what I do, and the results\n"
        "/money 500 - work with at most $500 for each trade\n/least 0.5 - call from 0.5% after all costs\n"
        "/use kucoin gate - only the exchanges where you have an account (/use all)\n/off - no new calls\n"
        "/on - start again\n/reset 1000 - a new practice account\n/help - this message\n\n"
        "⚠️ The gap can close while your coins are on the way. Exchanges can also stop a transfer to check you. Only "
        "use money you can lose, look first how the practice account does, and send a small amount before a big one. A "
        "gap that stays open for hours often has a reason that I can't see: otherwise somebody would have taken it.")
MENU = [("now", "The gaps of this moment"), ("status", "What I do, and the results"),
        ("money", "Most dollars for one trade, e.g. /money 500"),
        ("least", "Call from so many percent, e.g. /least 0.5"),
        ("use", "Only some exchanges, e.g. /use kucoin gate"), ("off", "No new calls"), ("on", "Start again"),
        ("reset", "New practice account"), ("help", "All commands")]


def main():
    any_window()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    port = only_one(47655, who="arbitrage finder")       # held until the program ends
    stay_awake()
    token, tg = secret(TOKEN_FILE, "MEMEBOT_ARBITRAGE_TOKEN"), None
    if token and token in (secret("telegram_token.txt", "MEMEBOT_TELEGRAM_TOKEN"),
                           secret("dipcaller_token.txt", "MEMEBOT_DIPCALLER_TOKEN"),
                           secret("trader_token.txt", "MEMEBOT_TRADER_TOKEN")):
        log.error("%s has the token of another bot. Telegram lets only one program read a bot's messages, so make a "
                  "new bot with @BotFather (/newbot) and put its token there. Messages are printed here for now.",
                  TOKEN_FILE)
    elif token:
        tg = Telegram(token, os.getenv("MEMEBOT_ARBITRAGE_CHAT_ID"), claim_file="arbitrage_chat.txt")
        tg.help, tg.menu, tg.name = HELP, MENU, "the arbitrage finder"
    finder = Finder(send=tg.send if tg else lambda text: print("\n" + plain(text) + "\n", flush=True))
    if tg:
        for name, do in finder.commands().items():
            tg.command(name)(do)
        if tg.start() and not tg.chat_id:
            log.info("Open your new bot in Telegram and send /start to link it.")
    else:
        log.info("No Telegram bot for the arbitrage finder (%s), so messages are printed here.", TOKEN_FILE)
    log.info("arbitrage finder running (alerts and practice money only, it never trades). Ctrl+C to stop.")
    stop = threading.Event()
    try:
        finder.run(stop)
    except KeyboardInterrupt:
        stop.set()
        if tg:
            tg.stop()
    port.close()


if __name__ == "__main__":
    main()
