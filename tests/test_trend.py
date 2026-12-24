"""Trend accounts (practice money): the bets match the research, and the accounts' money adds up."""
import json
import math
import threading
from pathlib import Path

import pytest

from memebot import trend as T

DAY = T.DAY
CASE = json.loads(Path(__file__).with_name("trend_prices.json").read_text(encoding="utf-8"))
TODAY = 20_800                       # day number used by the made-up prices below
NOW = TODAY * DAY + 600.0


# ---------- the bets ----------
def research():
    """Real Hyperliquid prices of 18 coins up to one day, with the bets the research code gave for them."""
    start, today = CASE["start"], CASE["today"]
    S = {}
    for c, x in CASE["coins"].items():
        candles = [[(start + i) * DAY, o, cl, v] for i, o, cl, v in x["candles"]]
        S[c] = T.Series(candles, start, today, x["first"], {int(d): f for d, f in x["funding"].items()})
    return S, today - start


@pytest.mark.parametrize("rule, name", [(T.RULE, "bets"), (T.SIMPLE, "simple")])
def test_bets_match_the_research(rule, name):
    S, i = research()
    got, parts = T.targets(S, i, rule)
    want = CASE[name]
    assert {c for c, w in got.items() if abs(w) > 1e-12} == set(want) and want
    for c, w in want.items():
        assert got[c] == pytest.approx(w, rel=1e-6), c
    assert set(parts["new"]) == (set(CASE["new"]) if name == "bets" else set())


def coin(path, start=TODAY - 99, first=None, volume=5e6, funding=None):
    """Series from a function day index -> price."""
    days = range(max(0, (first or start) - start), 100)
    return T.Series([[(start + i) * DAY, path(i), path(i + 1), volume] for i in days], start, TODAY, first, funding)


def rising(i):
    return 10 * 1.02 ** i * (1 + 0.02 * math.sin(i * 2.1))


def falling(i):
    return 10 * 0.98 ** i * (1 + 0.02 * math.sin(i * 2.9))


def market(**extra):
    """BTC, ETH, SOL and some more coins that wiggle without a trend."""
    S = {c: coin(lambda i, k=k: 100 * (1 + 0.03 * math.sin(i * 1.7 + k))) for k, c in enumerate(
        ("BTC", "ETH", "SOL", "AAA", "BBB", "CCC"))}
    S.update(extra)
    return S


def test_rising_coins_are_bought_and_falling_coins_bet_against():
    w, parts = T.targets(market(UP=coin(rising), DOWN=coin(falling)), 99)
    assert w["UP"] > 0.01 and w["DOWN"] < -0.01
    assert parts["new"] == {}
    assert sum(map(abs, w.values())) <= T.RULE.max_gross


def test_the_simple_version_only_holds_rising_big_coins():
    S = market(UP=coin(rising), BTC=coin(rising), ETH=coin(falling))
    w, _ = T.targets(S, 99, T.SIMPLE)
    assert w["BTC"] > 0.05 and w.get("ETH", 0) == 0 and "UP" not in w
    assert min(w.values()) >= 0 and sum(w.values()) <= 1
    down = {c: coin(falling) for c in ("BTC", "ETH", "SOL")}
    assert not any(T.targets(market(**down), 99, T.SIMPLE)[0].values())


def new_coin(age, rate=0.0001, **kw):
    f = {d: rate for d in range(TODAY - 3, TODAY)}
    return coin(lambda i: 5 * (1 + 0.05 * math.sin(i * 1.3)), first=TODAY - age, funding=f, **kw)


def test_new_coins_are_bet_against_with_the_same_money_in_the_big_three():
    w, parts = T.targets(market(NEW=new_coin(10)), 99)
    base, _ = T.targets(market(), 99)
    assert parts["new"]["NEW"] < 0 and w["NEW"] == pytest.approx(0.8 * parts["new"]["NEW"])
    added = sum(w[c] - base.get(c, 0) for c in T.RULE.hedge)
    assert added == pytest.approx(-w["NEW"], rel=1e-6)


@pytest.mark.parametrize("s", [
    new_coin(3), new_coin(64),                       # too new, no longer new
    new_coin(10, rate=-0.0001),                      # people betting on a fall already pay for it
    new_coin(10, volume=1e5),                        # hardly traded
])
def test_new_coins_left_alone(s):
    assert T.new_part(market(NEW=s), 99) == {}


def test_unknown_funding_means_no_bet():
    s = new_coin(10)
    s.funding.popitem()
    assert T.new_part(market(NEW=s), 99) == {}


# ---------- one account ----------
def test_buy_sell_and_turn_around():
    b = T.Book()
    b.trade("AAA", 10, 5.0)
    b.trade("AAA", -4, 6.0)
    assert b.pos["AAA"]["n"] == 6
    b.trade("AAA", -10, 7.0)
    assert b.pos["AAA"]["n"] == -4                                     # now a bet on a fall
    b.trade("AAA", 4, 8.0)
    assert b.pos == {}
    assert b.value({}) == pytest.approx(1000 + 4 * 1.0 + 6 * 2.0 - 4 * 1.0 - b.fees)


def test_small_changes_are_left_alone_and_unwanted_bets_closed():
    b = T.Book()
    px = {"AAA": 1.0, "BBB": 1.0, "CCC": 1.0}
    b.rebalance({"AAA": 0.10, "BBB": -0.10, "CCC": 0.005}, px)
    assert set(b.pos) == {"AAA", "BBB"}                                # 5 dollars is under the smallest order
    done = b.rebalance({"AAA": 0.11}, px)
    assert [c for c, _ in done] == ["BBB"] and set(b.pos) == {"AAA"}


def test_a_coin_that_disappears_is_closed_at_its_last_price():
    b = T.Book()
    b.rebalance({"GONE": 0.10}, {"GONE": 2.0})
    b.close_day(1, {"GONE": 1.5})
    b.rebalance({}, {})
    assert b.pos == {} and b.value({}) == pytest.approx(1000 - 25 - b.fees)


def test_plain_coins_are_never_bought_with_borrowed_money():
    b = T.Book(T.SIMPLE)
    b.rebalance({"BTC": 0.6, "ETH": 0.4}, {"BTC": 1.0, "ETH": 1.0})
    b.rebalance({"BTC": 0.5, "SOL": 0.5}, {"BTC": 1.2, "ETH": 0.7, "SOL": 1.0})
    assert b.cash >= 0 and set(b.pos) == {"BTC", "SOL"}


def test_wide_gaps_between_buyers_and_sellers_cost_more():
    b = T.Book()
    assert b.trade("AAA", 10, 5.0) == pytest.approx(50 * 0.0010)       # the tested cost is the least it pays
    assert b.trade("AAA", 10, 5.0, spread=0.0001) == pytest.approx(50 * 0.0010)
    assert b.trade("AAA", 10, 5.0, spread=0.004) == pytest.approx(50 * 0.00445)


# ---------- both accounts, day by day ----------
class FakeApi:
    """Same calls as the real price API, made-up prices."""

    def __init__(self, S, rate=0.0):
        self.S, self.rate, self.fail, self.calls, self.spread = S, rate, False, 0, {}
        self.before = 10.0                                             # BTC's price in the time before these days
        self.px = {c: s.c[99] for c, s in S.items()}

    def coins(self, tries=6):
        if self.fail:
            raise ConnectionError("no internet")
        return dict(self.px)

    def candles(self, c, start, now):
        self.calls += 1
        s = self.S[c]
        old = [[d * DAY, self.before, self.before, 5e6] for d in range(start, s.start)]
        return old + [[(s.start + i) * DAY, s.o[i], s.c[i], s.v[i]] for i in range(100) if s.o[i]]

    def funding(self, c, since, now):
        return [[h * 3600.0, self.rate] for h in range(math.ceil(since / 3600), int(now // 3600) + 1)]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(accounts, price api, messages sent, clock): BTC and UP rise, ETH falls, NEW is 10 days old."""
    clock = [NOW]
    monkeypatch.setattr(T.time, "time", lambda: clock[0])
    small = {f"X{k}": coin(lambda i, k=k: 3 * (1 + 0.03 * math.sin(i * 1.9 + k)), volume=2e5) for k in range(40)}
    api = FakeApi(market(UP=coin(rising), BTC=coin(rising), ETH=coin(falling), NEW=new_coin(10), **small))
    sent = []
    return T.TrendAccount(send=sent.append, path=str(tmp_path / "acc.json"), api=api), api, sent, clock


def test_the_first_day(world, tmp_path):
    a, api, sent, _ = world
    assert a.daily(NOW) is True
    S, i = a.load(NOW)
    for k, rule in (("full", T.RULE), ("simple", T.SIMPLE)):
        b, want = a.books[k], T.targets(S, i, rule)[0]
        for c, p in b.pos.items():                                     # every bet has the wanted size
            assert p["n"] * api.px[c] / 1000 == pytest.approx(want[c], rel=0.012), c
        assert {c for c, w in want.items() if abs(w) * 1000 > rule.min_order * 1.01} <= set(b.pos)
        assert b.value(api.px) == pytest.approx(1000 - b.fees) and b.fees > 0
    simple = a.books["simple"]
    assert "BTC" in simple.pos and not {"ETH", "UP", "NEW"} & set(simple.pos) and simple.cash > 0
    assert a.books["full"].pos["NEW"]["n"] < 0
    assert len(sent) == 1 and "practice money" in sent[0] and "NEW🆕" in sent[0] and "started" in sent[0]
    n = api.calls
    assert a.daily(NOW + 3600) is False and api.calls == n             # once a day only
    b = T.TrendAccount(path=str(tmp_path / "acc.json"), api=api)       # a restart keeps everything
    assert (b.day, b.new, b.t_fund, b.btc0) == (a.day, a.new, a.t_fund, a.btc0)
    assert {k: x.saved() for k, x in b.books.items()} == {k: x.saved() for k, x in a.books.items()}


def test_the_simple_version_holds_nothing_while_the_market_falls(world, tmp_path):
    a, api, sent, clock = world
    api.before = 1000.0                                                # BTC rises, but it was far higher before
    a.daily(NOW)
    assert a.market(NOW) == pytest.approx(-0.56, abs=0.01) and a.above == a.market(NOW)
    assert not a.books["simple"].pos and a.books["simple"].cash == 1000 and "BTC" in a.books["full"].pos
    assert "All in dollars: the market is falling (BTC is 56% below its 200-day average)" in sent[0]
    b = T.TrendAccount(path=str(tmp_path / "acc.json"), api=api)
    assert b.above == a.above and "the market is falling" in b.status()
    api.before, clock[0] = 10.0, NOW + DAY                             # a rising market: it buys
    a.daily(clock[0])
    assert "BTC" in a.books["simple"].pos and "Holds: BTC" in sent[1]
    api.before, clock[0] = 1000.0, NOW + 2 * DAY                       # and it sells when the market turns
    a.daily(clock[0])
    assert not a.books["simple"].pos and "the market is falling" in sent[2]


def test_files_of_the_first_version_can_still_be_read(world, tmp_path):
    a, api, _, _ = world
    a.daily(NOW)
    f = tmp_path / "acc.json"
    x = json.loads(f.read_text(encoding="utf-8"))
    del x["above"]
    f.write_text(json.dumps(x), encoding="utf-8")
    b = T.TrendAccount(path=str(f), api=api)
    assert b.day == a.day and b.above is None and "Holds: BTC" in b.status()


def test_no_trades_without_bitcoins_long_history(world):
    a, api, sent, _ = world
    real = api.candles
    api.candles = lambda c, start, now: real(c, max(start, TODAY - 99), now)
    with pytest.raises(ConnectionError):
        a.daily(NOW)
    assert not a.books["full"].pos and a.day is None and not sent


def test_the_next_day_reports_the_change(world):
    a, api, sent, clock = world
    a.daily(NOW)
    first = a.books["full"].value(api.px)
    clock[0] += DAY
    api.px.update(UP=api.px["UP"] * 1.05, BTC=api.px["BTC"] * 0.98)
    gain = sum(p["n"] * (api.px[c] - p["last"]) for c, p in a.books["full"].pos.items())
    assert a.daily(clock[0]) is True and len(a.books["full"].curve) == 2
    assert f"({gain / first:+.1%} since the last update" in sent[1] and "holding BTC since the start: -2.0%" in sent[1]


def test_funding_is_charged_by_the_hour(world):
    a, api, _, clock = world
    a.daily(NOW)
    api.rate, clock[0] = 0.0001, NOW + 10 * 3600
    b = a.books["full"]
    cash = b.cash
    paid = a.charge_funding(a.funding_due(clock[0]), clock[0], api.px)
    assert paid == pytest.approx(sum(p["n"] * p["last"] for p in b.pos.values()) * 0.0001 * 10)
    assert b.cash == pytest.approx(cash - paid) and b.funding == pytest.approx(-paid)
    assert a.funding_due(clock[0])["UP"] == 0                          # not charged twice


def test_a_coin_nobody_traded_yet_today_is_kept(world):
    a, api, _, _ = world
    want = T.targets(*a.load(NOW))[0]
    api.S["UP"].v[99] = 0.0
    real = api.candles
    api.candles = lambda c, *k: real(c, *k)[:-1] if c == "UP" else real(c, *k)
    S, i = a.load(NOW)
    assert S["UP"].o[i] == api.px["UP"]
    assert T.targets(S, i)[0]["UP"] == pytest.approx(want["UP"], rel=0.1)


def test_no_trades_when_prices_are_missing(world):
    a, api, sent, _ = world
    real = api.candles

    def broken(c, *k):
        if c.startswith("X"):
            raise ConnectionError("x")
        return real(c, *k)
    api.candles = broken
    with pytest.raises(ConnectionError):
        a.daily(NOW)
    assert not a.books["full"].pos and a.day is None and not sent and not a.busy


def test_connection_trouble_is_reported_and_retried(world, monkeypatch):
    a, api, _, _ = world
    api.fail = True
    stop, waits = threading.Event(), []
    monkeypatch.setattr(stop, "wait", lambda s: (waits.append(s), stop.set()))
    a.run(stop)
    assert waits == [600.0] and "no internet" in a.status() and "10 minutes" in a.status()


def test_commands(world):
    a, api, _, _ = world
    assert "4 minutes" in a.command("")
    assert "off" in a.command("off") and a.on is False
    a.command("on")
    a.daily(NOW)
    text = a.command("")
    assert "Full version: $" in text and "Simple version: $" in text and "practice money" in text
    assert "Holds: BTC" in text and "the rest in dollars" in text
    assert "500" in a.command("reset 500") and a.books["simple"].value({}) == 500 and not a.books["full"].pos
    assert "Usage" in a.command("reset 5") and "Usage" in a.command("reset abc")
    assert "/trend" in a.command("what")


@pytest.mark.parametrize("text", ["{oops", "[]", '{"on": true, "books": {}}'])
def test_a_broken_file_does_not_stop_the_bot(tmp_path, text):
    f = tmp_path / "acc.json"
    f.write_text(text, encoding="utf-8")
    a = T.TrendAccount(path=str(f), api=object())
    assert a.books["full"].value({}) == 1000 and a.day is None and Path(str(f) + ".bad").exists()


def test_price_api_reads_the_exchange_format():
    class R:
        def __init__(self, j, code=200):
            self.j, self.status_code = j, code

        def json(self):
            return self.j

    class S:
        def __init__(self, answers):
            self.answers, self.asked = answers, []

        def post(self, url, json, timeout):
            self.asked.append(json)
            return self.answers.pop(0)

    meta = [{"universe": [{"name": "BTC"}, {"name": "OLD", "isDelisted": True}, {"name": "NEW"}]},
            [{"midPx": "50000.5", "markPx": "50000", "impactPxs": ["49990.5", "50010.5"]}, {"markPx": "1"},
             {"midPx": None, "markPx": "0.25", "impactPxs": None}]]
    page = [{"time": 1000 * k, "fundingRate": "0.0001"} for k in range(500)]
    s = S([R({}, 429), R(meta), R([{"t": 1000 * DAY, "o": "1", "c": "2", "v": "3"}]), R(page), R(page[:1])])
    api = T.Hyperliquid(session=s, gap=0)
    assert api.coins() == {"BTC": 50000.5, "NEW": 0.25}                # tried again after "too many requests"
    assert api.spread["BTC"] == pytest.approx(0.0002, rel=1e-3) and api.spread["NEW"] == 0
    assert api.candles("BTC", 5, 6 * DAY) == [[DAY, 1.0, 2.0, 6.0]]
    assert len(api.funding("BTC", 0, 9e5)) == 501
    assert s.asked[-1]["startTime"] == 499_001
    with pytest.raises(ConnectionError):
        T.Hyperliquid(session=S([R({}, 500)] * 6), gap=0).coins()
