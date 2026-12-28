"""Quick crashes: the calls match the research, and the practice money adds up at real swap prices."""
import json
import math
from pathlib import Path

import pytest

from memebot import dipcaller
from memebot import quick as Q
from memebot.telegram import split_message

CASE = json.loads(Path(__file__).with_name("quick_prices.json").read_text(encoding="utf-8"))
CALL = CASE["call"]                          # the minute in which SOL's crash of 2026-02-06 reached the limit
SEEN = (CALL + 1) * 60.0                     # that minute is over
SYMBOL = {mint: c for c, (mint, _) in Q.COINS.items()} | {Q.USDC: "USDC"}


def price(c: str, k: int) -> float:
    """The price of a coin at the end of the minute k minutes after the call of SOL."""
    if x := CASE["coins"].get(c):
        return x["m"][CALL + k - CASE["minute0"]]
    return 100 * price("BTC", k) / price("BTC", -100)


class Prices:
    """Answers like the exchange did, up to one moment. Nothing newer ever gets out. Other coins move like Bitcoin."""

    def __init__(self, btc=50_000.0):
        self.now, self.down, self.btc, self.wrong = 0.0, set(), btc, {}     # btc: its price on all days before
        self.no_days = False

    def at(self, c, m):
        return self.wrong.get((c, m - CALL), price(c, min(m - CALL, 199)))

    def prices(self, tries=5):
        if self.down:
            raise ConnectionError("KuCoin: HTTP 503")
        return {c: (self.at(c, int(self.now // 60) - 1),) * 2 for c in (*Q.COINS, "BTC")}

    def candles(self, c, kind, start, now, tries=5):
        if c in self.down or kind == "1day" and self.no_days:
            raise ConnectionError("KuCoin: HTTP 503")
        now = min(now, self.now)
        if kind == "1day":
            return [[d * 86400, self.btc, self.btc, 1.0] for d in range(int(start // 86400), int(now // 86400) + 1)]
        if kind == "1hour":
            h = CASE["coins"].get(c, {}).get("h") or [100.0, 101.0] * 378
            q = [[(CASE["hour0"] + k) * 3600, h[k], h[min(k + 1, len(h) - 1)], 1.0] for k in range(len(h))]
            return [x for x in q if start <= x[0] < now]
        first = max(CASE["minute0"], math.ceil(start / 60))
        return [[m * 60, 1.0, self.at(c, min(m, int(now // 60) - 1)), 1.0] for m in range(first, math.ceil(now / 60))]


class Offers:
    """Jupiter's offers: the exchange price, a bit worse in both directions. dearer: how much later the pools fall."""

    def __init__(self, api):
        self.api, self.cost, self.dearer, self.silent, self.asked = api, 0.0005, {}, False, []

    def offer(self, give, get, amount, tries=2):
        give, get = SYMBOL[give], SYMBOL[get]
        self.asked.append((give, get))
        if self.silent:
            return None
        c = give if get == "USDC" else get
        px, unit = self.api.at(c, int(self.api.now // 60) - 1) * (1 + self.dearer.get(c, 0.0)), 10 ** Q.COINS[c][1]
        if give == "USDC":
            return int(amount / 1e6 / px * (1 - self.cost) * unit)
        return int(amount / unit * px * (1 - self.cost) * 1e6)


class Crash:
    lot = None


@pytest.fixture
def world():
    api, sent = Prices(), []
    calls = Q.QuickCrashes(send=sent.append, path=None, api=api, swaps=Offers(api), crash=Crash())

    def at(minutes: float, bot=None):
        """The check so many minutes after SOL's crash was seen."""
        api.now = SEEN + minutes * 60 + 2
        sent[:] = []
        (bot or calls).check(api.now)
        return list(sent)
    return calls, api, at


def test_the_depths_match_the_research(world):
    calls, api, _ = world
    api.now = SEEN + 60 * 60
    for c, x in CASE["deep"].items():
        calls.load(c, api.now)
        for k, deep in x.items():
            assert calls.depth(c, CALL + int(k))[0] == pytest.approx(deep, abs=2e-3), (c, k)


def exchange(c: str, bought: list, sold: int) -> float:
    """What the exchange prices made of it, 0.1% cost per swap."""
    return sum(price(c, sold) * 0.999 / (price(c, k) * 1.001) for k in bought) / len(bought) - 1


def buying(c: str) -> str:
    """The link to the swap: with addresses, never with names."""
    return f'href="https://jup.ag/swap?sell={Q.USDC}&amp;buy={Q.COINS[c][0]}"'


# eighths of the money: SOL fell 8.1% (one), 10.9% (two) and 16.5% (four, but three were left), DOGE 9.4% and 11.7%
SOL, DOGE = exchange("SOL", [0, 1, 1, 6, 6, 6], 90), exchange("DOGE", [1, 6], 91)


def test_the_real_crash_minute_by_minute(world):
    calls, api, at = world
    heard = {k: t for k in range(-15, 110) if (t := at(k))}
    # SOL first, a minute later more SOL and Dogecoin, then more of both: that was all the money
    assert list(heard) == [0, 1, 6, 90, 91] and [len(t) for t in heard.values()] == [1, 2, 1, 1, 1]
    text = heard[0][0]
    assert "QUICK CRASH: buy SOL now" in text and Q.clock(SEEN + 5400) in text and "I call again to buy more" in text
    assert f"now {Q.usd(price('SOL', 0))}: <b>an eighth</b> of your money" in text
    assert Q.TESTED[1] in text and Q.TESTED[2] not in text and "leave this one out" in text
    assert f"below <b>{Q.usd(price('SOL', 0) * 1.01)}</b>" in text and buying("SOL") in text
    buy, more = heard[1]
    assert "buy DOGE now" in buy and buying("DOGE") in buy and buying("SOL") not in buy
    assert "SOL fell further: buy more" in more and Q.TESTED[2] in more and buying("SOL") in more
    assert f"now {Q.usd(price('SOL', 1))}: <b>a quarter</b> of your money" in more
    assert "SOL and DOGE fell further: buy more" in heard[6][0] and Q.TESTED[2] + "; " + Q.TESTED[4] in heard[6][0]
    assert f"now {Q.usd(price('SOL', 6))}: <b>three eighths</b> of your money" in heard[6][0]
    assert f"now {Q.usd(price('DOGE', 6))}: <b>an eighth</b> of your money" in heard[6][0]
    assert {x["coin"]: x["result"] for x in calls.past} == pytest.approx(dict(SOL=SOL, DOGE=DOGE), rel=1e-6)
    assert [x["parts"] for x in calls.past] == [6, 2] and SOL > 0.11 and DOGE > 0.09 and calls.lots == {}
    text = heard[90][0]
    assert "✅" in text and "90 minutes are over: sell SOL now" in text and f"<b>{SOL:+.1%}</b>" in text
    assert f"jup.ag/swap?sell={Q.COINS['SOL'][0]}&amp;buy={Q.USDC}" in text
    assert f"SOL bought at {Q.names(Q.usd(price('SOL', k)) for k in (0, 1, 6))}, now " in text
    assert "2 of 2 won" in heard[91][0] and "(2 bought)" in heard[91][0]


def test_the_practice_money(world):
    calls, api, at = world
    keep = 0.9995                                        # one swap at the offer of that moment
    for k in range(-15, 10):
        at(k)
    assert {c: x["usd"] for c, x in calls.lots.items()} == pytest.approx(dict(SOL=750, DOGE=250))
    assert calls.cash == pytest.approx(0) and (calls.used(), calls.used("SOL"), calls.used("DOGE")) == (8, 6, 2)
    tokens = {"SOL": sum(125 * n * keep / price("SOL", k) for k, n in ((0, 1), (1, 2), (6, 3))),
              "DOGE": sum(125 * keep / price("DOGE", k) for k in (1, 6))}
    assert {c: x["tokens"] / 10 ** Q.COINS[c][1] for c, x in calls.lots.items()} == pytest.approx(tokens)
    for k in range(10, 92):
        at(k)
    back = [tokens["SOL"] * price("SOL", 90) * keep, tokens["DOGE"] * price("DOGE", 91) * keep]
    assert calls.cash == pytest.approx(sum(back)) and calls.cash > 1100 and f"${calls.cash:,.2f}" in calls.status()
    assert [x["real"] for x in calls.past] == pytest.approx([back[0] / 750 - 1, back[1] / 250 - 1])


def test_all_the_money_in_use(world):
    calls, api, at = world
    at(-15)
    calls.lots["PEPE"] = dict(t=SEEN - 1200, due=SEEN + 4200, high=5.0, usual=0.01, since=9, steps=3, px=[100.0] * 6,
                              parts=6, usd=750.0, tokens=int(7.5e4), todo=0, limit=101.0, until=0.0, deep=20.0, each=4)
    calls.cash = 250.0
    heard = {k: t for k in range(-14, 30) if (t := at(k))}
    assert list(heard) == [0, 1] and "<b>an eighth</b>" in heard[1][0]           # it wanted a quarter
    assert calls.lots["SOL"]["usd"] == 250 and calls.cash == 0 and calls.used() == 8
    assert dict(t=SEEN + 60, coin="DOGE", missed="money") in calls.past and "all the money was in use" in calls.status()


def test_no_more_buys_in_the_last_half_hour(world):
    calls, api, at = world
    for k in range(-15, 1):
        at(k)
    calls.lots["SOL"]["t"] -= 3600
    assert "buy DOGE now" in at(1)[0] and len(calls.lots["SOL"]["px"]) == 1


def test_a_falling_market_is_called_too(world):
    calls, api, at = world
    api.btc = 90_000.0
    at(-15)
    assert "buy SOL now" in at(0)[0] and calls.lots["SOL"]["usd"] == 125 and calls.market(api.now) < -0.2


@pytest.mark.parametrize("fall, eighths", [(0.03, 1), (0.099, 1), (0.1, 2), (0.149, 2), (0.15, 4), (0.6, 4)])
def test_the_bigger_the_fall_the_more_money(fall, eighths):
    assert Q.size(fall) == eighths and eighths in Q.TESTED and eighths in Q.EIGHTHS


@pytest.mark.parametrize("price, eighths", [(90.2, 1), (89.8, 2), (85.2, 2 * 2), (84.8, 6)])   # the last two: two steps
def test_the_fall_counts_in_percent(world, price, eighths):
    calls, api, at = world
    api.wrong = {("ZEC", k): 100.0 if k < 0 else price for k in range(-130, 60)}
    at(-15)
    text, = at(0)
    assert f"{Q.usd(price)}: <b>{Q.EIGHTHS[eighths]}</b> of your money" in text and calls.used("ZEC") == eighths
    assert "buy ZEC and SOL now" in text and ("leave this one out" in text) == (eighths == 1)    # SOL: an eighth


def test_a_call_of_the_version_before_goes_on(world):
    """It knew no sizes: one entry was a quarter of the money. Its call is bought further and sold as usual."""
    calls, api, at = world
    at(0)
    lot = calls.lots["SOL"]
    del lot["each"]
    lot |= dict(usd=250.0, tokens=2 * lot["tokens"])
    calls.cash = 750.0
    assert "SOL fell further: buy more" in " ".join(at(1)) and calls.lots["SOL"]["usd"] > 400
    assert "SOL, called" in calls.status()
    heard = [t for k in range(2, 95) for t in at(k)]
    assert any("SOL bought at" in t for t in heard) and calls.lots == {} and calls.cash > 1080


def test_never_more_than_three_quarters_in_one_coin(world):
    calls, api, at = world
    api.wrong = {(c, k): 100.0 if k < 0 else low for c, low in (("NEAR", 79.0), ("HYPE", 79.0), ("ZEC", 77.0))
                 for k in range(-130, 60)}
    at(-15)
    text, = at(0)
    assert "• <b>ZEC</b> -23" in text and "<b>three quarters</b> of your money" in text and Q.TESTED[4] in text
    assert "I call again to buy more" not in text and "leave this one out" not in text
    # the biggest fall gets six eighths, one more coin the last two, and there is nothing left for the third and SOL
    assert calls.used("ZEC") == 6 and calls.used() == 8 and calls.cash == pytest.approx(0) and len(calls.lots) == 2
    assert sorted(x["coin"] for x in calls.past if x.get("missed") == "money")[-1] == "SOL" and len(calls.past) == 2
    assert at(1) == at(2) == [] and calls.used() == 8


def test_bitcoin_itself_is_not_called(world):
    calls, api, at = world
    for k in range(-15, 60):
        assert not any("BTC" in text for text in at(k))
    assert calls.depth("BTC", CALL)[0] > 10 and "BTC" not in calls.last


def test_a_coin_that_crashes_alone_is_not_called(world):
    calls, api, at = world
    api.wrong = {("BTC", k): price("BTC", -100) for k in range(-90, 100)}                # Bitcoin doesn't move
    assert not any(at(k) for k in range(-15, 40)) and calls.lots == {} and calls.last == {}
    assert "Bitcoin 0.0." in calls.status()


def test_hands_off_a_coin_that_falls_four_times_as_far_as_the_others(world):
    """The middle one of the others is 5.9% (ETH) to 7.2% (DOGE) below its high when SOL is called, and falls on."""
    calls, api, at = world
    api.wrong = {("ZEC", k): 100.0 if k < 0 else 60.0 if k < 20 else 88.0 for k in range(-130, 120)}
    at(-15)
    assert "buy SOL now" in at(0)[0] and "ZEC" not in calls.last
    assert calls.alone("ZEC", CALL, math.log(100)) and not calls.alone("SOL", CALL, calls.lots["SOL"]["high"])
    heard = [t for k in range(1, 20) for t in at(k)]
    assert heard and not any("ZEC" in t for t in heard) and calls.lots.keys() == {"SOL", "DOGE"}
    at(20)                                               # still a crash, but not four times as deep any more
    assert calls.past == [dict(t=SEEN + 1200, coin="ZEC", missed="money")]


def test_no_more_of_a_coin_that_goes_on_falling_alone(world):
    calls, api, at = world
    at(-15)
    assert at(0)
    api.wrong = {("SOL", k): price("SOL", 0) * 0.5 for k in range(1, 100)}               # it collapses, DOGE doesn't
    heard = [t for k in range(1, 90) for t in at(k)]
    assert not any("SOL" in t for t in heard) and len(calls.lots["SOL"]["px"]) == 1
    assert "sell SOL now" in at(90)[0] and calls.past[0]["parts"] == 1
    assert calls.past[0]["real"] == pytest.approx(-0.5, abs=0.002) and calls.lots.keys() == {"DOGE"}


@pytest.mark.parametrize("silent, alone", [((), True), (("ETH", "DOGE", "SUI", "PEPE", "NEAR", "HYPE"), True),
                                           (("ETH", "DOGE", "SUI", "PEPE", "NEAR", "HYPE", "SOL"), False)])
def test_alone_with_few_prices(world, silent, alone):
    """It compares with the coins that KuCoin answers for, but Bitcoin by itself isn't enough."""
    calls, api, at = world
    api.wrong, api.down = {("ZEC", k): 100.0 if k < 0 else 60.0 for k in range(-130, 60)}, set(silent)
    at(-15)
    text = " ".join(at(0))
    assert ("buy ZEC" not in text and "ZEC" not in calls.last) == alone


def test_called_as_soon_as_bitcoin_falls_too(world):
    calls, api, at = world
    api.wrong = {("BTC", k): price("BTC", -100) for k in range(-90, 5)}
    heard = {k: t for k in range(-15, 6) if (t := at(k))}
    assert list(heard) == [5] and "buy SOL and DOGE now" in heard[5][0]
    assert {c: x["t"] for c, x in calls.lots.items()} == dict(SOL=SEEN + 300, DOGE=SEEN + 300)


def test_no_more_buys_when_bitcoin_has_recovered(world):
    calls, api, at = world
    at(-15)
    assert at(0)
    api.wrong = {("BTC", k): price("BTC", -100) for k in range(1, 60)}
    assert at(1) == at(6) == at(20) == [] and len(calls.lots["SOL"]["px"]) == 1


def test_solana_too_expensive_first(world):
    calls, api, at = world
    calls.swaps.dearer = dict(SOL=0.5)
    at(-15)
    assert "buy SOL now" in at(0)[0] and calls.lots["SOL"]["usd"] == 0 and calls.cash == 1000
    at(1)
    assert calls.lots["SOL"]["todo"] == 3 and calls.lots["DOGE"]["usd"] == 125
    calls.swaps.dearer = {}
    assert at(2) == [] and calls.lots["SOL"]["usd"] == 375 and calls.lots["SOL"]["todo"] == 0


def test_solana_stays_too_expensive(world):
    calls, api, at = world
    calls.swaps.dearer = {c: 0.5 for c in Q.COINS}
    heard = {k: t for k in range(-15, 95) if (t := at(k))}
    assert calls.cash == 1000 and "not bought, on Solana it stayed too expensive" in heard[90][0]
    assert [x["real"] for x in calls.past] == [None] * 2 and "at the real prices" not in heard[91][0]
    assert [x["result"] for x in calls.past] == pytest.approx([SOL, DOGE])                 # but the call itself counts


def test_jupiter_does_not_answer(world):
    calls, api, at = world
    calls.swaps.silent = True
    at(-15)
    at(0)
    assert calls.lots["SOL"]["tokens"] / 1e9 == pytest.approx(125 * 0.999 / price("SOL", 0))
    for k in range(1, 91):
        at(k)
    assert calls.past[0]["real"] == pytest.approx(SOL, abs=1e-3)


def test_one_wrong_price_is_no_crash(world):
    calls, api, at = world
    api.wrong = {("NEAR", -40): 130.0}                   # one minute 30% too high: the prices after it are normal
    assert at(-41) == [] and at(-39) == [] and calls.depth("NEAR", CALL - 39)[0] > 20 and calls.lots == {}
    assert at(-30) == [] and calls.past == []


def test_a_crash_call_is_open(world):
    calls, api, at = world
    for k in range(-15, 1):
        at(k)
    calls.crash.lot = dict(watch=False, due=SEEN + 200 * 60)
    for k in range(1, 90):
        at(k)
    text, = at(90)
    assert "keep SOL" in text and "sell it together with that one" in text and Q.clock(SEEN + 200 * 60) in text
    assert calls.lots["SOL"]["due"] == SEEN + 200 * 60 and calls.past == []
    assert "keep DOGE" in at(91)[0] and at(92) == at(150) == []
    calls.crash.lot = None
    assert "sell SOL and DOGE now" in at(200)[0] and calls.lots == {}


def test_a_watched_crash_call_changes_nothing(world):
    calls, api, at = world
    calls.crash.lot = dict(watch=True, due=SEEN + 200 * 60)
    for k in range(-15, 90):
        at(k)
    assert "sell SOL now" in at(90)[0]


@pytest.mark.parametrize("late,called", [(1, True), (4, True), (8, False), (60, False)])
def test_a_crash_while_the_bot_was_off(world, late, called):
    calls, api, at = world
    at(-20)
    texts = at(late)
    assert calls.last == dict(SOL=SEEN, DOGE=SEEN + 60)
    if called:                                           # one message for everything found
        assert len(texts) == 1 and "buy SOL and DOGE now" in texts[0] and "<b>three eighths</b> of" in texts[0]
        assert calls.lots["SOL"]["px"] == pytest.approx([price("SOL", late)] * 3)
        assert calls.lots["SOL"]["due"] == SEEN + 5400
    else:
        assert texts == [] and calls.lots == {} and "missed, the bot was off" in calls.status()
        assert dict(t=SEEN, coin="SOL", missed="off") in calls.past
    assert at(late + 0.1) == []


def test_a_new_bot_does_not_report_old_crashes(world):
    calls, api, at = world
    assert at(60) == [] and calls.past == [] and calls.lots == {}


def test_sold_at_the_price_of_that_time_if_the_bot_was_off(world):
    calls, api, at = world
    for k in range(-15, 8):
        at(k)
    asked = len(calls.swaps.asked)
    text, = at(150)
    assert "It was time to sell SOL and DOGE" in text and len(calls.swaps.asked) == asked
    for c, k in (("SOL", 91), ("DOGE", 92)):             # the closing price of the minute after
        assert f"now {Q.usd(price(c, k))}" in text


def test_no_connection_changes_nothing(world):
    calls, api, at = world
    at(-20)
    api.down = {*Q.COINS, "BTC"}
    with pytest.raises(ConnectionError):
        at(0)
    assert calls.checked == CALL - 20 and calls.lots == {}
    api.down = set()
    assert "buy SOL" in at(3)[0]                         # found afterwards


def test_a_coin_without_prices_does_not_stop_the_others(world):
    calls, api, at = world
    at(-14)
    api.down = {"SOL"}
    assert at(0) == [] and "buy DOGE now" in at(1)[0] and calls.minute["SOL"] == CALL - 14
    api.down = set()
    assert "buy SOL now" in at(2)[0]


def test_no_check_without_bitcoins_prices(world):
    calls, api, at = world
    at(-2)
    api.down = {"BTC"}
    with pytest.raises(ConnectionError, match="503"):
        at(0)
    assert calls.lots == {} and calls.minute["SOL"] == CALL - 2
    api.down = set()
    assert "buy SOL and DOGE now" in at(1)[0]            # nothing was missed


def test_yesterdays_average_is_good_enough(world):
    calls, api, at = world
    at(-20)                                              # before midnight
    above = calls.market(api.now)
    api.no_days = True
    assert "buy SOL now" in at(0)[0] and calls.market(api.now) == pytest.approx(above, abs=0.2) and above > 0


def test_a_restart_keeps_everything(world, tmp_path):
    _, api, at = world
    path = str(tmp_path / "quick_calls.json")

    def new():
        return Q.QuickCrashes(send=lambda x: None, path=path, api=api, swaps=Offers(api))
    a = new()
    for k in range(-15, 5):
        at(k, a)
    b = new()
    assert b.lots == json.loads(json.dumps(a.lots)) and (b.last, b.minute, b.on) == (a.last, a.minute, True)
    assert b.cash == a.cash and at(5, b) == []
    for k in range(6, 95):
        at(k, b)
    assert len(b.past) == 2 and new().cash == pytest.approx(b.cash)


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"on": true}', '{"on": true, "minute": 5}'])
def test_a_broken_file_does_not_stop_the_bot(tmp_path, text):
    path = tmp_path / "quick_calls.json"
    path.write_text(text, encoding="utf-8")
    assert Q.QuickCrashes(path=str(path), api=Prices()).cash == 1000
    assert (tmp_path / "quick_calls.json.bad").exists()


def test_a_long_call_can_be_read(world):
    calls, api, at = world
    at(-15)
    lot = dict(px=[100.0], high=5.0, since=59, limit=101.0, due=SEEN + 5400, steps=1)
    calls.lots = {c: lot | dict(each=each) for c, each in zip(Q.COINS, (1, 2, 4) * 3)}
    assert len(split_message(calls.call(dict.fromkeys([*Q.COINS][:4], 1)))) == 1
    coins, rest = split_message(calls.call(dict.fromkeys(Q.COINS, 1)))           # all eight at once, that's rare
    assert coins.count("👉") == 8 and rest.startswith("Your money") and "Sell all of it on" in rest
    assert all(x.count(f"<{tag}") == x.count(f"</{tag}>") for x in (coins, rest) for tag in "ab")


def test_commands(world):
    calls, api, at = world
    assert "Loading prices" in calls.command("")
    at(-1)
    text = calls.command("")
    assert "▶️ on" in text and "SOL 9.1, DOGE 7.7" in text and "$1,000.00" in text and "Finished calls" not in text
    assert "⏸ off" in calls.command("off") and not calls.on
    assert "▶️ on" in calls.command("on") and calls.on and calls.minute == {}
    at(0)
    assert "⚡ SOL, called" in calls.status() and "Sell on" in calls.status()
    assert "$500" in calls.command("reset 500") and calls.cash == calls.usd0 == 500 and calls.lots == {}
    assert calls.last == {"SOL": SEEN} and not any("SOL" in text for text in at(1))      # not called again
    for bad in ("reset x", "reset 1", "what"):
        assert "/quick" in calls.command(bad) and calls.command(bad).startswith("Us")


class Answer:
    status_code = 200

    def __init__(self, x):
        self.x = x

    def json(self):
        return self.x


def test_the_offers():
    asked = []

    class Session:
        def get(self, url, timeout, params):
            asked.append(params | {"at": url.split("/")[2]})
            return Answer(answers.pop(0))
    answers = [{"outAmount": "123"}, {"error": "x"}, {"outAmount": "7"}, {}, []]
    s = Q.Swaps(session=Session(), gap=0)
    assert s.offer(Q.USDC, Q.SOL_MINT, 250.7e6) == 123 and asked[0]["amount"] == 250700000
    assert s.offer(Q.USDC, Q.SOL_MINT, 1e6) == 7 and s.offer(Q.USDC, Q.SOL_MINT, 1e6) is None and answers == []
    assert [q["at"] for q in asked[1:3]] == ["api.jup.ag", "lite-api.jup.ag"]        # the old address as a backup


def test_the_rule_is_frozen():
    r = Q.RULE
    assert (r.steps, r.back, r.middle, r.usual, r.hold, r.more, r.parts, r.above, r.wait, r.cost, r.too_late) == (
        (10.0, 14.0, 18.0), 60, 3.0, 720, 90, 60, 8, 0.01, 10, 0.001, 5)
    assert (r.bitcoin, r.alone, r.sizes, r.most) == (3.0, 4.0, ((0.15, 4), (0.10, 2), (0.0, 1)), 6)
    assert all(32 <= len(mint) <= 44 and 4 <= digits <= 9 for mint, digits in Q.COINS.values())
    assert Q.LOOK_BACK + r.back + 30 < 1500 and "SOL" in Q.COINS and "BTC" not in Q.COINS


def test_the_dip_caller_knows_the_command():
    assert "/quick" in dipcaller.HELP and "quick" in [x for x, _ in dipcaller.MENU]
