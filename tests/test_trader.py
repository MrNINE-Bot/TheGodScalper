"""The crash trader: buys and sells like the calls of quick.py, and never loses track of real money."""
import base64
import html
import json
import logging
import random
import threading
from pathlib import Path

import pytest

from memebot import trader as T
from memebot.jupiter import Jupiter, SwapError, Wallet
from memebot.parts import WALLET
from memebot.quick import COINS, RULE
from memebot.solkeys import Keypair, b58encode
from memebot.telegram import split_message
from tests.test_quick import SEEN, Prices, price

SOL = COINS["SOL"][0]
COIN = {mint: c for c, (mint, _) in WALLET.items()} | {T.USDC: "USDC"}


class PowerCut(BaseException):
    """The PC goes off."""


class Chain:
    """Jupiter, the blockchain and the wallet together, with play money at the exchange prices of that moment.
    how: what goes wrong with the next swaps of a coin, {"SOL": ["silent", ...]}, without an entry nothing."""
    address = "TraderWallet"

    def __init__(self, api, dollars=1000.0, sol=0.05):
        self.api, self.cost, self.dearer, self.how = api, 0.0005, {}, {}
        self.have = dict.fromkeys(COIN, 0) | {T.USDC: int(dollars * 1e6), SOL: int(sol * 1e9)}
        self.start, self.paid, self.known = self.have[SOL], 0, {T.USDC, SOL}     # paid: network fees and deposits
        self.swaps, self.down, self.blind, self.lock, self.orders = {}, False, False, threading.RLock(), []

    # Jupiter
    def order(self, give, get, amount, wallet="", slippage=100, fee=0):
        if self.down:
            raise SwapError("Jupiter doesn't answer (ConnectTimeout)")
        c = COIN[give] if get == T.USDC else COIN[get]
        px = self.api.at(c, int(self.api.now // 60) - 1) * (1 + self.dearer.get(c, 0.0))
        unit = 10 ** WALLET[c][1]
        out = int((amount / 1e6 / px * unit if give == T.USDC else amount / unit * px * 1e6) * (1 - self.cost))
        q = dict(inAmount=str(amount), outAmount=str(out))
        if wallet:
            assert wallet == self.address and fee > 0
            if self.have[give] < amount:
                raise SwapError("there is not enough money in the wallet for this swap")
            if self.have[SOL] < 10_000_000:
                raise SwapError("there is not enough SOL in the wallet for the network fees")
            with self.lock:
                name = f"swap{len(self.orders)}"
                self.orders.append(dict(name=name, coin=c, side="buy" if give == T.USDC else "sell", give=give, get=get,
                                        amount=amount, out=out, slippage=slippage, fee=fee, at=self.api.now))
            q |= dict(transaction=name, requestId="r-" + name, lastValidBlockHeight=str(self.height() + 150),
                      signatureFeeLamports=5000, prioritizationFeeLamports=fee)
        return q

    def execute(self, signed, request):
        w = next(o for o in self.orders if "signed " + o["name"] == signed and "r-" + o["name"] == request)
        assert w["name"] not in self.swaps, "sent twice"
        how = self.how.get(w["coin"]) or ["fine"]
        what = how.pop(0)
        if what == "cut before":
            raise PowerCut
        if what == "refused":
            return dict(code=-1003, error="Transaction not fully signed")
        self.swaps[w["name"]] = w | dict(state="", lands=self.api.now + {"late": 25, "never": 1e12}.get(what, 0),
                                         fails=what == "failed")
        self.move()
        if what == "cut after":
            raise PowerCut
        if what == "failed":
            return dict(status="Failed", code=6001, error="slippage", signature=w["name"])
        if what in ("silent", "late", "never"):
            return {} if what != "never" else dict(status="Failed", code=-1000, error="Failed to land")
        return dict(status="Success", code=0, signature=w["name"], totalInputAmount=str(w["amount"]),
                    totalOutputAmount=str(w["out"]))

    # the blockchain
    def move(self):
        with self.lock:
            for w in self.swaps.values():
                if not w["state"] and self.api.now >= w["lands"]:
                    new = 2_040_000 * (w["get"] not in self.known)
                    cost = w["fee"] + 5000
                    enough = self.have[w["give"]] >= w["amount"] + (w["give"] == SOL) * cost
                    w["state"] = "done" if enough and self.have[SOL] >= cost + new and not w["fails"] else "failed"
                    if w["state"] == "done":
                        self.have[w["give"]] -= w["amount"]
                        self.have[w["get"]] += w["out"]
                        self.known.add(w["get"])
                        cost += new
                    self.have[SOL], self.paid = self.have[SOL] - cost, self.paid + cost
                    assert min(self.have.values()) >= 0

    def height(self):
        return int(self.api.now / 0.4)

    def offline(self):
        if self.down or self.blind:
            raise SwapError("the Solana network doesn't answer (ConnectTimeout)")
        self.move()

    # the wallet
    def sol(self):
        return self.coin(SOL)

    def coin(self, mint):
        self.offline()
        return self.have[mint]

    def sign(self, transaction):
        return "signed " + transaction, transaction

    def fate(self, name, last, old=False):
        self.offline()
        return self.swaps.get(name, {}).get("state") or ("gone" if self.height() > last + 20 else "")

    def change(self, name, mint):
        w = self.swaps[name]
        return w["out"] if mint == w["get"] else -w["amount"]

    def done(self, side, c):
        return [w for w in self.swaps.values() if (w["side"], w["coin"], w["state"]) == (side, c, "done")]

    def more_sol(self) -> int:
        """SOL that was bought and not sold."""
        return self.have[SOL] - self.start + self.paid

    def left(self) -> list:
        """What is still there of the coins it bought. It may keep a little SOL for the fees."""
        kept = 0 <= self.more_sol() <= max(T.SAFE.keep - T.SAFE.floor, T.SAFE.keep - self.start + self.paid)
        return [c for m, c in COIN.items() if m not in (SOL, T.USDC) and self.have[m]] + ["SOL"] * (not kept)


class World:
    """The crash of 2026-02-06: SOL is called at minute 0 (an eighth of the money), 1 (a quarter) and 6 (three eighths),
    and DOGE at minute 1 and 6 (an eighth each). Only with the quick crashes; all four parts of the plan together are
    tested in test_parts.py."""

    def __init__(self, path, live=False, limit=1000.0, **chain):
        self.api, self.sent, self.path = Prices(), [], str(path)
        self.chain = Chain(self.api, **chain)
        self.api.now = SEEN - 15 * 60 + 2
        self.bot = self.start()
        self.say("plan", "off")
        if live:
            self.say("live", f"{limit:g} yes")
            assert self.bot.live
        assert not self.bot.whole
        self.go(-14)
        self.sent.clear()

    def start(self):
        return T.Trader(self.sent.append, self.path, self.api, self.chain, lambda: self.chain)

    def go(self, until: float, every: float = 4):
        """Run until so many minutes after the call of SOL. After a power cut it starts again from its file. In the
        quiet hour before the sale it only looks every 4 minutes (at all minutes since then), to be done sooner."""
        while self.api.now < SEEN + until * 60:
            self.api.now += 240 if 22 * 60 < self.api.now - SEEN < 80 * 60 else every
            try:
                if self.bot.on and self.api.now % 60 >= 2:
                    self.bot.check(self.api.now)
                self.bot.trade(self.api.now)
            except PowerCut:
                self.api.now += 60
                self.bot = self.start()
        return self.sent

    def say(self, command, arg=""):
        x = self.bot.commands()[command](arg)
        return x if isinstance(x, str) else x[0]

    def heard(self, text):
        return [s for s in self.sent if text in html.unescape(s)]

    def made(self) -> float:
        """What the wallet gained after the network fees, in dollars. SOL was worth about $75 that night."""
        fees = sum(w["fee"] + 5000 for w in self.chain.swaps.values() if w["state"])
        return self.chain.have[T.USDC] / 1e6 - 1000 + (self.chain.more_sol() - fees) / 1e9 * 75


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(T.os, "fsync", lambda f: None)   # only slow here
    made = []

    def make(**q):
        made.append(World(tmp_path / f"trader{len(made)}.json", **q))
        return made[-1]
    return make


def gain(c, bought, sold, cost=0.0005):
    """What the exchange prices of these minutes made of a dollar."""
    return sum(price(c, sold) / price(c, k) for k in bought) / len(bought) * (1 - cost) ** 2 - 1


BOUGHT = [0, 1, 1, 6, 6, 6]                  # SOL: the minute in which each eighth of the money was spent


def test_practice_money(world):
    w = world()
    w.go(95)
    assert not w.chain.orders and w.bot.lots == {}       # nothing was ever ordered for the wallet
    sol, doge = w.bot.past
    assert (sol["coin"], sol["parts"], doge["coin"], doge["parts"]) == ("SOL", 6, "DOGE", 2)
    assert sol["result"] == pytest.approx(gain("SOL", BOUGHT, 90), abs=1e-4)
    assert doge["result"] == pytest.approx(gain("DOGE", [1, 6], 91), abs=1e-4)
    # six eighths of the 1,000 dollars for SOL, two for DOGE
    assert w.bot.cash == pytest.approx(1000 + 750 * sol["result"] + 250 * doge["result"], abs=0.5)
    first, second, third, fourth, fifth, sold1, sold2 = w.sent
    assert "⚡ <b>Bought SOL for $125.00</b> (practice money)" in first and "I buy more" in first
    assert "Bought DOGE for $125.00" in second + third
    assert "It fell further: bought more SOL for $250.00" in second + third
    last = fourth + fifth
    assert "bought more SOL for $375.00" in last and "bought more DOGE for $125.00" in last
    assert "I buy more" not in fifth                     # all the money is used
    assert "✅ <b>Sold SOL for $" in sold1 and "✅ <b>Sold DOGE for $" in sold2 and "2 of 2 calls won" in sold2


def test_real_money(world):
    w = world(live=True)
    w.go(95)
    chain, (sol, doge) = w.chain, w.bot.past
    assert [len(chain.done(s, c)) for s in ("buy", "sell") for c in ("SOL", "DOGE")] == [3, 2, 1, 1]
    assert [o["amount"] / 1e6 for o in chain.done("buy", "SOL")] == [125, 250, 375]
    assert [o["amount"] / 1e6 for o in chain.done("buy", "DOGE")] == [125, 125]
    assert chain.left() == [] and chain.have[SOL] > 20_000_000
    assert sol["gain"] + doge["gain"] == pytest.approx(w.made(), abs=0.5) and w.made() > 100
    assert sol["result"] == pytest.approx(gain("SOL", BOUGHT, 90) - 0.0008, abs=0.0003)         # the highest fees
    assert all("🔴 real money" in s for s in w.sent) and w.bot.cash == 1000       # the practice account didn't move
    assert "2 of 2 calls won" in w.say("status") and "REAL MONEY" in w.say("status")


@pytest.mark.parametrize("what", ["silent", "late", "never", "failed", "refused", "cut before", "cut after"])
def test_nothing_is_bought_twice_or_forgotten(world, what):
    w = world(live=True)
    w.chain.how = {"SOL": [what]}
    w.go(89)
    buys = w.chain.done("buy", "SOL")
    assert sum(o["amount"] for o in buys) == 750_000_000 and w.bot.lots["SOL"]["parts"] == 6
    assert w.bot.lots["SOL"]["tokens"] == sum(o["out"] for o in buys)
    w.chain.how = {"SOL": [what], "DOGE": [what]}
    w.go(100)
    assert w.bot.lots == {} and [len(w.chain.done("sell", c)) for c in ("SOL", "DOGE")] == [1, 1]
    assert w.chain.left() == []
    assert sum(p["gain"] for p in w.bot.past) == pytest.approx(w.made(), abs=0.5) and len(w.bot.past) == 2


def test_an_unknown_swap_is_never_repeated_too_early(world):
    w = world(live=True)
    w.chain.how = {"SOL": ["never"]}
    w.go(0.9)
    first = w.chain.orders[0]
    assert w.bot.lots["SOL"]["swap"]["name"] == first["name"] and len(w.chain.orders) == 1
    w.go(3)
    again = [o for o in w.chain.orders if o["coin"] == "SOL"][1]
    assert again["at"] - first["at"] > 150 * 0.4         # only when the first one couldn't be done any more


def test_too_expensive_on_solana(world):
    w = world(live=True)
    w.chain.dearer = {"SOL": 0.12, "DOGE": 0.12}
    w.go(20)
    assert not w.chain.swaps and w.bot.lots["SOL"]["usd"] == 0
    assert len(w.heard("⚪ I didn't buy SOL: on Solana it stayed more than 1% above")) == 1
    w.go(95)
    assert w.bot.lots == {} and {p["missed"] for p in w.bot.past} == {"price"} and not w.heard("Sold")
    assert "SOL: not bought, on Solana it stayed more than 1% above the price of the call" in w.say("status")


def test_it_waits_for_the_price(world):
    w = world(live=True)
    w.chain.dearer = {"SOL": 0.03}
    w.go(0.5)
    assert not w.chain.swaps
    w.chain.dearer = {}
    w.go(0.95)
    assert len(w.chain.done("buy", "SOL")) == 1


def test_a_coin_that_is_broken_on_solana(world):
    w = world(live=True)
    w.chain.dearer = {"SOL": -0.3}
    w.go(30)
    assert not w.chain.done("buy", "SOL") and w.heard("something is wrong with it there")


def test_no_sale_far_below_the_exchange_price(world):
    w = world(live=True)
    w.go(89)
    w.chain.dearer = {"SOL": -0.06, "DOGE": -0.3}
    w.go(93)
    assert not w.chain.done("sell", "SOL") and w.heard("I'd get much less for it than its exchange price")
    w.go(97)                                             # after 5 minutes, 6% less is accepted, but never 30%
    assert len(w.chain.done("sell", "SOL")) == 1 and not w.chain.done("sell", "DOGE")
    w.go(120)
    assert not w.chain.done("sell", "DOGE") and len(w.heard("I cannot sell DOGE")) == 1
    assert "now, at any price?" in w.say("sell") and not w.chain.done("sell", "DOGE")
    w.say("sell", "yes")
    w.go(121)
    assert len(w.chain.done("sell", "DOGE")) == 1 and w.bot.lots == {}


def test_the_limit(world):
    w = world(live=True, limit=100)
    w.go(80)
    assert sorted(o["amount"] / 1e6 for o in w.chain.orders) == [12.5, 12.5, 12.5, 25, 37.5]
    w = world(live=True, limit=5000, dollars=80)         # the wallet has less
    w.go(80)
    assert sum(o["amount"] for o in w.chain.orders) <= 80e6 and w.chain.orders[0]["amount"] == 10_000_000
    w = world(live=True, limit=100)
    w.chain.have[T.USDC] = 3_000_000                     # nearly nothing left
    w.go(80)
    assert not w.chain.orders and w.heard("DOGE: only $0.75 are free for it in the wallet.")
    assert w.heard("SOL: only $2.25 are free for it in the wallet, and the network fees would eat the gain.")


def test_never_more_than_three_quarters_in_one_coin(world):
    w = world()
    w.api.wrong = {("ZEC", k): 84.8 - 4 * (k > 2) for k in range(0, 90)}         # from 100: two of the three steps
    w.go(9)
    text, = w.heard("ZEC")
    assert "Bought ZEC for $750.00" in text and "I buy more" not in text and w.bot.lots["ZEC"]["steps"] >= 2
    assert w.bot.used("ZEC") == 6 and w.bot.used() == 8 and w.bot.cash == pytest.approx(0)


def test_a_small_account_buys_nothing_the_fees_would_eat(world):
    w = world(live=True, limit=20)
    w.go(0.9)
    assert not w.chain.orders and "only $2.50 are free for it in the wallet, and the network fees" in w.say("status")
    w.go(5)                                              # with the second purchase it's worth it
    assert [(o["coin"], o["amount"] / 1e6) for o in w.chain.orders] == [("SOL", 7.5)]
    w.go(8)
    assert sum(o["amount"] for o in w.chain.orders) == 20e6 and w.bot.used() == 8


def test_offline_during_the_crash_and_the_sale(world):
    w = world(live=True)
    w.go(0.9)
    w.chain.down = True
    w.go(12)
    assert w.bot.lots["SOL"]["parts"] == 1 and w.bot.lots["SOL"]["todo"]
    w.go(18)
    assert w.heard("I didn't buy more SOL: the Solana network doesn't answer")
    w.go(100)
    assert len(w.heard("I cannot sell SOL")) == 1        # told once, not every few seconds
    w.chain.down = False
    w.go(101)
    assert w.bot.lots == {} and w.chain.left() == []


def test_only_the_blockchain_doesnt_answer(world):
    w = world(live=True)
    w.go(0.9)
    w.chain.blind = True                                 # Jupiter does
    w.go(9)
    assert w.bot.lots["SOL"]["parts"] == 1               # nothing is bought when it can't look into the wallet
    w.go(95)
    assert w.bot.lots == {} and len(w.chain.done("sell", "SOL")) == 1 and w.chain.left() == []
    assert w.chain.more_sol() == 10_000_000              # it can't see how much SOL there is, so it holds some back
    w = world(live=True)
    w.go(20)
    w.chain.blind, w.chain.dearer = True, {"SOL": -0.2}
    w.go(120)                                            # many tries later it still knows that it has the coin
    assert w.bot.lots["SOL"]["tokens"] and not w.heard("isn't in the wallet any more")


def test_without_the_exchange_it_still_sells(world):
    w = world(live=True)
    w.go(85)
    w.api.down = {*COINS, "BTC"}
    for _ in range(200):
        w.api.now += 5
        try:
            w.bot.check(w.api.now)
        except ConnectionError:
            pass
        w.bot.trade(w.api.now)
    assert w.bot.lots == {} and w.heard("Sold SOL")


def test_someone_sold_it_by_hand(world):
    w = world(live=True)
    w.go(60)
    w.chain.have[COINS["DOGE"][0]] = 0
    w.chain.have[SOL] -= 1_000_000_000                   # a part of the SOL, too
    left = w.chain.have[SOL]
    w.go(100)
    assert w.heard("The DOGE I bought isn't in the wallet any more") and w.bot.lots == {}
    assert w.chain.done("sell", "SOL")[0]["amount"] == left - T.SAFE.keep


def test_switching_to_real_money(world):
    w = world()
    say = w.say
    for wrong in ("", "abc", "5", "yes"):
        assert "how to switch it on" in say("live", wrong) and not w.bot.live
    w.chain.have[SOL] = 1_000_000
    assert "0.02 SOL" in say("live", "100 yes") and not w.bot.live
    w.chain.have |= {SOL: 50_000_000, T.USDC: 5_000_000}
    assert "at least $20" in say("live", "100 yes") and not w.bot.live
    w.chain.have[T.USDC] = 300_000_000
    text, ((only,), (whole,)) = w.bot.commands()["live"]("$100")
    assert "at most <b>$100</b>" in text and "$12.50, $25.00 and $50.00 for one purchase" in text and not w.bot.live
    assert "TraderWallet" in text
    assert (only[1], whole[1]) == ("/live 100 yes", "/live 100 plan") and "expect clearly less" in text
    text, buttons = w.bot.commands()["live"]("$30")      # too little for the whole plan
    assert [q[0][1] for q in buttons] == ["/live 30 yes"] and "with $7.50 and $15.00 for one purchase" in text
    assert "at least $50" in say("live", "30 plan") and not w.bot.live
    assert "REAL MONEY is on" in say("live", "100 yes") and w.bot.live and not w.bot.whole
    assert w.start().live and w.start().limit == 100     # also after a restart
    assert "Practice money again" in say("practice") and not w.start().live


def test_a_lot_stays_what_it_was(world):
    w = world()
    w.go(0.9)
    w.say("live", "100 yes")
    w.go(10)                                             # DOGE is called with real money, SOL was practice money
    assert w.bot.lots["SOL"]["parts"] == 6 and {o["coin"] for o in w.chain.orders} == {"DOGE"}
    assert "still sell DOGE (real money)" in w.say("practice")
    w.say("plan", "off")
    w.go(95)
    assert len(w.chain.done("sell", "DOGE")) == 1 and [p["live"] for p in w.bot.past] == [False, True]


def test_the_test_swap(world, monkeypatch):
    w = world()
    monkeypatch.setattr(T.time, "time", lambda: w.api.now)
    assert "a few cents" in w.say("test") and not w.bot.lots
    w.say("test", "yes")
    w.go(-12)
    assert [o["side"] for o in w.chain.swaps.values()] == ["buy", "sell"] and w.chain.orders[0]["amount"] == 2_000_000
    assert w.heard("🧪 Test: bought SOL for $2.00") and w.heard("Test passed") and w.bot.past == [] and not w.bot.live
    w.chain.down = True
    w.say("status")
    w.chain.down = False
    w.say("test", "yes")
    w.chain.down = True
    w.go(-5)
    assert w.heard("🧪 <b>Test failed</b>: the Solana network doesn't answer")


def test_off_on_and_reset(world):
    w = world(live=True)
    w.chain.dearer = {"SOL": 0.12}
    w.go(1.5)
    assert w.bot.lots["SOL"]["todo"] and "still buying (on Solana it stayed more" in w.say("status")
    assert "Off" in w.say("off") and not w.bot.lots["SOL"]["todo"]
    w.go(95)
    assert len(w.chain.done("sell", "DOGE")) == 1 and w.bot.lots == {}      # what it holds is still sold
    assert "SOL: not bought, you switched me off" in w.say("status")
    assert "On, with 🔴 real money" in w.say("on")
    assert "Usage" in w.say("reset", "5") and "$500" in w.say("reset", "$500")
    assert w.bot.cash == 500 and len(w.bot.past) >= 1 and w.bot.live


def test_what_couldnt_be_spent_is_free_again(world):
    w = world(live=True)
    w.chain.dearer = {"SOL": 0.12}
    w.go(7)
    assert w.bot.used() == 8                             # DOGE has two, and SOL waits for the price with six
    w.go(20)
    assert w.bot.used() == 2 and w.bot.lots["SOL"]["parts"] == 0


def test_the_sol_for_the_fees(world):
    w = world(live=True, sol=0.02)
    w.chain.have[SOL] = 12_000_000                       # too little to buy: then the coin might not be sold any more
    w.go(20)
    assert not w.chain.swaps and w.heard("I didn't buy SOL: only 0.0120 SOL are left in the wallet for the network")
    for sol in (0.0128, 0.015, 0.02):                    # whatever it buys can be sold
        w = world(live=True, sol=0.02)
        w.chain.start = w.chain.have[SOL] = int(sol * 1e9)
        w.go(95)
        assert w.chain.done("buy", "SOL") and w.bot.lots == {} and w.chain.left() == []
        assert w.chain.have[SOL] >= 10_000_000


def test_a_fee_never_counts_on_the_sol_it_bought(world):
    """All SOL above the reserve is sold. If the fee of the next sale were too high, nothing could be sold any more."""
    w = world(live=True, sol=0.02)
    w.go(89)
    w.chain.dearer = {"DOGE": -0.2}                      # it waits
    w.go(92)
    assert w.chain.done("sell", "SOL") and w.chain.have[SOL] < 21_000_000
    w.chain.blind, w.chain.dearer = True, {}             # and can't look into the wallet
    w.go(96)
    assert w.chain.done("sell", "DOGE")[0]["fee"] < 1_000_000 and w.bot.lots == {}


def test_the_hourly_look_around(world, monkeypatch):
    w = world(live=True)
    monkeypatch.setattr(T.time, "time", lambda: w.api.now)
    w.api.SPOT, w.api.ask = "", lambda url, tries: (w.api.now + 300) * 1000
    w.bot.look_around(w.api.now)
    assert "is 300 seconds slow" in w.sent.pop() and not w.sent
    w.api.ask = lambda url, tries: w.api.now * 1000
    w.chain.have[SOL] = 14_000_000
    for hour in range(25):
        w.bot.look_around(w.api.now + hour * 3600)
    assert len(w.heard("Please send about 0.05 SOL")) == 2       # once a day


def test_the_weekly_sign_of_life(world, monkeypatch):
    monkeypatch.setattr(T.time, "localtime", T.time.gmtime)
    w = world()
    w.api.SPOT, w.api.ask = "", lambda url, tries: T.time.time() * 1000
    start = w.bot.week["t"]
    assert 0 < w.api.now - start < 6 * 60 and w.bot.week["minutes"] >= 2
    noon = (start // 86400 + 7) * 86400 + 12 * 3600 + (86400 if start % 86400 > 12 * 3600 else 0)
    w.bot.look_around(noon - 86400)                      # not even a week yet
    w.bot.look_around(noon + 10 * 3600)                  # at night
    w.bot.on = False
    w.bot.look_around(noon)                              # switched off
    assert w.sent == []
    w.bot.on, w.bot.week["minutes"] = True, int((noon - start) / 60) - 90
    deep = w.bot.week["deep"]
    assert 0 < deep < 10 and w.bot.week["coin"] in COINS
    w.bot.look_around(noon)
    text, = w.sent
    assert "The crash trader is running" in text and "No call since the last time. The closest was " in text
    assert "Practice account: $1,000.00" in text and "didn't look" not in text
    w.bot.look_around(noon + 3600)
    assert len(w.sent) == 1                              # only once
    w.bot = w.start()                                    # and it doesn't forget that
    w.bot.look_around(noon + 6 * 86400)
    assert len(w.sent) == 1 and w.bot.week == dict(t=noon, minutes=0)


def test_the_weekly_message_after_calls_and_with_a_sleeping_pc(world, monkeypatch):
    monkeypatch.setattr(T.time, "localtime", T.time.gmtime)
    w = world()
    w.api.SPOT, w.api.ask = "", lambda url, tries: T.time.time() * 1000
    w.go(95)
    begin, seen = w.bot.week["t"], w.bot.week["minutes"]
    assert seen >= 40 and w.bot.week["deep"] > 18        # it looked while the prices crashed
    w.sent.clear()
    noon = (begin // 86400 + 9) * 86400 + 12 * 3600
    w.bot.look_around(noon)
    text, = w.sent
    assert "SOL: +" in text and "DOGE: +" in text and "closest" not in text and "2 of 2 calls won" in text
    assert f"For {(noon - begin - seen * 60) / 3600:.0f} of {(noon - begin) / 3600:.0f} hours I didn't look" in text
    file = Path(w.path)                                  # a file from before this message existed
    x = json.loads(file.read_text(encoding="utf-8"))
    del x["week"]
    file.write_text(json.dumps(x), encoding="utf-8")
    w.bot = w.start()
    assert w.bot.week == {} and not w.bot.damaged and len(w.bot.past) == 2
    w.bot.look_around(noon + 30 * 86400)
    assert len(w.sent) == 1


def test_the_safety_stop(world):
    w = world(live=True)
    w.bot.past = [dict(t=0, coin="SOL", live=True, parts=4, usd=1000, gain=g, result=g / 1000) for g in (50, -290)]
    w.go(2)
    w.chain.dearer = {"SOL": -0.09, "DOGE": -0.09}
    w.say("sell", "yes")
    w.go(3)
    assert not w.bot.on and w.heard("🛑 <b>Safety stop.</b>")
    w.say("on")
    assert w.bot.on and w.bot.fall() == 0
    w.say("reset", "1000")
    assert w.bot.fall() == 0                             # a new practice account doesn't bring the old losses back


def test_a_damaged_file(tmp_path):
    path, sent = tmp_path / "trader.json", []
    path.write_text('{"on": true', encoding="utf-8")
    bot = T.Trader(sent.append, str(path), Prices(), None, None)
    bot.hello()
    assert not bot.live and "was damaged" in sent[0] and len(split_message(sent[0])) <= 2 and sent[0].count("👉") == 0
    assert all(COINS[c][0] in sent[0] for c in COINS)


def test_the_key_file(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    for name in ("MEMEBOT_TRADER_KEY", "MEMEBOT_PRIVATE_KEY", "MEMEBOT_RPC_URL"):
        monkeypatch.delenv(name, raising=False)
    caplog.set_level(logging.DEBUG)
    pair = Keypair(bytes(range(32)))
    key = b58encode(bytes(range(32)) + pair.public)
    for text, why in (("", "there is no file"), ("not a key", "holds no valid private key"), (key[:-1], "no valid")):
        (tmp_path / T.KEY_FILE).write_text(text, encoding="utf-8")
        with pytest.raises(SwapError, match=why) as e:
            T.open_wallet()
        assert not text or text not in str(e.value)
    for text in ("\ufeff" + key, key.encode("utf-16"), f'"{key}" ', key + "\r\n"):      # however Windows saves it
        (tmp_path / T.KEY_FILE).write_bytes(text if isinstance(text, bytes) else text.encode())
        assert T.open_wallet().address == pair.pubkey()
    (tmp_path / "rpc_url.txt").write_text("https://node.example/?api-key=SECRET", encoding="utf-8")
    wallet = T.open_wallet()
    assert wallet.address == pair.pubkey() and wallet.nodes[0].endswith("SECRET") and len(wallet.nodes) == 3
    (tmp_path / "wallet_key.txt").write_text(key, encoding="utf-8")
    with pytest.raises(SwapError, match="memebot's wallet"):
        T.open_wallet()
    assert key not in caplog.text and "SECRET" not in caplog.text


def test_the_key_of_another_wallet(world):
    w = world(live=True)
    w.go(3)
    w.bot, w.chain.address = w.start(), "OtherWallet"
    assert "another wallet than the one with the coins I hold" in w.say("live", "100")
    w.go(20)
    assert len(w.chain.orders) == 3 and w.bot.lots["SOL"]["parts"] == 3     # no swap with the wrong wallet
    w = world(live=True)
    w.bot, w.chain.address = w.start(), "OtherWallet"
    w.bot.hello()
    assert w.heard("than the one you switched on") and "than the one you switched on" in w.say("test", "yes")
    w.go(5)
    assert not w.chain.orders
    w.say("live", "100 yes")
    assert w.bot.address == "OtherWallet" and "OtherWallet" in w.say("status")


def test_only_one_copy_runs():
    port = T.only_one(47654)
    with pytest.raises(SystemExit, match="already running"):
        T.only_one(47654)
    port.close()
    T.only_one(47654).close()


def test_every_command_is_explained(world):
    known = set(world().bot.commands())
    assert {c for c, _ in T.MENU} <= known and all(f"/{c}" in T.HELP for c in known - {"start"})


@pytest.mark.parametrize("seed", range(12))
def test_chaos(world, seed):
    """Whatever goes wrong, and however often: no part is bought twice, no coin is forgotten, the money adds up."""
    dice = random.Random(seed)
    w = world(live=True, limit=400, sol=dice.choice([0.02, 0.03, 0.05]))
    kinds = ["fine", "fine", "silent", "late", "never", "failed", "refused", "cut before", "cut after"]
    w.chain.how = {c: [dice.choice(kinds) for _ in range(60)] for c in COINS}
    for minute in range(-13, 130):
        w.chain.down = dice.random() < 0.15
        if dice.random() < 0.03:
            w.bot = w.start()                            # someone closed the window and opened it again
        w.go(minute)
        for c, x in w.bot.lots.items():
            assert x["usd"] <= 100 * x["parts"] + 0.01
            assert x.get("swap") or x["tokens"] == (w.chain.more_sol() if c == "SOL" else w.chain.have[COINS[c][0]])
        assert sum(x["usd"] for x in w.bot.lots.values()) <= 400.01
    w.chain.down, w.chain.how = False, {}
    w.go(140)
    assert w.bot.lots == {} and w.chain.left() == []
    assert sum(p.get("gain", 0) for p in w.bot.past) == pytest.approx(w.made(), abs=1)


# ---------- the parts that talk to Jupiter and to the network ----------
class Answer:
    def __init__(self, status, body, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def json(self):
        if self.body is None:
            raise ValueError("no json")
        return self.body


class Session:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def get(self, url, params=None, timeout=None):
        self.asked.append((url, params))
        x = self.answers.pop(0)
        if isinstance(x, Exception):
            raise x
        return x

    def post(self, url, json=None, timeout=None):
        return self.get(url, json)


ORDER = dict(inputMint=T.USDC, outputMint=SOL, inAmount="25000000", outAmount="411468766", transaction="AAAA",
             requestId="r", lastValidBlockHeight="463417083", signatureFeePayer="me")


def test_jupiters_answers():
    j = Jupiter(Session(Answer(200, ORDER)))
    assert j.order(T.USDC, SOL, 25_000_000, "me", 200, 777)["outAmount"] == "411468766"
    q = j.s.asked[0][1]
    assert (q["taker"], q["slippageBps"], q["priorityFeeLamports"], q["broadcastFeeType"]) == ("me", 200, 777, "maxCap")
    assert q["excludeRouters"] == "jupiterz"             # or the name of a swap isn't known before it is sent
    assert q["maxSupportedTransactionVersion"] == 0      # the newer one has another format
    for change, why in ((dict(transaction="", errorCode=1), "not enough money"),
                        (dict(transaction="", errorCode=2), "not enough SOL"),
                        (dict(signatureFeePayer="gasTzr94"), "not enough SOL"),
                        *((x, "doesn't fit") for x in (dict(outputMint="x"), dict(inAmount="26000000"),
                                                       dict(outAmount="0"), dict(outAmount=None),
                                                       dict(lastValidBlockHeight=None)))):
        with pytest.raises(SwapError, match=why):
            Jupiter(Session(Answer(200, ORDER | change))).order(T.USDC, SOL, 25_000_000, "me")
    with pytest.raises(SwapError, match="Invalid outputMint"):
        Jupiter(Session(Answer(400, {"error": "Invalid outputMint"}))).order(T.USDC, SOL, 1)
    with pytest.raises(SwapError, match="doesn't answer"):
        Jupiter(Session(Answer(502, None))).order(T.USDC, SOL, 1)
    assert Jupiter(Session(Answer(400, {"code": -1003, "error": "x"}))).execute("s", "r")["code"] == -1003
    assert Jupiter(Session(Answer(502, None))).execute("s", "r") == {}


def test_not_more_questions_than_allowed(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("memebot.jupiter.time.time", lambda: clock[0])
    monkeypatch.setattr("memebot.jupiter.time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    j, times = Jupiter(Session(*[Answer(200, ORDER)] * 50), most=18), []
    for _ in range(50):
        j.order(T.USDC, SOL, 25_000_000)
        times.append(clock[0])
    assert all(b - a >= 60 for a, b in zip(times, times[18:]))
    slower = Answer(429, {"error": "slow down"}, {"x-ratelimit-reset": str(clock[0] + 5)})
    j, before = Jupiter(Session(slower, Answer(200, ORDER))), clock[0]
    assert j.order(T.USDC, SOL, 25_000_000) and clock[0] - before == pytest.approx(5)


def test_the_wallet_reads_the_blockchain(caplog):
    caplog.set_level(logging.DEBUG)
    pair = Keypair(b"\1" * 32)
    me = pair.pubkey()
    ok = lambda x: Answer(200, {"result": x})                                                          # noqa: E731

    def wallet(*answers):
        return Wallet(pair, ["https://own.example/?key=SECRET", "https://public.example"], Session(*answers))
    assert wallet(ok({"value": 123})).sol() == 123
    accounts = [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"amount": a}}}}}} for a in ("5", "7")]
    assert wallet(ok({"value": accounts})).coin(T.USDC) == 12 and wallet(ok({"value": []})).coin(T.USDC) == 0
    balance = lambda owner, mint, n: dict(owner=owner, mint=mint, uiTokenAmount={"amount": str(n)})      # noqa: E731
    swap = ok({"transaction": {"message": {"accountKeys": [me, "pool"]}}, "meta": {
        "fee": 5000, "preBalances": [100_000, 9], "postBalances": [595_000, 9],
        "preTokenBalances": [balance(me, T.USDC, 900), balance("pool", T.USDC, 5)],
        "postTokenBalances": [balance(me, T.USDC, 650), balance("pool", T.USDC, 255), balance(me, "new", 77)]}})
    assert [wallet(swap).change("x", m) for m in (T.USDC, SOL, "new")] == [-250, 500_000, 77]
    assert wallet(ok(None), swap).change("x", "new") == 77          # the first node doesn't know it yet
    with pytest.raises(SwapError, match="doesn't show the swap yet"):
        wallet(ok(None), Answer(429, None)).change("x", SOL)
    # the own node doesn't answer: the next one does; the address with the key is never shown
    w = wallet(Answer(429, None), ok({"value": 55}))
    assert w.sol() == 55 and [u for u, _ in w.s.asked] == w.nodes
    with pytest.raises(SwapError) as e:
        wallet(Answer(429, None), Answer(200, {"error": {"message": "too many requests"}})).sol()
    assert "SECRET" not in str(e.value) + caplog.text and "too many requests" in str(e.value)


def test_signing():
    pair, someone = Keypair(b"\1" * 32), Keypair(b"\2" * 32)
    message = bytes([1, 0, 0, 1]) + pair.public + b"\3" * 32 + b"\0"
    signed, name = Wallet(pair).sign(base64.b64encode(b"\1" + bytes(64) + message).decode())
    raw = base64.b64decode(signed)
    assert raw[65:] == message and name == b58encode(raw[1:65]) and raw[1:65] == pair.sign(message)
    two = bytes([2, 0, 0, 2]) + pair.public + someone.public + b"\3" * 32 + b"\0"
    for wrong in (b"\1" + bytes(64) + message[:4] + someone.public + message[36:], b"\x81" + message, b"", b"\1",
                  b"\2" + bytes(128) + two):
        with pytest.raises(SwapError):
            Wallet(pair).sign(base64.b64encode(wrong).decode())


def test_what_became_of_a_swap():
    ok = lambda x: Answer(200, {"result": x})                                                          # noqa: E731
    status = lambda s, err=None: ok({"value": [s and {"confirmationStatus": s, "err": err}]})           # noqa: E731
    down = Answer(503, None)

    def fate(*answers, old=False):
        return Wallet(Keypair(b"\1" * 32), ["a", "b"], Session(*answers)).fate("x", 1000, old)
    assert fate(ok(1001), status("confirmed")) == "done"
    assert fate(ok(1001), status("finalized", {"InstructionError": [3, {"Custom": 6001}]})) == "failed"
    assert fate(ok(1010), status(None), ok(1010), status(None)) == ""       # it may still come
    assert fate(ok(1021), status("processed"), ok(1021), status(None)) == ""
    assert fate(ok(1021), status(None), ok(1021), status(None)) == "gone"
    assert fate(ok(1021), status(None), ok(1019), status(None)) == ""       # the second node is behind
    assert fate(ok(1021), status(None), ok(1021), status("confirmed")) == "done"        # the first one forgot it
    assert fate(ok(1021), status(None), down) == "gone" and fate(down, ok(1021), status(None)) == "gone"
    for answers in ((down, down), (ok(None), down), (ok(5), ok({}), down)):
        with pytest.raises(SwapError):
            fate(*answers)
    for answers in ((ok(9000), status(None), down), (down, ok(9000), status(None))):
        with pytest.raises(SwapError):
            fate(*answers, old=True)                     # after an hour, one node alone doesn't decide
    assert fate(ok(9000), status(None), ok(9000), status(None), old=True) == "gone"
