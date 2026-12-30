"""Crash trader: buys and sells big coins all by itself: quick crashes, crash calls, good dips and trends. A program of
its own, with a Telegram bot and a wallet of its own. It uses practice money until you switch it to real money in
Telegram (/live).

    python -m memebot.trader            Windows: start_trader.bat

What it buys, when, and with how much of the money is in parts.py. How it swaps:

1. Jupiter gives a price. It buys only if that is at most 1% above the exchange price (for a quick crash: of the
   call), asks again for a while (a quick crash: 10 minutes), and then leaves it.
2. Practice money: that price counts. Real money: the ready swap is signed here on the PC, and Jupiter sends it.
3. BEFORE a real swap is sent, its name on the blockchain is written to trader.json. If the answer gets lost (no
   internet, a power cut), the name is looked up first: done, failed, or too late to be done. Only then it tries again.
   So it doesn't buy twice, and doesn't forget a coin.
4. It never uses more than your limit, and stops buying when a quarter of that is lost.

No command can send money out of the wallet: it only swaps dollars (USDC) into nine big coins and back.
"""
from __future__ import annotations

import json
import logging
import math
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .crash import RULE as BIG
from .crash import START_USD, USDC
from .gooddip import RULE as DIP
from .gooddip import clock, usd
from .jupiter import NODES, NOT_SENT, Jupiter, SwapError, Wallet
from .parts import NEVER, PARTS, WALLET, Plan, coin, part
from .quick import COINS, RULE, names
from .solkeys import load_keypair
from .telegram import Telegram, any_window, esc, plain, swap_link
from .trend import pct

log = logging.getLogger("trader")

STATE_FILE, KEY_FILE, TOKEN_FILE = "trader.json", "trader_wallet_key.txt", "trader_token.txt"
WEEK = 7 * 86400


@dataclass(frozen=True)
class Safety:
    least: float = 20.0             # dollars of real money it needs at least
    whole: float = 50.0             # the same for the whole plan: with less, the trend part's purchases get too small
    smallest: float = 4.0           # dollars per purchase: below that the network fees eat too much
    sol: float = 0.02               # SOL the wallet needs for fees before real money can be switched on
    floor: int = 10_000_000         # billionths of a SOL: with less, Jupiter takes no swap from the wallet, so coins
                                    # couldn't be sold any more. That is why the next three exist
    deposit: int = 2_750_000        # it buys only with this much more. A new coin costs the network's deposit, once
    share: int = 16                 # one swap may pay at most 1/16 of the SOL above the floor to the network
    keep: int = 20_000_000          # this much is never sold, not even of the SOL it bought
    slippage: tuple = (100, 100, 200, 300, 500)     # hundredths of a percent, after 0, 1, 2 ... failed swaps
    fee: tuple = (0.001, 0.012)     # part of a swap's value it may pay to the network for being quick: at first (some
                                    # seconds don't matter), and after some failed swaps
    calm: tuple = (0.0005, 0.005)   # the same for good dips and the trend part, which don't hurry
    broken: float = 0.10            # so much cheaper on Solana than on the exchange: the coin itself is broken there
    fair: tuple = (0.03, 0.10)      # sell at most this far below the exchange price: at first, and after a while
    patience: int = 300             # seconds until the second one
    again: int = 12                 # seconds between two tries,
    slower: int = 90                # and for the purchases that don't hurry
    stop: float = 0.25              # this part of the limit lost since the best moment: no more purchases
    test: float = 2.0               # dollars of a test swap


SAFE = Safety()


class Trader(Plan):
    """Hears from Plan what to buy and to sell, and swaps every few seconds while there is something to swap. A lot is
    what one part of the plan holds of a coin; one that was called with real money stays real until it's sold."""
    NAME, KEEP = "status", ("on", "live", "limit", "address", "mark", "peak", "minute", "last", "usd0", "cash", "lots",
                            "past", "week", "whole", "big", "day", "above", "heard")

    def __init__(self, send=print, path: str | None = STATE_FILE, api=None, swaps=None, opener=None):
        self.opener, self.wallet = opener or open_wallet, None
        self.usdc, self.sol = 0.0, 0                     # in the wallet, as last seen: dollars, billionths of a SOL
        self.warned = 0.0
        self.old = False                                 # its file is from the time when it knew only quick crashes
        existed = bool(path) and Path(path).exists()
        super().__init__(send, path, api, swaps or Jupiter())
        self.damaged = existed and not Path(path).exists()

    def new_account(self, usd_: float):
        super().new_account(usd_)
        self.live, self.limit = False, 0.0               # real money, and how much of it at most
        self.address = ""                                # the wallet it was switched on for
        self.mark, self.peak = 0, 0.0                    # the safety stop: finished trades count from here on, and
                                                         # the most they had made, with the coins it held
        self.week: dict = {}                             # since the last weekly message, see watched()

    def read(self, x: dict):
        super().read(x)
        self.live, self.limit, self.address, self.mark = (bool(x["live"]), float(x["limit"]), str(x["address"]),
                                                          int(x["mark"]))
        self.week = dict(x.get("week") or {})            # files from before December 25, 2026 don't have it,
        self.old = "whole" not in x                      # and before December 28 there were only quick crashes
        self.peak = float(x.get("peak", 0.0))
        if self.old:
            self.whole = not self.live                   # real money needs a new yes for the new parts

    def save(self):
        """Safe against a power cut: the new file is on the disk before it takes the place of the old one."""
        if not self.path:
            return
        with open(self.path + ".tmp", "w", encoding="utf-8") as f:
            f.write(json.dumps({k: getattr(self, k) for k in self.KEEP}))
            f.flush()
            os.fsync(f.fileno())
        for k in range(6):
            try:
                return os.replace(self.path + ".tmp", self.path)
            except PermissionError:                      # Windows: a virus scanner is reading it
                if k == 5:
                    raise
                time.sleep(0.1 * 2 ** k)

    # ---------- the parts of QuickCrashes that work differently here ----------
    def call(self, new: dict) -> str:
        return ""                                        # messages come with the swaps

    def deeper(self, more: dict) -> str:
        return ""

    def sell(self, now: float) -> str:
        return ""                                        # see trade()

    def buy(self, now: float):
        pass

    def worth(self) -> float:
        """The practice account, its coins at the newest exchange prices."""
        return self.cash + sum(self.value(k, x) for k, x in self.lots.items() if not x.get("live"))

    # ---------- the weekly sign of life ----------
    def check(self, now: float | None = None) -> bool:
        now = now or time.time()
        before = self.checked or max(self.minute.values(), default=int(now // 60) - 2)
        done = super().check(now)
        if done:
            self.watched(before)
        return done

    def watched(self, before: int):
        """Calls are rare. So it keeps for a weekly message since when it counts, how many minutes it has looked at,
        and how close the coins came to a quick crash."""
        with self.lock:
            w = self.week
            w["minutes"] = w.get("minutes", 0) + min(self.checked - before, RULE.too_late)
            w.setdefault("t", (self.checked + 1 - w["minutes"]) * 60)
            for c in COINS:
                if (q := self.depth(c, self.checked)) and q[0] > w.get("deep", 0.0):
                    w |= dict(deep=q[0], coin=c, at=(self.checked + 1) * 60, fell=math.exp(-q[0] * q[2]) - 1,
                              needs=math.exp(-RULE.steps[0] * q[2]) - 1)

    def weekly(self, now: float) -> str:
        w, hours = self.week, (now - self.week["t"]) / 3600
        done, away = [p for p in self.past if p.get("end", p["t"]) >= w["t"]], hours - w["minutes"] / 60
        out = ["👋 <b>The crash trader is running.</b> I tell you once a week, as there can be weeks without a call."]
        out += [self.line(p) for p in done[-8:]]
        if not done and "coin" in w:
            out.append(f"No call since the last time. The closest was {w['coin']} on {clock(w['at'])}: {w['fell']:.1%} "
                       f"within an hour. A quick crash needs about {w['needs']:.0%}, and Bitcoin has to fall with it.")
        if self.whole:
            out += self.others()
        if away >= 2:
            out.append(f"😴 For {away:.0f} of {hours:.0f} hours I didn't look: the PC was off or asleep, the internet "
                       "was gone, or I was switched off. I miss a crash at such a time.")
        return "\n".join(out + [self.results(self.live), "If this message stops coming, I'm not running any more."])

    # ---------- swapping ----------
    def run(self, stop: threading.Event):
        threading.Thread(target=self.slow, args=(stop,), daemon=True).start()
        again = hour = 0.0
        while not stop.wait(2):
            now = time.time()
            if self.on and now % 60 >= 2 and now >= again:
                try:
                    self.check(now)
                except Exception as e:
                    if not self.problem:
                        log.warning("no prices: %s: %s, trying again", type(e).__name__, e)
                    self.problem, again = f"{type(e).__name__}: {e}", now + 20
            try:
                self.trade(time.time())
                if now >= hour:
                    hour = now + 3600
                    self.look_around(now)
            except Exception:
                log.exception("trading")

    def trade(self, now: float):
        """Everything that needs a swap now, up to four at the same time: in a crash every minute counts."""
        with self.lock:
            for x in self.lots.values():
                x.setdefault("live", self.live)
            texts = [self.keep(now)]
            busy = any(part(x) == "trend" and (x["todo"] or x.get("swap") or x["due"] <= now)
                       for x in self.lots.values())
            if self.moves and (not busy or now - self.moves[0][0] > 600):
                texts.append(self.trend_text())
            jobs = [(k, x) for k, x in self.lots.items() if now >= x.get("again", 0) and self.ready(x, now)]
        for text in filter(None, texts):
            self.send(text)
        if not jobs:
            return
        try:
            px = {c: p[0] for c, p in self.api.prices(tries=1).items() if c in self.coins}
            self.now |= px
        except ConnectionError:                          # then without comparing with the exchange
            px = {}
        # First find out what became of the swaps without a clear answer, so that it knows how much money is there.
        # Every lot gets one step only
        jobs.sort(key=self.first_of_all)
        unclear, others = [j for j in jobs if j[1].get("swap")], [j for j in jobs if not j[1].get("swap")]
        self.steps(unclear, now, px)
        self.steps(others, now, px)

    def steps(self, jobs: list, now: float, px: dict):
        closed = ""
        if any(x["live"] and not x.get("swap") for _, x in jobs):
            try:
                self.look()
            except SwapError as e:
                closed = str(e)
        with self.lock:
            dollars = self.split([(k, x) for k, x in jobs if x.get("todo") and not x.get("swap")],
                                 self.spare() // SAFE.deposit)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda j: self.step(*j, now, dollars.get(j[0], 0.0), px.get(coin(*j)), closed), jobs))

    def first_of_all(self, job: tuple) -> tuple:
        """What to swap first: the quick crashes, the biggest falls before the others, and then the other parts."""
        k, x = job
        return list(PARTS).index(part(x)), self.now.get(k, 0.0) / math.exp(x["high"]) if part(x) == "quick" else 0.0

    def spare(self) -> int:
        """The SOL it can spend on network fees, in billionths: what is above the floor once the SOL it bought is
        sold. Of that at least `keep` stays."""
        with self.lock:
            held = sum(x["tokens"] for k, x in self.lots.items() if x.get("live") and coin(k, x) == "SOL")
        return (max(self.sol - held, SAFE.keep) if held else self.sol) - SAFE.floor

    def step(self, k: str, x: dict, now: float, dollars: float, px: float | None, closed: str):
        """The next step of one lot. px: its exchange price of this moment. closed: why the wallet can't be read."""
        if self.lots.get(k) is not x:                    # sold or forgotten a moment ago
            return
        try:
            if x.get("swap"):
                self.look_up(k, x, now)
            elif now >= x["due"]:
                self.sell_lot(k, x, now, px)
            else:
                self.buy_lot(k, x, now, dollars, px, closed)
        except Exception as e:
            why, c = str(e) if isinstance(e, SwapError) else type(e).__name__, coin(k, x)
            if not isinstance(e, SwapError):
                log.exception("%s", k)
            log.info("%s: not yet, %s", k, why)
            with self.lock:
                calm = part(x) in ("dip", "trend") and now < x["due"] and not x.get("swap")
                x["why"], x["again"] = why, now + (SAFE.slower if calm else SAFE.again)
                since = x["swap"]["t"] if x.get("swap") else x["due"]
                tell = now - since > 120 and now >= x.get("told", 0) + 1800
                if tell:
                    x["told"] = now
            if tell:
                what = "I have to find out what became of a swap of" if x.get("swap") else "I cannot sell"
                self.send(f"⚠️ <b>{what} {c}</b>: {esc(why)}. I keep trying."
                          + (f"\nBy hand: {swap_link(WALLET[c][0], USDC)}" if x["live"] else ""))

    def buy_lot(self, k: str, x: dict, now: float, dollars: float, px: float | None, closed: str):
        quick, (mint, digits) = part(x) == "quick", WALLET[coin(k, x)]
        if now > x["until"]:
            return self.give_up(k, x)
        if x["live"] and closed:
            raise SwapError(closed)
        if x["live"] and self.spare() < SAFE.deposit:
            raise SwapError(f"only {self.sol / 1e9:.4f} SOL are left in the wallet for the network fees, please send "
                            "0.05 SOL to it")
        if x.get("test"):
            dollars = SAFE.test
        elif dollars < SAFE.smallest:
            raise SwapError(f"only ${dollars:.2f} are free for it" + (" in the wallet" if x["live"] else "")
                            + (", and the network fees would eat the gain" if dollars >= 1 else
                               "" if quick else ", the rest is in use"))
        q = self.order(x, USDC, mint, int(dollars * 1e6), dollars)
        price, market = dollars / (int(q["outAmount"]) / 10 ** digits), px or self.now.get(coin(k, x), 0.0)
        if price > (x["limit"] if quick else market * (1 + RULE.above)):
            raise SwapError("on Solana it stayed more than 1% above the "
                            + ("price of the call" if quick else "exchange price"))
        if price < market * (1 - SAFE.broken):
            raise SwapError("on Solana it costs much less than on the exchange, so something is wrong with it there")
        self.swap(k, x, now, q, "buy", x["todo"])

    def give_up(self, k: str, x: dict):
        """It's too late to buy this."""
        with self.lock:
            x |= dict(todo=0, later=0, why=x.get("why") or "there was no time")
            if part(x) in ("crash", "dip") and not x["usd"]:
                self.past.append(dict(t=x["t"], part=part(x), coin=x["coin"], live=x["live"], missed="price",
                                      why=x["why"]))
            self.tidy()
            self.save()
        if part(x) == "trend" and not x["live"]:         # it looks again tomorrow
            return
        what = "🧪 <b>Test failed</b>" if x.get("test") else f"⚪ I didn't buy {'more ' if x['usd'] else ''}{coin(k, x)}"
        self.send(f"{what}{OF[part(x)]}: {esc(x['why'])}.")

    def sell_lot(self, k: str, x: dict, now: float, px: float | None):
        c = coin(k, x)
        mint, digits = WALLET[c]
        amount = x.get("less") or x["tokens"]            # the trend part often sells only some of it
        if x["live"] and amount:
            try:
                have = self.need_wallet().sol() - SAFE.keep if c == "SOL" else self.need_wallet().coin(mint)
            except SwapError:                            # no answer: Jupiter will say if it isn't there
                have = amount - (SAFE.keep - SAFE.floor if c == "SOL" else 0)
            if have < amount / 2:
                x["empty"] = x.get("empty", 0) + 1
                if x["empty"] < 6:                       # don't believe one node at once
                    raise SwapError(f"the wallet shows less {c} than I bought")
                amount = 0
            amount = min(amount, have)
        if not amount:
            with self.lock:
                if x["tokens"] or part(x) == "quick":
                    self.past.append(dict(t=x["t"], part=part(x), coin=c, live=x["live"],
                                          missed="gone" if x["tokens"] else "price", why=x.get("why", "")))
                self.lots.pop(k, None)
                self.save()
            if x["tokens"]:
                self.send(f"❔ The {c} I bought isn't in the wallet any more. Did you sell it? I forget about it now.")
            return
        q = self.order(x, mint, USDC, amount, x["usd"] * amount / x["tokens"])
        fair = amount / 10 ** digits * px if px else 0.0
        if int(q["outAmount"]) / 1e6 < fair * (1 - SAFE.fair[now - x["due"] > SAFE.patience]) and not x.get("any"):
            raise SwapError("on Solana I'd get much less for it than its exchange price")
        self.swap(k, x, now, q, "sell")

    def order(self, x: dict, give: str, get: str, amount: int, dollars: float) -> dict:
        """Jupiter's price, for real money with the ready swap."""
        if not x["live"]:
            return self.swaps.order(give, get, amount)
        n, sol, hurry = x.get("fails", 0), self.now.get("SOL") or 100.0, part(x) in ("quick", "crash")
        slippage = SAFE.slippage[min(n, len(SAFE.slippage) - 1)] if get == USDC else SAFE.slippage[0]
        first, most = SAFE.fee if hurry else SAFE.calm
        fee = min(2e7, max(3e5 if hurry else 1e5, min(first * 2 ** n, most) * dollars / sol * 1e9))
        fee = max(1e4, min(fee, self.spare() / SAFE.share))
        return self.swaps.order(give, get, amount, self.need_wallet().address, slippage, int(fee))

    def swap(self, k: str, x: dict, now: float, q: dict, side: str, n: int = 0):
        """Do it. The name of a real swap is saved first, so that it can be looked up whatever happens then."""
        give, get = int(q["inAmount"]), int(q["outAmount"])
        if not x["live"]:
            return self.book(k, x, now, side, n, give, get, 0.0)
        signed, name = self.need_wallet().sign(q["transaction"])
        fee = sum(int(q.get(f) or 0) for f in ("signatureFeeLamports", "prioritizationFeeLamports"))
        with self.lock:
            x["swap"] = dict(side=side, n=n, name=name, last=int(q["lastValidBlockHeight"]), t=now, give=give, get=get,
                             fee=fee / 1e9 * (self.now.get("SOL") or 100.0))
            x["again"] = now + 3
            self.save()
        log.info("%s %s: sending %s", side, k, name)
        r = self.swaps.execute(signed, q["requestId"])
        got = int(r.get("totalOutputAmount") or 0)
        if r.get("status") == "Success" and got > 0:
            self.book(k, x, now, side, n, give, got, x["swap"]["fee"])
        elif r.get("code") in NOT_SENT and not r.get("signature"):
            self.undo(k, x, now, NOT_SENT[r["code"]])
        else:                                            # look_up() finds out
            log.warning("%s %s: no clear answer: %s", side, k, {f: r.get(f) for f in ("status", "code", "error")})

    def look_up(self, k: str, x: dict, now: float):
        """What became of a swap without a clear answer."""
        w, wallet = x["swap"], self.need_wallet()
        fate = wallet.fate(w["name"], w["last"], now - w["t"] > 3600)
        if fate == "done":
            try:
                got = wallet.change(w["name"], USDC if w["side"] == "sell" else WALLET[coin(k, x)][0])
            except SwapError:
                if now - w["t"] < 300:
                    raise
                got = 0
            self.book(k, x, now, w["side"], w["n"], w["give"], got if got > 0 else w["get"], w["fee"])
        elif fate == "failed":
            x["fee"] = x.get("fee", 0.0) + w["fee"]      # this one was done, but brought nothing
            self.undo(k, x, now, "the price moved too fast")
        elif fate == "gone" and w.get("gone"):           # twice, to be sure
            self.undo(k, x, now, "the network didn't take the swap in time")
        else:                                            # it may still be done
            w["gone"], x["again"] = fate == "gone", now + (6 if fate else 3)

    def undo(self, k: str, x: dict, now: float, why: str):
        """A swap that surely wasn't done. The next try gets a fresh price."""
        log.info("%s: the swap wasn't done, %s", k, why)
        with self.lock:
            x |= dict(swap=None, fails=x.get("fails", 0) + 1, why=why, again=now + 4)
            self.save()

    def book(self, k: str, x: dict, now: float, side: str, n: int, gave: int, got: int, fee: float):
        """A swap that was done: what it cost and brought, both in the smallest unit of the coin."""
        c = coin(k, x)
        with self.lock:
            if self.lots.get(k) is not x:                # practice money: /reset came in between
                return
            x |= dict(swap=None, fails=0, again=0, fee=x.get("fee", 0.0) + fee)
            if x["live"] and (side, c) == ("sell", "SOL"):
                self.sol -= gave                         # spare() must not count it any more. Too low does no harm
            if side == "buy":
                x |= dict(usd=x["usd"] + gave / 1e6, tokens=x["tokens"] + got, parts=x["parts"] + n,
                          todo=max(0, x["todo"] - n))
                self.cash -= 0 if x["live"] else gave / 1e6
                text = self.bought(k, x, n, gave / 1e6, gave / 1e6 / (got / 10 ** WALLET[c][1]))
            else:
                self.cash += 0 if x["live"] else got / 1e6
                if x.get("less"):
                    text = self.less(x, gave, got / 1e6)
                else:
                    del self.lots[k]
                    text = self.sold(k, x, now, got / 1e6, got / 1e6 * max(1.0, x["tokens"] / gave))
            self.save()
        if text:
            log.info("%s", plain(text).split("\n")[0])
            self.send(text)

    # ---------- messages ----------
    def bought(self, k: str, x: dict, n: int, dollars: float, price: float) -> str:
        c, what = coin(k, x), f"for ${dollars:,.2f}</b> ({kind(x['live'])})\nAt {usd(price)}"
        if x.get("test"):
            x["due"] = 0                                 # sell it right away
            return f"🧪 Test: bought SOL for ${dollars:.2f} at {usd(price)}. Now I sell it again."
        if part(x) == "trend":
            x |= dict(buy=0.0, paid=x["paid"] + dollars)
            self.moves.append((time.time(), x["live"], f"bought {c} for ${dollars:,.2f}"))
            return ""
        if part(x) == "dip":
            return (f"🟢 <b>Good dip: bought {c} {what}. {x['fell'][0]} of {x['fell'][1]} strongly rising coins fell "
                    f"hard together, and {c} is one of the strong ones.\nI sell it on {clock(x['due'])} (3 days).")
        if part(x) == "crash":
            first, x["half"] = x["parts"] == n, dollars / n
            return (f"💥 <b>Crash call: bought {'' if first else 'more '}{c} {what}. Bitcoin, ETH and SOL crashed "
                    "together (" + ", ".join(f"{f:+.1%}" for f in x["fell"]) + ").\n"
                    + (f"The other half follows on {clock(x['later'])}. " if x["later"] else "")
                    + f"I sell all of it on {clock(x['due'])}.")
        s, end, more = x["steps"], x["t"] + RULE.more * 60, ""
        if s < len(RULE.steps) and self.used() < RULE.parts and self.used(k) < RULE.most:
            more = (f" If it falls below {usd(math.exp(x['high'] - RULE.steps[s] * x['usual']))} until "
                    f"{clock(end)}, I buy more, but not if it falls alone.")
        first = x["parts"] == n
        return (f"{'⚡' if first else '⚡⚡'} <b>{'Bought' if first else 'It fell further: bought more'} {c} {what}, "
                f"{1 - price / math.exp(x['high']):.1%} below its high of the last hour.{more}\n"
                f"I sell all of it on {clock(x['due'])}.")

    def less(self, x: dict, gave: int, back: float) -> str:
        """The trend part sold some of a coin."""
        cost = x["usd"] * min(1.0, gave / x["tokens"])
        x |= dict(usd=x["usd"] - cost, tokens=max(0, x["tokens"] - gave), won=x["won"] + back - cost, less=0, due=NEVER)
        self.moves.append((time.time(), x["live"], f"sold {x['coin']} for ${back:,.2f}"))
        return ""

    def sold(self, k: str, x: dict, now: float, back: float, whole: float) -> str:
        """back: dollars. whole: the same with a part it didn't sell (SOL for the fees, or what you sold by hand)."""
        if x.get("test"):
            return (f"🧪 <b>Test passed.</b> ${x['usd']:.2f} became SOL and came back as ${back:.2f}. Swaps with "
                    "real money work.")
        c, spent = coin(k, x), x.get("paid") or x["usd"]
        gain = whole - x["usd"] - x["fee"] + x.get("won", 0.0)
        self.past.append(dict(t=x["t"], end=now, part=part(x), coin=c, live=x["live"], parts=x["parts"], usd=spent,
                              gain=gain, result=gain / spent))
        if part(x) == "trend":
            self.moves.append((time.time(), x["live"], f"sold {'all ' if x['parts'] > 1 else ''}{c} for ${back:,.2f} "
                                                       f"({dollars_(gain)} since {clock(x['t'])})"))
            return self.stop_text() if x["live"] else ""
        text = (f"{'✅' if gain > 0 else '❌'} <b>Sold {c}{OF[part(x)]} for ${back:,.2f}: {pct(gain / spent)} "
                f"({dollars_(gain)})</b> ({kind(x['live'])}, after costs)\n{self.results(x['live'])}")
        return text + (self.stop_text(True) if x["live"] else "")

    def trend_text(self) -> str:
        """One message about everything the trend part did today."""
        out = [f"📈 <b>Trend: {', '.join(q)}</b> ({kind(live)})\n{self.holds(live)} I look at it once a day."
               for live in (False, True) if (q := sorted(text for _, real, text in self.moves if real == live))]
        self.moves = []
        return "\n\n".join(out)

    def holds(self, live: bool) -> str:
        """What the trend part holds, in a sentence or two."""
        mine = {k: x for k, x in self.lots.items() if part(x) == "trend" and x.get("live") == live}
        total, out = self.money(live)[0] or 1.0, []
        if q := [f"{x['coin']} {self.value(k, x) / total:.0%}" for k, x in mine.items() if x["tokens"]]:
            out.append(f"It holds {', '.join(q)} of the money.")
        if q := [x for x in mine.values() if x["todo"]]:
            out.append(f"It still wants to buy {names(x['coin'] for x in q)} ({q[0]['why'] or 'just started'}).")
        if out:
            return " ".join(out)
        if self.above is None:
            return "It looks at the prices for the first time in a few minutes."
        return "All in dollars" + (", because the whole market is falling." if self.above < 0 else " now.")

    def stop_text(self, after: bool = False) -> str:
        """The safety stop: too much real money lost since the best moment, so buy nothing any more."""
        if not self.on or self.fall() < SAFE.stop * self.limit:
            return ""
        lost = self.fall()
        self.halt("the safety stop came first")
        return ("\n\n" if after else "") + (
            f"🛑 <b>Safety stop.</b> {dollars_(-lost)} since the best moment, a quarter of the limit. In the tests it "
            "was never more than 15%, so I don't buy any more. What I hold is still sold on time. Please look at it "
            "before you send /on.")

    def halt(self, why: str):
        """Buy nothing any more, also not what was called just now."""
        self.on = False
        self.drop([x for x in self.lots.values()], why)

    def drop(self, lots: list, why: str):
        for x in lots:
            if x.get("todo") or x.get("later"):
                x |= dict(todo=0, later=0, why=why)
        self.tidy()

    def fall(self) -> float:
        """How many dollars of real money are lost since the best moment. What the dips and the trend part hold counts
        with its price of now; a quick crash or crash call counts when it is sold."""
        if any(x.get("live") and x["tokens"] and coin(k, x) not in self.now for k, x in self.lots.items()):
            return 0.0                                   # just started, no prices yet
        made = sum(p["gain"] for p in self.past[self.mark:] if p.get("live") and "gain" in p) + self.held_gain(True)
        self.peak = max(self.peak, made)
        return self.peak - made

    def held_gain(self, live: bool, kinds: tuple = ("dip", "trend")) -> float:
        return sum(self.value(k, x) - x["usd"] - x.get("fee", 0.0) + x.get("won", 0.0) for k, x in self.lots.items()
                   if x.get("live") == live and part(x) in kinds)

    def results(self, live: bool) -> str:
        q = [p for p in self.past if "gain" in p and p["live"] == live]
        calls, open_ = [p for p in q if part(p) != "trend"], self.held_gain(live, ("trend",))
        won = f"{sum(p['gain'] > 0 for p in calls)} of {len(calls)} calls won" if calls else "no finished call yet"
        trend = open_ + sum(p["gain"] for p in q if part(p) == "trend")
        won += f", trend part {dollars_(trend)}" if trend else ""
        if live:
            return f"Real money: {dollars_(sum(p['gain'] for p in q) + open_)} so far, {won}."
        v = self.worth()
        return f"Practice account: ${v:,.2f} ({pct(v / self.usd0 - 1)}), started with ${self.usd0:,.0f}, {won}."

    # ---------- the wallet ----------
    def need_wallet(self, new: bool = False) -> Wallet:
        """The wallet with its key. new: read the file again, there may be the key of another wallet in it now."""
        with self.lock:
            held = any(x.get("live") and (x["tokens"] or x.get("swap")) for x in self.lots.values())
            if new and not held:
                self.wallet = None
            wallet = self.wallet = self.wallet or self.opener()
            if self.address and wallet.address != self.address and (held or self.live and not new):
                self.wallet = None
                raise SwapError(f"the key in {KEY_FILE} belongs to another wallet than the one "
                                + ("with the coins I hold" if held else "you switched on. If that's what you want, "
                                   "send /live with the amount again"))
        return wallet

    def look(self, new: bool = False) -> str:
        """Read what is in the wallet. Answers with a line about it."""
        w = self.need_wallet(new)
        self.usdc, self.sol = w.coin(USDC) / 1e6, w.sol()
        return f"👛 Wallet <code>{w.address}</code>: ${self.usdc:,.2f} in USDC and {self.sol / 1e9:.4f} SOL."

    def missing(self, dollars: float) -> str:
        """What the wallet lacks for swaps with real money."""
        if self.sol < SAFE.sol * 1e9:
            return f"⚠️ Send at least {SAFE.sol} SOL to it for the network fees, better 0.05. Then try again."
        if self.usdc < dollars:
            return f"⚠️ Send dollars (USDC, on the Solana network) to it, at least ${dollars:.0f}. Then try again."
        return ""

    # ---------- Telegram ----------
    def commands(self) -> dict:
        def careful(do):
            def answer(arg: str = ""):
                try:
                    return do(arg.lower().replace("$", "").replace(",", "").split())
                except SwapError as e:
                    return f"⚠️ That doesn't work now: {esc(e)}."
                except ConnectionError:
                    return "⚠️ That doesn't work now: the exchange doesn't answer. Please try again in a minute."
            return answer
        return {k: careful(do) for k, do in dict(
            status=lambda a: self.status(), plan=self.plan, live=self.go_live, practice=self.go_practice,
            test=self.test, on=self.turn_on, off=self.turn_off, sell=self.sell_all, reset=self.reset,
            help=lambda a: HELP, start=lambda a: HELP).items()}

    def status(self) -> str:
        real = [x for x in self.lots.values() if x.get("live")]
        out = [f"🤖 <b>Crash trader</b> {'▶️ on' if self.on else '⏸ off, buys nothing'}, "
               + (f"🔴 <b>REAL MONEY</b>, at most ${self.limit:,.0f}" if self.live else "practice money")
               + ("" if self.whole else ", only quick crashes (/plan)")]
        if self.live or real:
            try:
                out.append(self.look())
            except SwapError as e:
                out.append(f"⚠️ Wallet: {esc(e)}.")
        with self.lock:
            out += self.near() if self.on else ["Start with /on."]
            out += self.others() if self.whole else []
            for k, x in self.lots.items():
                if part(x) == "trend":
                    continue
                state = f"bought for ${x['usd']:,.2f}, now worth ${self.value(k, x):,.2f}" if x["usd"] else "not bought"
                state += f", still buying ({x.get('why') or 'just started'})" if x.get("todo") else ""
                out.append(f"{PARTS[part(x)][0]} {coin(k, x)}, called {clock(x['t'])}: {esc(state)} "
                           f"({kind(x.get('live', self.live))})."
                           + (f" Sale on {clock(x['due'])}." if x["usd"] and x["due"] else ""))
            out += ["", self.results(False)] + ([self.results(True)] if self.live or self.address else [])
            out += [f"• {self.line(p)}" for p in self.past[-6:]]
        return "\n".join(out) + "\n\n/help shows the commands."

    def others(self) -> list:
        """What the parts do that need a rising market."""
        if self.problem or not self.checked:
            return []
        above = self.market((self.checked + 1) * 60)
        if above < 0:
            out = [f"🌧 The whole market is falling, Bitcoin is {-above:.0%} below its average price of 200 days. So "
                   "crash calls, good dips and the trend part buy nothing now."]
        else:
            out = [f"🌤 The whole market is rising, Bitcoin is {above:.0%} above its average price of 200 days."]
            try:
                out.append(f"💥 Crash meter: {max(0.0, self.score(self.checked)[0]):.0%}, a crash call comes at 100%.")
            except (KeyError, ValueError):               # not all prices are there yet
                pass
            if self.dips.seen:
                rising, dipped = self.dips.seen
                out.append(f"🟢 Good dips: {dipped} of {rising} strongly rising coins fell hard. A call needs a third "
                           f"of them, and at least {DIP.least}.")
        if above >= 0 or any(part(x) == "trend" and x["tokens"] for x in self.lots.values()):
            out.append("📈 Trend: " + self.holds(self.live))
        return out

    def line(self, p: dict) -> str:
        """A finished call in one line."""
        return f"{PARTS[part(p)][0]} {clock(p['t'])} {p['coin']}: {esc(self.result(p))}"

    @staticmethod
    def result(p: dict) -> str:
        """What became of a finished call, in a few words."""
        if "gain" in p:
            return f"{pct(p['result'])} ({dollars_(p['gain'])}{', real money' if p['live'] else ''})"
        return {"off": "missed, the program was off", "money": "not bought, all the money was in use",
                "gone": "it wasn't in the wallet any more"}.get(p["missed"], f"not bought, {p.get('why')}")

    def plan(self, a: list):
        """/plan: the four parts, all of them or only the quick crashes."""
        held = [x["coin"] for x in self.lots.values() if part(x) == "trend" and x.get("live") and x["tokens"]]
        if a and a[0] == "on" and not self.whole:
            if self.live and self.limit < SAFE.whole:
                return (f"⚠️ The whole plan needs at least ${SAFE.whole:.0f}, or its purchases get too small. Send "
                        f"/live {SAFE.whole:.0f} (or more) first.")
            if self.live and "yes" not in a:
                return (f"🧩 <b>The whole plan with real money, up to ${self.limit:,.0f}?</b>\n{RISKS}",
                        [[("🔴 Yes, the whole plan", "/plan on yes")]])
            with self.lock:
                self.choose(True)
                self.save()
            return f"🧩 All four parts are on, with {kind(self.live)}. /status shows what they do."
        if a and a[0] == "off" and self.whole:
            if held and "yes" not in a:
                return (f"⚡ <b>Only quick crashes from now on?</b>\nThen I sell {names(held)} of the trend part (real "
                        "money) now.", [[("Yes, sell and change", "/plan off yes")]])
            with self.lock:
                sold = self.choose(False)
                self.save()
            return "⚡ Only quick crashes from now on." + (f" I sell {names(sold)} of the trend part." if sold else "")
        button = ("⚡ Only quick crashes", "/plan off") if self.whole else ("🧩 All four parts", "/plan on")
        now = "🧩 <b>All four parts are on</b>" if self.whole else "⚡ <b>Only quick crashes are on</b>"
        return f"{PLAN}\n\n{now} ({kind(self.live)}).", [[button]]

    def choose(self, whole: bool) -> list:
        """All four parts, or only the quick crashes: then the trend part is sold. Which coins that is about."""
        if whole and not self.whole:
            self.big["looked"] = self.checked            # don't look back at the time before
        self.whole, self.day = whole, 0
        if whole:
            return []
        self.big["due"] = 0.0
        self.drop([x for x in self.lots.values() if part(x) != "quick"], "you chose only quick crashes")
        return self.end_trend(self.live)

    def go_live(self, a: list):
        try:
            money = float(a[0]) if a else 0.0
        except ValueError:
            money = 0.0
        if not SAFE.least <= money <= 1e6:
            return LIVE
        line, whole = self.look(True), "plan" in a[1:]
        if lack := self.missing(SAFE.least):
            return f"{line}\n{lack}"
        use = min(money, self.usdc)
        sizes = [f"${d:,.2f}" for _, n in RULE.sizes[::-1] if (d := use * n / RULE.parts) >= SAFE.smallest]
        if "yes" not in a[1:] and not whole:
            return (f"🔴 <b>Switch to real money?</b>\n{line}\nI use at most <b>${money:,.0f}</b> of it. Two ways:\n\n"
                    f"⚡ <b>Only quick crashes</b>, with {names(sizes)} for one purchase: the bigger the fall, the "
                    f"more. {RISK}\n\n"
                    f"🧩 <b>The whole plan</b> (/plan explains it). {RISKS}",
                    [[(f"🔴 Only quick crashes, up to ${money:,.0f}", f"/live {money:g} yes")]]
                    + [[(f"🔴 The whole plan, up to ${money:,.0f}", f"/live {money:g} plan")]] * (use >= SAFE.whole))
        if whole and use < SAFE.whole:
            return f"{line}\n⚠️ The whole plan needs at least ${SAFE.whole:.0f}, or its purchases get too small."
        with self.lock:
            if not self.live:
                self.end_trend(False)                    # the practice account waits in dollars meanwhile
            self.live, self.limit, self.address = True, money, self.wallet.address
            sold = self.choose(whole)
            self.turn_on([])
        return (f"🔴 <b>REAL MONEY is on</b>, at most ${money:,.0f}, "
                + ("for the whole plan. If BTC, ETH or SOL rise now, the trend part buys in a few minutes" if whole else
                   "only for quick crashes" + (f". I sell {names(sold)} of the trend part" if sold else ""))
                + ".\n/test swaps $2 into SOL and back, to see that everything works.\n/practice switches back, /off "
                "stops buying.")

    def go_practice(self, a: list):
        with self.lock:
            trend = [x["coin"] for x in self.lots.values() if part(x) == "trend" and x.get("live") and x["tokens"]]
            if trend and "yes" not in a:
                return (f"🟢 <b>Back to practice money?</b>\nThen I sell {names(trend)} of the trend part (real money) "
                        "now.", [[("Yes, sell and switch", "/practice yes")]])
            self.end_trend(True)
            if self.live:
                self.live = False
                self.choose(True)
            self.drop([x for x in self.lots.values() if x.get("live")], "you switched to practice money")
            real = dict.fromkeys(coin(k, x) for k, x in self.lots.items() if x.get("live"))
            self.save()
        return (f"🟢 Practice money again, {'with all four parts' if self.whole else 'only quick crashes'} (/plan)."
                + (f" I still sell {names(real)} (real money) on time." if real else ""))

    def test(self, a: list):
        line = self.look(not self.live)
        if lack := self.missing(SAFE.test):
            return f"{line}\n{lack}"
        if "yes" not in a:
            return (f"🧪 <b>Test with real money?</b>\n{line}\nI swap ${SAFE.test:.0f} into SOL and back at once. That "
                    "costs a few cents and shows that everything works.",
                    [[(f"🧪 Yes, swap ${SAFE.test:.0f}", "/test yes")]])
        now, px = time.time(), self.api.prices(tries=2)["SOL"][0]
        with self.lock:
            if "SOL" in self.lots:
                return "Please wait until the open SOL is sold."
            self.address = self.wallet.address
            self.now["SOL"] = px
            self.lots["SOL"] = dict(t=now, due=now + 600, high=math.log(px), usual=1.0, since=0, steps=len(RULE.steps),
                                    px=[px], parts=0, usd=0.0, tokens=0, todo=1, limit=px * (1 + RULE.above),
                                    until=now + 180, deep=0.0, live=True, test=True)
            self.save()
        return "🧪 Testing, that takes up to a minute."

    def turn_on(self, a: list) -> str:
        with self.lock:
            if not self.on:
                self.minute, self.big["looked"] = {}, 0  # don't look back at the time it was off
                self.day = 0
            self.on, self.mark, self.peak = True, len(self.past), self.held_gain(True)
            self.save()
        return f"▶️ On, with {kind(self.live)}. /status shows how close a crash is."

    def turn_off(self, a: list) -> str:
        with self.lock:
            self.halt("you switched me off")
            self.save()
        return "⏸ Off: I buy nothing new. What I hold is still sold on time."

    def sell_all(self, a: list):
        with self.lock:
            if not self.lots:
                return "I hold nothing."
            held = names(dict.fromkeys(coin(k, x) for k, x in self.lots.items()))
            trend = any(part(x) == "trend" for x in self.lots.values())
            if not {"yes", "off"} & set(a):
                if not trend:
                    return (f"Sell {held} now, at any price? The rule is to wait until the time is over.",
                            [[("Yes, sell now", "/sell yes")]])
                return (f"Sell {held} now, at any price? If I stay on, the trend part buys again tomorrow, as long as "
                        "its coins rise.",
                        [[("Yes, sell now", "/sell yes")], [("Sell and buy nothing new", "/sell off")]])
            if "off" in a:
                self.halt("you switched me off")
            self.drop(list(self.lots.values()), "you sent /sell")
            for x in self.lots.values():
                x |= dict(due=0, any=True, again=0) | (dict(less=0) if x.get("less") else {})
            self.save()
            return f"Selling {held}." + (" After that I'm off, /on starts me again." if "off" in a else "")

    def reset(self, a: list) -> str:
        try:
            money = float(a[0]) if a else START_USD
        except ValueError:
            money = 0.0
        if not 50 <= money <= 1e7:
            return "Usage: /reset 1000 (a new practice account with 1,000 dollars)"
        with self.lock:
            self.usd0 = self.cash = money
            self.lots = {k: x for k, x in self.lots.items() if x.get("live")}
            self.mark = sum(bool(p.get("live")) for p in self.past[:self.mark])
            self.past = [p for p in self.past if p.get("live")]
            if not self.live:
                self.day, self.moves = 0, []             # the trend part starts anew, too
            self.save()
        return f"🔄 New practice account with ${money:,.0f}. Nothing changes for real money."

    # ---------- the start ----------
    def hello(self):
        """What to know when the program starts."""
        if self.damaged:
            self.send(f"⚠️ <b>My file {STATE_FILE} was damaged</b>, so I start anew, with practice money. If I held "
                      "coins for real money, please sell them by hand:\n" + "\n".join(
                          f"• {c}: {swap_link(mint, USDC)}" for c, (mint, _) in WALLET.items()))
        if self.old:
            self.old = False
            self.save()
            self.send(NEWS + (f"You use real money: the new sizes count for it, too, and your limit stays "
                              f"${self.limit:,.0f}. The three new parts stay off until you send /plan on." if self.live
                              else "Your practice account uses all of it from now on. /plan explains the four parts."))
        if not self.live and not any(x.get("live") for x in list(self.lots.values())):
            return
        try:
            line = self.look()
        except SwapError as e:
            line = f"⚠️ But there is a problem with the wallet: {esc(e)}."
        self.send(f"🤖 The crash trader is running with 🔴 <b>REAL MONEY</b>, at most ${self.limit:,.0f}"
                  + ("" if self.on else ", but it's off (/on)") + f".\n{line}")

    def look_around(self, now: float):
        """Once an hour: is there enough SOL for the fees? Is the safety stop or the weekly message due? And a PC with
        a wrong clock sees the crashes too late."""
        texts, kinds = [], {part(x) for x in list(self.lots.values())}
        with self.lock:
            if (self.on and self.week and kinds <= {"trend"} and now >= self.week["t"] + WEEK
                    and 9 <= time.localtime(now).tm_hour < 21):
                texts.append(self.weekly(now))
                self.week = dict(t=now, minutes=0)
            if self.live and self.on and not kinds & {"quick", "crash"}:     # in a crash is no time to judge
                texts.append(self.stop_text())
            self.save()
        for text in filter(None, texts):
            self.send(text)
        if self.live and now >= self.warned + 86400:
            try:
                line = self.look()
                if self.spare() < 2 * SAFE.deposit:
                    self.warned = now
                    self.send(f"⛽ The SOL for the network fees is running out. Please send about 0.05 SOL.\n{line}")
            except SwapError as e:
                log.warning("the wallet: %s", e)
        try:
            off = self.api.ask(self.api.SPOT + "/timestamp", 2) / 1000 - time.time()
        except ConnectionError:
            return
        if abs(off) > 30:
            self.send(f"⏰ The clock of this PC is {abs(off):.0f} seconds {'slow' if off > 0 else 'fast'}, so I may act "
                      "too late. In Windows: Settings, Time &amp; language, Date &amp; time, Sync now.")


OF = {"quick": "", "crash": " (crash call)", "dip": " (good dip)", "trend": " (trend)"}


def kind(live: bool) -> str:
    return "🔴 real money" if live else "practice money"


def dollars_(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


# ---------- keys and the start ----------
def secret(file: str, variable: str) -> str:
    """A key or token from a file of this folder or an environment variable. It is never shown or sent anywhere."""
    text = os.getenv(variable, "").strip()
    if not text and Path(file).exists():
        raw = Path(file).read_bytes()                    # Windows writes such files in two ways
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "ignore").strip()
    return text.strip("\"' ")


def open_wallet() -> Wallet:
    """The trader's own wallet, with your own node of the network first if there is one in rpc_url.txt."""
    text = secret(KEY_FILE, "MEMEBOT_TRADER_KEY")
    if not text:
        raise SwapError(f"there is no file {KEY_FILE} with the private key of the trader's wallet yet (README, "
                        '"Crash trader")')
    try:
        key = load_keypair(text)
    except Exception:                                    # never show what was in the file
        raise SwapError(f"{KEY_FILE} holds no valid private key") from None
    try:
        same = load_keypair(secret("wallet_key.txt", "MEMEBOT_PRIVATE_KEY")).pubkey() == key.pubkey()
    except Exception:
        same = False
    if same:
        raise SwapError("this is the memebot's wallet, and the memebot would spend the SOL I buy. Please make a "
                        "wallet of its own for the trader")
    own = secret("rpc_url.txt", "MEMEBOT_RPC_URL")
    return Wallet(key, ([own] if own.startswith("http") else []) + list(NODES))


def only_one(port: int = 47653, *, who: str = "crash trader") -> socket.socket:
    """Two of these programs would buy everything twice. The running one holds a port of this PC (nothing listens)."""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        s.close()
        raise SystemExit(f"The {who} is already running in another window. Close that one first.") from None
    return s


def stay_awake():
    """Windows: don't let the PC fall asleep while this runs (the screen may). A sleeping PC can't sell."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except (AttributeError, OSError, ImportError):
        pass


RISK = ("In tests since 2019 it made about +3% to +4% per call after costs, and 3 of 4 won. With $100 that was about "
        "$30 a year. But calls come on only about 13 days a year, and 2019 and 2025 lost a little. In the worst crash "
        "so far, on October 10, 2025, it was 53% below its best for a few minutes, and 10% after the sale. If a coin "
        "collapses, half of the money or more can be gone. Only use money you can lose.")
RISKS = ("In tests since September 2021, $100 made about $60 a year with it and $29 with only quick crashes; since "
         "January 2025, $24 and $8. But at its worst it was 14% below its best, and 37% for a few minutes on October "
         "10, 2025. It holds coins for days or weeks, so a sudden collapse can cost much more. I found these rules by "
         "looking at the same years, so expect clearly less. Only use money you can lose.")
PLAN = ("🧩 <b>The plan: four parts, one account</b>\n"
        "⚡ <b>Quick crashes</b>: a big coin crashes within an hour, and Bitcoin falls with it. I buy with an eighth, a "
        "quarter or half of the free money: the deeper the fall, the more. 90 minutes later I sell. Hands off a coin "
        "that falls 4 times as far as the others: that can be a collapse.\n"
        "💥 <b>Crash calls</b>: Bitcoin, ETH and SOL crash together. I buy SOL in two halves and sell 4 hours later. "
        "Quick crashes that are open then are kept until that sale.\n"
        "🟢 <b>Good dips</b>: many strongly rising coins fall at once, and SOL is one of the strong ones. I buy SOL and "
        "sell 3 days later.\n"
        "📈 <b>Trend</b>: Bitcoin, ETH and SOL, as long as they rise. I look once a day. It uses up to half of the "
        "money.\n\n"
        "The last three only buy while Bitcoin is above its average price of the last 200 days. Until then they wait "
        "in dollars.")
NEWS = ("🆕 <b>The crash trader can do more now.</b> Next to the quick crashes it has three new parts, the same ones as "
        "in the dip caller: crash calls, good dips and the trend part.\n"
        "And quick crashes have new sizes: the deeper the fall, the more I buy. After a fall of less than 10% it's an "
        "eighth of the free money, up to 15% a quarter, from there on half. Before, it was always a quarter. I leave a "
        "coin alone that falls 4 times as far as the others.\n")
LIVE = ("🔴 <b>Real money: how to switch it on</b>\n"
        "1. In Phantom, make a new account just for this. Send it dollars (USDC on Solana) and about 0.05 SOL for the "
        "fees.\n"
        f"2. Save the private key of that account in the file {KEY_FILE}, in the bot's folder on your PC. Never send "
        "it to anyone, also not to me.\n"
        f"3. Send /live 100 to let me use at most $100 (any amount from ${SAFE.least:.0f}, for the whole plan from "
        f"${SAFE.whole:.0f}). Then I ask what I may do with it.\n\nOnly use money you can lose.")
HELP = ("🤖 <b>Crash trader</b>\nI buy and sell big coins by myself. When one crashes within an hour and Bitcoin falls "
        "with it, I buy it and sell it 90 minutes later. While the whole market rises, I also buy crash calls, good "
        "dips and coins that keep rising: /plan explains all four parts. I start with practice money.\n\n"
        "/status - how close a crash is, what I hold, and the results\n/plan - the four parts, all or only quick "
        "crashes\n/live 100 - switch to real money, at most $100\n/practice - back to practice money\n"
        "/test - swap $2 of real money into SOL and back\n/off - buy nothing new\n/on - start again\n"
        "/sell - sell everything I hold now\n/reset 1000 - a new practice account\n/help - this message\n\n"
        "The PC must stay on: a sleeping PC can't buy or sell. Once a week I tell you that I'm still running. No "
        "command can send money out of the wallet.")
MENU = [("status", "How close a crash is, and the results"), ("plan", "The four parts: all or only quick crashes"),
        ("live", "Real money, e.g. /live 100"), ("practice", "Back to practice money"),
        ("test", "Swap $2 into SOL and back"), ("off", "Buy nothing new"), ("on", "Start again"),
        ("sell", "Sell everything now"), ("reset", "New practice account"), ("help", "All commands")]


def main():
    any_window()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    port = only_one()                                    # held until the program ends
    stay_awake()
    token, tg = secret(TOKEN_FILE, "MEMEBOT_TRADER_TOKEN"), None
    if token and token in (secret("telegram_token.txt", "MEMEBOT_TELEGRAM_TOKEN"),
                           secret("dipcaller_token.txt", "MEMEBOT_DIPCALLER_TOKEN")):
        log.error("%s has the token of another bot. Telegram lets only one program read a bot's messages, so make a "
                  "new bot with @BotFather (/newbot) and put its token there. Messages are printed here for now.",
                  TOKEN_FILE)
    elif token:
        tg = Telegram(token, os.getenv("MEMEBOT_TRADER_CHAT_ID"), claim_file="trader_chat.txt")
        tg.help, tg.menu, tg.name = HELP, MENU, "the crash trader"
    trader = Trader(send=tg.send if tg else lambda text: print("\n" + plain(text) + "\n", flush=True))
    if tg:
        for name, do in trader.commands().items():
            tg.command(name)(do)
        if tg.start() and not tg.chat_id:
            log.info("Open your new bot in Telegram and send /start to link it.")
    else:
        log.info("No Telegram bot for the crash trader (%s), so messages are printed here.", TOKEN_FILE)
    log.info("crash trader running with %s. Ctrl+C to stop.", "REAL MONEY" if trader.live else "practice money")
    trader.hello()
    stop = threading.Event()
    try:
        trader.run(stop)
    except KeyboardInterrupt:
        stop.set()
        if held := dict.fromkeys(coin(k, x) for k, x in trader.lots.items() if x["tokens"] and x.get("live")):
            log.warning("It still holds %s for real money. Start it again soon: it sells them when they are due.",
                        names(held))
        if tg:
            tg.stop()
    port.close()


if __name__ == "__main__":
    main()
