"""The plan of the crash trader: four parts share one account, with practice money and with real money."""
import html
import json
import math
import random
from pathlib import Path

import pytest

from memebot import parts as P
from memebot import trader as T
from memebot.gooddip import DAY, HOUR
from memebot.jupiter import SwapError
from memebot.quick import COINS
from tests.test_trader import SOL, Chain, PowerCut

START = 20_900 * DAY + 12 * HOUR + 2.0       # noon. All minutes of the tests are counted from here
OTHERS = {f"UP{k}": 0.015 for k in range(12)}
REST = ("DOGE", "ZEC", "NEAR", "SUI", "PEPE", "HYPE")        # they fall a little with it: it's no collapse of one coin


class Market:
    """Made-up prices: every coin rises by a steady part a day, with small hourly waves (its usual hourly move is
    0.3%), and falls where a test wants it."""
    SPOT, spread = "", {}

    def __init__(self):
        self.now, self.down, self.asked = START, False, 0        # asked: how often the list of all coins was wanted
        self.rise = dict.fromkeys(COINS, 0.0) | dict(BTC=0.004, ETH=0.006, SOL=0.012) | OTHERS
        self.start = dict.fromkeys(self.rise, 100.0) | dict(BTC=50_000.0, ETH=1500.0)
        self.falls, self.known = [], {}

    def fall(self, coins, minute, minutes, move):
        """These coins move by so much from this minute on, within so many minutes."""
        self.falls.append((set(coins), int(START // 60) + minute, minutes, math.log1p(move)))
        self.known.clear()

    def at(self, c, m) -> float:
        """The price at the end of a minute (counted like the clock)."""
        if (c, m) not in self.known:
            x = self.rise[c] * (m - START // 60) / 1440 + 0.003 * ((m + 1) // 60 % 2)
            x += sum(move * min(1.0, max(0.0, (m - t) / n)) for coins, t, n, move in self.falls if c in coins)
            self.known[c, m] = self.start[c] * math.exp(x)
        return self.known[c, m]

    def ask(self, url, tries):
        return self.now * 1000

    def newest(self) -> int:
        if self.down:
            raise ConnectionError("KuCoin: HTTP 503")
        return int(self.now // 60) - 1

    def coins(self):
        self.asked += 1
        return sorted(self.rise)

    def prices(self, tries=5):
        m = self.newest()
        return {c: (self.at(c, m), self.at(c, m - 1440)) for c in self.rise}

    def candles(self, c, kind, start, now, tries=5):
        last, n = self.newest(), {"1min": 1, "1hour": 60, "1day": 1440}[kind]
        first, end = math.ceil(start / 60 / n), int(min(now, self.now) // 60 / n)
        return [[k * n * 60, self.at(c, k * n - 1), self.at(c, min(last, (k + 1) * n - 1)), 1e7]
                for k in range(first, end + (n > 1 or last >= end))]


class World:
    def __init__(self, path, live=False, limit=1000.0, **chain):
        self.api, self.sent, self.path = Market(), [], str(path)
        self.chain = Chain(self.api, **chain)
        self.bot, self.limit = self.start(), limit
        if live:
            assert "for the whole plan" in self.say("live", f"{limit:g} plan") and self.bot.whole
        self.sent.clear()

    def start(self):
        return T.Trader(self.sent.append, self.path, self.api, self.chain, lambda: self.chain)

    def step(self):
        try:
            if self.bot.on:
                try:
                    self.bot.check(self.api.now)
                except ConnectionError:
                    pass
            self.bot.look_slowly(self.api.now)
            self.bot.trade(self.api.now)
        except PowerCut:
            self.api.now += 60
            self.bot = self.start()

    def busy(self):
        return any(x.get("swap") or x.get("todo") or x["due"] <= self.api.now for x in self.bot.lots.values())

    def go(self, until: float, every: int = 1):
        """Run until so many minutes after the start. It looks every so many minutes, and every 4 seconds while there
        is something to swap."""
        while self.api.now < START + until * 60:
            minute = (self.api.now - START) // 60
            self.api.now = START + min(minute + every, until) * 60
            self.step()
            while self.busy() and self.api.now < START + (minute + every) * 60 + 54:
                self.api.now += 4
                self.step()
        return self

    def say(self, command, arg=""):
        x = self.bot.commands()[command](arg)
        return x if isinstance(x, str) else x[0]

    def heard(self, text):
        return [s for s in self.sent if text in html.unescape(s)]

    def lots(self, kind):
        return {k: x for k, x in self.bot.lots.items() if P.part(x) == kind}

    def total(self):
        """The money of the practice account, its coins at the prices they were bought for."""
        return self.bot.cash + sum(x["usd"] for x in self.bot.lots.values() if not x["live"])

    def made(self) -> float:
        """What the wallet gained after the network fees, in dollars."""
        fees = sum(w["fee"] + 5000 for w in self.chain.swaps.values() if w["state"])
        px = self.api.at("SOL", int(self.api.now // 60) - 1)
        return self.chain.have[T.USDC] / 1e6 - self.dollars + (self.chain.more_sol() - fees) / 1e9 * px

    dollars = 1000.0


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(T.os, "fsync", lambda f: None)   # only slow here
    made = []

    def make(**q):
        made.append(World(tmp_path / f"trader{len(made)}.json", **q))
        monkeypatch.setattr(T.time, "time", lambda: made[-1].api.now)
        return made[-1]
    monkeypatch.setattr(T.time, "time", lambda: START)
    return make


def test_the_trend_part(world):
    w = world().go(5)
    share, above = P.shares(w.api, START)                # all three rise steadily
    assert set(share) == {"BTC", "ETH", "SOL"} and sum(share.values()) == pytest.approx(1) and above > 0.3
    assert {x["coin"]: x["usd"] for x in w.bot.lots.values()} == pytest.approx({c: v * 500 for c, v in share.items()})
    text, = w.sent
    assert "📈 <b>Trend: bought BTC for $157.08, bought ETH for $171.46, bought SOL for $171.46</b> (practice" in text
    assert "It holds BTC 16%, ETH 17%, SOL 17% of the money." in text
    w.go(4 * 1440, every=60)
    assert len(w.sent) == 1                              # small changes aren't worth a swap
    w.api.fall(["SOL"], 4 * 1440, 2 * 1440, -0.6)
    w.go(12 * 1440, every=60)
    assert "trend SOL" not in w.bot.lots and w.heard("sold all SOL for $") + w.heard("sold SOL for $")
    done, = [p for p in w.bot.past if "gain" in p]
    assert (done["part"], done["coin"]) == ("trend", "SOL") and done["result"] < -0.1
    # nothing got lost: what it won and lost, and what the open coins are worth
    assert w.bot.worth() - 1000 == pytest.approx(done["gain"] + w.bot.held_gain(False), abs=1e-6)
    assert "no finished call yet, trend part" in w.say("status")


def test_the_trend_part_sells_some_of_a_coin(world):
    w = world().go(5)
    x = w.bot.lots["trend SOL"]
    tokens, usd = x["tokens"], x["usd"]
    w.api.fall(["SOL"], 5, 300, 0.8)                     # now it's far more than its share
    w.go(1440, every=60)
    assert "sold SOL for $215.86" in w.sent[-1] and w.bot.lots["trend SOL"] is x and not x["less"]
    goal = w.bot.worth() / 2 * P.shares(w.api, w.api.now)[0]["SOL"]
    assert w.bot.value("trend SOL", x) == pytest.approx(goal, rel=0.03) and x["due"] == P.NEVER
    kept = x["tokens"] / tokens
    assert 0.2 < kept < 0.4 and x["usd"] == pytest.approx(usd * kept)
    assert x["won"] == pytest.approx(215.86 - usd * (1 - kept), abs=0.01)
    w.say("sell", "off")
    w.go(1450)
    p = next(p for p in w.bot.past if p["coin"] == "SOL")
    assert w.bot.lots == {} and p["gain"] == pytest.approx(p["result"] * p["usd"]) and p["result"] > 0.7
    assert sum(p["gain"] for p in w.bot.past) == pytest.approx(w.bot.cash - 1000, abs=1e-6)


def test_the_trend_part_pays_no_silly_prices(world):
    w = world()
    w.chain.dearer = dict(BTC=0.02, ETH=-0.15)           # on Solana: too dear, and so cheap that something is wrong
    w.go(30)
    lots = w.lots("trend")
    assert {x["coin"] for x in lots.values() if x["tokens"]} == {"SOL"}
    assert "more than 1% above the exchange price" in lots["trend BTC"]["why"]
    assert "something is wrong with it there" in lots["trend ETH"]["why"]
    text, = w.sent
    assert "Trend: bought SOL for" in text and "It still wants to buy BTC and ETH (on Solana it stayed" in text
    w.chain.dearer = dict(BTC=0.008)
    w.go(40)
    assert all(x["tokens"] for x in w.lots("trend").values()) and "bought BTC for" in w.sent[-1]
    w.chain.dearer = dict(BTC=-0.05)                     # it sells for 5% less only after five minutes
    w.bot.end_trend(False)
    w.go(44)
    assert set(w.bot.lots) == {"trend BTC"}
    w.go(48)
    assert not w.bot.lots


def test_a_falling_market(world):
    w = world()
    w.api.fall(["BTC"], -60 * 1440, 1440, -0.6)          # far below its average price
    w.api.fall(["BTC", "ETH", "SOL"], 30, 240, -0.05)
    w.api.fall(["BTC", "ETH", "SOL"], 400, 20, -0.04)
    w.go(330, every=5)
    assert not w.sent and not w.bot.lots and w.bot.big["t"] and not w.bot.big["due"] and not w.api.asked
    assert "🌧 The whole market is falling, Bitcoin is" in w.say("status")
    w.go(520)                                            # the quick crashes are still bought, and sold after 90 minutes
    assert w.heard("⚡ <b>Bought") and w.heard("Sold SOL for") and not w.bot.lots and not w.heard("Crash call")
    assert {P.part(p) for p in w.bot.past} == {"quick"}


def test_a_crash_call(world):
    w = world().go(20, every=10)
    w.api.fall(["BTC", "ETH", "SOL"], 30, 240, -0.05)    # too slow for a quick crash
    w.go(200, every=10).go(265)
    (key, x), = w.lots("crash").items()
    t = (x["t"] - START) / 60
    assert 200 < t < 260 and x["due"] == x["t"] + 4 * HOUR and x["parts"] == 2 and not w.lots("quick")
    first, second = w.heard("💥 <b>Crash call: bought")
    assert "bought SOL for $24" in first and "The other half follows" in first
    assert "bought more SOL for $24" in second and "I sell all of it on" in second
    assert x["usd"] == pytest.approx(w.bot.worth() / 2, rel=0.01)    # the half that isn't for the trend part
    w.go(t + 239, every=20)
    assert key in w.bot.lots
    w.go(t + 242)
    assert not w.lots("crash") and w.heard("Sold SOL (crash call) for $")
    assert w.bot.past[-1]["part"] == "crash" and w.total() == pytest.approx(1000 + w.bot.past[-1]["gain"])


def test_quick_crashes_are_kept_while_a_crash_call_is_open(world):
    w = world().go(20)
    w.api.fall(["BTC", "ETH", "SOL"], 30, 1, -0.102)
    w.api.fall(REST, 30, 1, -0.026)
    w.go(80)
    quick = w.lots("quick")
    assert set(quick) == {"ETH", "SOL"} and w.bot.big["due"] and w.bot.cash < 1       # they used all of the money
    assert w.heard("⚪ I didn't buy SOL (crash call): only $0.00 are free for it, the rest is in use.")
    end = (w.bot.big["due"] - START) / 60
    w.go(150)
    assert set(w.lots("quick")) == {"ETH", "SOL"} and {x["due"] for x in quick.values()} == {w.bot.big["due"]}
    assert len(w.heard("90 minutes are over, but I keep")) in (1, 2)
    w.bot = w.start()                                    # also after a restart
    w.go(end - 1)
    assert set(w.lots("quick")) == {"ETH", "SOL"}
    w.go(end + 2)
    assert not w.lots("quick") and w.heard("Sold ETH for") and w.heard("Sold SOL for")
    assert next(p for p in w.bot.past if "missed" in p)["part"] == "crash"


def test_a_practice_crash_call_doesnt_hold_back_real_coins(world):
    w = world(live=True).go(20)
    w.api.fall(["BTC", "DOGE"], 30, 1, -0.06)
    w.api.fall(REST[1:], 30, 1, -0.02)
    w.go(40)
    doge = w.lots("quick")["DOGE"]
    assert doge["live"] and doge["tokens"] and not w.bot.big["due"]
    due = doge["due"]
    w.say("practice", "yes")
    w.api.fall(["BTC", "ETH", "SOL"], 60, 1, -0.07)      # now a crash call for the practice account
    w.api.fall(REST, 60, 1, -0.01)
    w.go((due - START) / 60 - 1)
    assert w.bot.big["due"] > due + 1800 and "DOGE" in w.lots("quick")
    w.go((due - START) / 60 + 1)
    assert "DOGE" not in w.lots("quick") and w.lots("quick") and w.heard("Sold DOGE for")
    assert next(p for p in w.bot.past if p["coin"] == "DOGE")["end"] - due < 60


def test_a_crash_call_while_the_pc_was_off(world):
    for late, bought in ((0, True), (15, True), (40, False)):
        w = world().go(20, every=10)
        w.api.fall(["BTC", "ETH", "SOL"], 30, 240, -0.05)
        w.go(180, every=10)
        if not late:
            t = (next(iter(w.go(300).lots("crash").values()))["t"] - START) / 60         # when it is called
            continue
        w.api.now = START + (t + late) * 60
        w.go(t + late + 2)
        assert bool(w.lots("crash")) == bought and (w.bot.big["t"] - START) / 60 == t
        assert [p["missed"] for p in w.bot.past if P.part(p) == "crash"] == ([] if bought else ["off"])


def dip(w, coins=("SOL", *OTHERS), minute=60):
    w.api.fall(coins, minute, 1200, -0.09)
    return w


def test_a_good_dip(world):
    w = dip(world()).go(600, every=20).go(960, every=5)
    (key, x), = w.lots("dip").items()
    assert w.api.asked == 2 and x["coin"] == "SOL" and x["due"] == pytest.approx(x["t"] + 72 * HOUR, abs=HOUR)
    text, = w.heard("🟢 <b>Good dip: bought SOL for $")
    assert "13 of 15 strongly rising coins fell hard together" in text and "(3 days)" in text
    assert x["steps"] == 2 and x["usd"] == pytest.approx(500, abs=3)         # both halves at once
    end = (x["due"] - START) / 60
    w.go(end - 5, every=60)
    assert key in w.bot.lots
    w.go(end + 5)
    assert not w.lots("dip") and w.heard("Sold SOL (good dip) for $") and w.bot.past[-1]["part"] == "dip"
    assert len([p for p in w.bot.past if P.part(p) == "dip"]) == 1


def test_a_good_dip_in_two_halves(world):
    w = world()
    dip(w, ("SOL", *list(OTHERS)[:4]))                   # 5 of 15 strong coins
    dip(w, list(OTHERS)[4:8], 700)                       # 4 more later
    w.go(600, every=20).go(1700, every=10)
    first, second = w.lots("dip").values()
    assert first["steps"] == second["steps"] == 1 and first["t"] < second["t"]
    assert first["usd"] == pytest.approx(250, abs=3) and second["usd"] == pytest.approx(250, abs=5)
    assert {x["coin"] for x in w.bot.lots.values()} == {"BTC", "ETH", "SOL"}
    assert w.total() == pytest.approx(1000, abs=1)


def test_no_dip_without_a_strong_sol(world):
    w = world()
    w.api.rise["SOL"] = 0.0
    dip(w, OTHERS).go(600, every=20).go(960, every=5)
    assert any(w.bot.heard["last"]) and not w.lots("dip") and not w.heard("ood dip")


def test_dips_and_trend_wait_for_the_quick_crashes(world):
    w = dip(world(), minute=-300).go(3)
    assert w.lots("trend") and not w.lots("dip")
    w.say("sell", "yes")
    w.go(6)
    assert w.bot.lots == {}
    w.bot.day = 0
    w.api.fall(["BTC", "DOGE"], 8, 10, -0.05)            # Bitcoin and DOGE crash while the others dip
    w.bot.pause["trend"] = START + 25 * 60               # hold the trend back until the crash is bought
    w.go(24)
    assert set(w.lots("quick")) == {"DOGE"}
    until = (w.lots("quick")["DOGE"]["due"] - START) / 60
    w.go(60)
    assert w.lots("trend") and not any(x["tokens"] for x in w.lots("trend").values())
    assert "the quick crashes come first" in json.dumps(w.bot.lots)
    if w.bot.big["due"] > START + until * 60:
        until = (w.bot.big["due"] - START) / 60
    w.go(until + 2)
    assert not w.lots("quick") and w.lots("trend") and all(x["tokens"] for x in w.lots("trend").values())


def test_the_second_half_of_a_crash_call_is_reserved(world):
    w = world()
    w.bot.now = {c: w.api.at(c, int(START // 60)) for c in w.api.rise}
    b = w.bot
    half = b.lot("crash", "SOL", 0.0, due=9e9, later=9e9, until=9e9, half=200.0) | dict(usd=200.0, todo=0)
    b.lots = {"crash 1": half}
    b.cash = 800.0

    def quick(n):
        return dict(t=0.0, due=9e9, high=1.0, usd=0.0, tokens=0, parts=0, todo=n, px=[1.0], live=False)

    one, two = quick(2), quick(4)                        # eighths of the money
    b.lots |= {"SOL": one, "ETH": two}
    assert b.split([("SOL", one), ("ETH", two)], 9) == {"SOL": 150.0, "ETH": 300.0}
    calls = b.lot("dip", "SOL", 0.0, due=9e9, steps=1, until=9e9)
    trend = b.lot("trend", "BTC", 0.0, due=P.NEVER) | dict(buy=500.0)
    b.lots = {"crash 1": b.lots["crash 1"], "dip 1": calls, "trend BTC": trend}
    assert b.split([("dip 1", calls), ("trend BTC", trend)], 9) == {"dip 1": 250.0, "trend BTC": 350.0}
    b.lots["crash 1"] |= dict(later=0, todo=1)           # its turn
    assert b.split([("crash 1", b.lots["crash 1"])], 9) == {"crash 1": 200.0}


def test_real_money_does_the_same_as_practice_money(world):
    def story(**q):
        w = dip(world(**q), minute=700)
        w.api.fall(["BTC", "ETH", "SOL"], 200, 25, -0.06)
        w.api.fall(["BTC", "ETH", "SOL"], 240, 400, 0.05)
        return w.go(190, every=30).go(260).go(500, every=20).go(6000, every=120)
    a, b = story(), story(live=True)
    a, c = ({(P.part(p), p["coin"], p["t"] // 60, p.get("missed")): p.get("result", 0) for p in q.bot.past}
            for q in (a, b))
    assert set(a) == set(c) and {k[0] for k in a} >= {"quick", "crash", "dip"} and c == pytest.approx(a, abs=0.004)
    b.say("sell", "off")
    b.go(6010)
    assert not b.bot.lots and b.chain.left() == [] and not b.bot.on
    assert sum(p.get("gain", 0) for p in b.bot.past) == pytest.approx(b.made(), abs=0.5)
    assert b.bot.cash == 1000                            # the practice account didn't move


def test_two_lots_of_sol_in_one_wallet(world):
    w = dip(world(live=True, sol=0.03)).go(600, every=20).go(960, every=5)
    trend, dips = w.bot.lots["trend SOL real"], next(iter(w.lots("dip").values()))
    assert w.chain.more_sol() == trend["tokens"] + dips["tokens"]
    dips["due"] = w.api.now
    w.go(963)
    assert not w.lots("dip") and w.chain.done("sell", "SOL")[0]["amount"] == dips["tokens"]
    assert w.chain.more_sol() == trend["tokens"]         # the other one is still there
    w.say("sell", "yes")
    w.go(966)
    assert not w.bot.lots and w.chain.left() == []


def test_a_sale_without_a_clear_answer_isnt_repeated(world):
    """There is more SOL in the wallet, so a second sale would be possible."""
    w = dip(world(live=True, sol=0.03)).go(600, every=20).go(960, every=5)
    dips, trend = next(iter(w.lots("dip").values())), w.bot.lots["trend SOL real"]
    for how in ("silent", "late", "cut after"):
        w.chain.how = {"SOL": [how]}
        dips["due"], before = w.api.now, len(w.chain.done("sell", "SOL"))
        w.go(963 + 4 * before)
        assert len(w.chain.done("sell", "SOL")) == before + 1 and not w.lots("dip")
        assert w.chain.more_sol() == w.bot.lots["trend SOL real"]["tokens"] == trend["tokens"]
        w.bot.lots["dip 1"] = dips = dips | dict(tokens=10 ** 8, swap=None)          # the next one
        w.chain.have[SOL] += 10 ** 8


@pytest.mark.parametrize("limit, dollars", [(60, 1000), (1000, 200), (300, 5000)])
def test_the_limit_holds_for_all_parts_together(world, limit, dollars):
    w = dip(world(live=True, limit=limit, dollars=dollars), minute=300)
    w.api.fall(["BTC", "ETH", "SOL"], 100, 3, -0.07)
    w.api.fall(REST, 100, 3, -0.02)
    most = 0.0
    for minute in range(20, 1000, 20):
        w.go(minute, every=1 if 100 < minute < 160 else 5)
        lost = -sum(p.get("gain", 0.0) for p in w.bot.past)
        most = max(most, dollars - w.chain.have[T.USDC] / 1e6 - lost)        # what its coins cost
    assert {P.part(x) for x in w.bot.lots.values()} == {"trend", "dip"} and w.heard("⚡ <b>Bought")
    assert 0.9 * min(limit, dollars) < most <= min(limit, dollars) * 1.03


def old_file(w, live):
    """A file from before the trader knew the plan."""
    x = json.loads(Path(w.path).read_text(encoding="utf-8"))
    for k in ("whole", "big", "day", "above", "heard", "peak"):
        del x[k]
    lots = {k: {f: v for f, v in lot.items() if f not in ("part", "coin")} for k, lot in x["lots"].items()
            if k in COINS}
    x |= dict(live=live, limit=100.0, address=w.chain.address, lots=lots)
    Path(w.path).write_text(json.dumps(x), encoding="utf-8")


def test_a_file_from_before_the_plan(world):
    w = world()
    w.say("plan", "off")
    w.api.fall(["BTC", "DOGE"], 5, 10, -0.05)
    w.go(30)
    old_file(w, live=False)
    w.bot = w.start()
    w.bot.hello()
    assert w.bot.whole and "DOGE" in w.bot.lots and w.heard("🆕") and w.heard("uses all of it from now on")
    w.sent.clear()
    w.bot = w.start()
    w.bot.hello()
    assert w.sent == [] and w.bot.whole                  # told once
    w.go(150)
    assert w.heard("Sold DOGE for") and w.lots("trend")
    old_file(w, live=True)                               # real money: nothing new without a yes
    w.bot = w.start()
    w.bot.hello()
    assert not w.bot.whole and w.bot.live and w.heard("stay off until you send /plan on")
    w.go(300, every=10)
    assert not w.chain.orders and not w.lots("trend")
    text, ((button,),) = w.bot.commands()["plan"]("on")
    assert "whole plan with real money, up to $100" in text and "expect clearly less" in text and not w.bot.whole
    assert button[1] == "/plan on yes" and "All four parts are on, with 🔴 real money" in w.say("plan", "on yes")
    w.go(310)
    assert {o["coin"] for o in w.chain.orders} == {"BTC", "ETH", "SOL"}


def test_the_plan_command(world):
    w = world().go(5)
    text, ((button,),) = w.bot.commands()["plan"]("")
    assert "All four parts are on</b> (practice money)" in text and button[1] == "/plan off"
    assert len(w.lots("trend")) == 3
    assert "Only quick crashes from now on. I sell BTC, ETH and SOL" in w.say("plan", "off")
    w.go(7)
    assert w.bot.lots == {} and w.bot.cash == pytest.approx(1000, abs=1) and len(w.heard("Trend: sold BTC")) == 1
    w.go(1500, every=60)
    assert w.bot.lots == {} and "only quick crashes (/plan)" in w.say("status")
    assert "All four parts are on, with practice money" in w.say("plan", "on")
    w.go(1505)
    assert len(w.lots("trend")) == 3
    w = world(live=True).go(5)
    text, ((button,),) = w.bot.commands()["plan"]("off")
    assert "I sell BTC, ETH and SOL of the trend part (real money) now" in text and w.bot.whole
    assert "I sell BTC, ETH and SOL" in w.say(*button[1][1:].split(" ", 1))
    w.go(8)
    assert w.chain.left() == [] and w.bot.lots == {} and w.bot.live and not w.bot.whole
    w = world()
    w.say("live", "30 yes")
    assert "needs at least $50" in w.say("plan", "on yes") and not w.bot.whole


def test_from_practice_to_real_money_and_back(world):
    w = world().go(5)
    assert len(w.lots("trend")) == 3
    assert "for the whole plan" in w.say("live", "400 plan")
    w.go(9)
    assert {k for k in w.bot.lots} == {"trend BTC real", "trend ETH real", "trend SOL real"}
    assert w.bot.cash == pytest.approx(1000, abs=1)      # the practice account waits in dollars
    assert "practice money" in w.heard("sold BTC for $1")[0] and "🔴 real money" in w.heard("bought BTC for $6")[0]
    text, ((button,),) = w.bot.commands()["practice"]("")
    assert "Then I sell BTC, ETH and SOL of the trend part (real money) now" in text and w.bot.live
    assert "with all four parts" in w.say(*button[1][1:].split(" ", 1)) and not w.bot.live
    w.go(13)
    assert set(w.bot.lots) == {"trend BTC", "trend ETH", "trend SOL"} and w.chain.left() == []
    assert "Real money: " in w.say("status") and "trend part" in w.say("status")


def test_only_quick_crashes_after_the_whole_plan(world):
    w = world(live=True).go(5)
    assert "I sell BTC, ETH and SOL of the trend part" in w.say("live", "1000 yes")
    w.go(8)
    assert not w.bot.lots and not w.bot.whole and w.chain.left() == []


def test_sell_and_off(world):
    w = world().go(5)
    text, buttons = w.bot.commands()["sell"]("")
    assert "the trend part buys again tomorrow" in text and [q[0][1] for q in buttons] == ["/sell yes", "/sell off"]
    w.say("sell", "yes")
    w.go(8)
    assert w.bot.lots == {} and w.bot.on
    w.go(1000, every=60)                                 # it does, after midnight
    assert len(w.lots("trend")) == 3
    assert "Off" in w.say("off")
    w.api.fall(["ETH"], 1000, 2 * 1440, -0.6)
    w.go(10 * 1440, every=120)                           # what falls is still sold, but nothing is bought
    assert set(w.bot.lots) == {"trend BTC", "trend SOL"} and w.bot.week["minutes"] < 1100
    assert "After that I'm off" in w.say("sell", "off")
    w.go(10 * 1440 + 3)
    assert w.bot.lots == {} and not w.bot.on
    w.go(12 * 1440, every=120)
    assert w.bot.lots == {}


def test_the_safety_stop_counts_what_it_holds(world):
    w = world(live=True, limit=400, dollars=400).go(5)
    w.bot.now = {c: 1.5 * p for c, p in w.bot.now.items()}
    w.bot.look_around(w.api.now)
    assert w.bot.on and w.bot.peak > 90
    bot = w.start()
    assert bot.fall() == 0.0 and bot.peak == w.bot.peak  # no prices yet: that's no loss
    w.bot.now = {c: 0.65 * p for c, p in w.bot.now.items()}
    assert w.bot.fall() > 100 and w.bot.on
    w.sent.clear()
    w.bot.look_around(w.api.now)
    assert not w.bot.on and len(w.heard("🛑 <b>Safety stop.</b>")) == 1
    w.say("on")
    w.bot.look_around(w.api.now)
    assert w.bot.on and w.bot.fall() == 0


def test_the_weekly_message_comes_while_the_trend_part_holds_coins(world, monkeypatch):
    monkeypatch.setattr(T.time, "localtime", T.time.gmtime)
    w = world().go(8 * 1440 + 5, every=120)
    assert w.lots("trend")
    w.sent.clear()
    w.bot.look_around(w.api.now)
    text, = w.sent
    assert "The crash trader is running" in text and "📈 Trend: It holds BTC" in text and "🌤" in text
    assert "💥 Crash meter: " in text and "🟢 Good dips: 0 of " in text and "trend part +$" in text


def test_the_status_of_every_part(world):
    w = dip(world()).go(600, every=20).go(960, every=5)
    text = w.say("status")
    assert "🟢 SOL, called" in text and "Sale on" in text and "📈 Trend: It holds BTC" in text
    assert "strongly rising coins fell hard" in text and "Practice account" in text
    w.api.down = True
    w.go(963)
    assert "/help" in w.say("status")


def test_trouble_in_the_slow_part(world):
    w = world()
    w.api.down = True
    w.bot.look_slowly(START)
    assert w.bot.pause["trend"] == START + 300 and not w.bot.lots
    w.api.down = False
    w.bot.look_slowly(START + 200)
    assert not w.bot.lots
    w.bot.daily, daily = lambda now: 1 / 0, w.bot.daily  # a mistake in the program must not stop the others
    w.bot.check(w.api.now)
    w.bot.look_slowly(START + 301)
    assert w.bot.pause["trend"] == START + 301 + 900 and w.bot.heard["hour"]
    w.bot.daily = daily
    w.bot.look_slowly(START + 1300)
    assert len(w.bot.lots) == 3


def test_no_answer_from_the_wallet_in_the_slow_part(world):
    w = world(live=True)
    w.chain.down = True
    w.bot.look_slowly(START)
    assert not w.bot.lots and w.bot.day == 0
    w.chain.down = False
    w.go(8)
    assert len(w.lots("trend")) == 3


def test_the_trend_part_never_doubles_a_purchase(world):
    """A swap without a clear answer at midnight: first find out what became of it."""
    w = world(live=True)
    w.chain.how = {"BTC": ["never"], "ETH": ["silent"], "SOL": ["cut after"]}
    w.go(10)
    assert {c: len(w.chain.done("buy", c)) for c in ("BTC", "ETH", "SOL")} == dict(BTC=1, ETH=1, SOL=1)
    assert sum(x["usd"] for x in w.bot.lots.values()) == pytest.approx(500, abs=1)
    w.bot.day = 0
    w.bot.lots["trend BTC real"]["swap"] = dict(side="buy", name="x", t=w.api.now, give=1, get=1, n=1, last=1, fee=0)
    assert w.bot.daily(w.api.now) is False


@pytest.mark.parametrize("seed", range(4))
def test_chaos(world, seed):
    """Whatever goes wrong: no coin is forgotten, the limit holds, and the money adds up."""
    dice = random.Random(seed)
    w = dip(world(live=True, limit=600, sol=dice.choice([0.03, 0.05])), minute=dice.randrange(-400, 900))
    for _ in range(3):
        t = dice.randrange(20, 1600)
        w.api.fall(["BTC", "ETH", "SOL", dice.choice(["DOGE", "PEPE"])], t, 25, -dice.uniform(0.03, 0.08))
        w.api.fall(["BTC", "ETH", "SOL"], t + 60, 500, dice.uniform(0, 0.06))
    kinds = ["fine", "fine", "silent", "late", "never", "failed", "refused", "cut before", "cut after"]
    w.chain.how = {c: [dice.choice(kinds) for _ in range(200)] for c in P.WALLET}
    for minute in range(5, 1800, 5):
        w.chain.down = dice.random() < 0.1
        w.api.down = dice.random() < 0.05
        if dice.random() < 0.02:
            w.bot = w.start()                            # someone closed the window and opened it again
        w.go(minute, every=dice.choice([1, 5, 5, 5]))
        for c in P.WALLET:
            mine = [x for k, x in w.bot.lots.items() if P.coin(k, x) == c]
            if not any(x.get("swap") for x in mine):
                held = w.chain.more_sol() if c == "SOL" else w.chain.have[P.WALLET[c][0]]
                assert sum(x["tokens"] for x in mine) == held
        assert sum(x["usd"] for x in w.bot.lots.values()) <= 600.01
    w.chain.down, w.api.down, w.chain.how = False, False, {}
    w.say("sell", "off")
    w.go(1830)
    assert w.bot.lots == {} and w.chain.left() == []
    assert {P.part(p) for p in w.bot.past} > {"trend"}
    assert sum(p.get("gain", 0) for p in w.bot.past) == pytest.approx(w.made(), abs=1)


def test_the_rules_are_the_ones_of_the_dip_caller():
    assert P.SIMPLE.market == 200 and P.SIMPLE.band == 0.25 and P.SIMPLE.only == ("BTC", "ETH", "SOL")
    assert (P.BIG.hold, P.BIG.wait, P.BIG.too_late) == (240, 10, 20) and (P.DIP.hold, P.DIP.part) == (72, 0.5)
    assert set(COINS) < set(P.WALLET) and P.WALLET["SOL"][0] == SOL and P.SHARE == 0.5


def test_shares_need_all_prices(world):
    w = world()
    w.api.candles = lambda *q, **k: []
    with pytest.raises(ConnectionError, match="daily prices of BTC are missing"):
        P.shares(w.api, START)
    with pytest.raises(SwapError):
        raise SwapError("x")
