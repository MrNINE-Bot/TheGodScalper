"""Good dips: the calls match the research, and the practice money adds up."""
import json
import math
import threading
from pathlib import Path

import pytest

from memebot import gooddip as G

HOUR, DAY = G.HOUR, G.DAY
CASE = json.loads(Path(__file__).with_name("dip_prices.json").read_text(encoding="utf-8"))
T = 20_800                                   # day number used by the made-up prices below
NOW = T * DAY + 5 * HOUR + 30.0


# ---------- real prices: the dip of 2026-08-23 ----------
class RealPrices:
    """Answers like the exchange did, up to one moment."""
    spread: dict = {}

    def __init__(self):
        self.at = CASE["hour1"]

    def coins(self):
        return sorted(CASE["coins"])

    def candles(self, c, kind, start, now):
        x = CASE["coins"][c]
        if c == "BTC" and kind == "1day" and start < CASE["start"] * DAY:            # its longer past
            o, day0 = CASE["btc"], int(CASE["hour1"] // 24) - len(CASE["btc"]) + 1
            return [[(day0 + i) * DAY, o[i], (o + [x["end"]])[i + 1], 1e7] for i in range(len(o))]
        if kind == "1hour":
            q = [[(CASE["hour0"] + k) * HOUR, o, o, 1.0] for k, o in enumerate(x["h"]) if o]
            return [y for y in q if start <= y[0] <= now]
        day0, o = CASE["start"] + x["day0"], x["o"]
        v = [0.0] * (len(o) - len(x["v"])) + [1000.0 * k for k in x["v"]]
        return [[(day0 + i) * DAY, o[i], (o + [x["end"]])[i + 1], v[i]] for i in range(len(o))]

    def prices(self, tries=5):
        k = self.at - CASE["hour0"]
        return {c: (x["h"][k], x["h"][k - 24]) for c, x in CASE["coins"].items() if x["h"][k] and x["h"][k - 24]}


def test_the_numbers_match_the_research():
    g = G.GoodDips(path=None, api=RealPrices())
    now = CASE["hour1"] * HOUR
    g.load(now)
    up, dipped = g.look(now, g.api.prices())
    assert set(up) == set(CASE["rising"]) and len(up) == 32
    for c, (score, fall) in CASE["rising"].items():
        assert up[c][0] == pytest.approx(score, abs=0.004) and up[c][1] == pytest.approx(fall, abs=0.02), c
    assert dipped == CASE["dipped"] and dipped[:5] == ["XRP", "SOL", "DOGE", "LINK", "PEPE"]


def test_missed_calls_are_found_at_the_same_hours():
    g = G.GoodDips(path=None, api=RealPrices())
    hour = CASE["hour1"]
    g.load(hour * HOUR)
    g.hour = CASE["hour0"] + 25 - 1
    found = g.look_back(hour + 1)
    assert [[k, int(t // HOUR), len(up), len(dipped)] for steps, t, up, dipped in found for k in steps] == CASE["found"]


def test_the_real_dip_hour_by_hour():
    sent, api = [], RealPrices()
    g = G.GoodDips(send=sent.append, path=None, api=api, solana=lambda px: {})
    first, last = CASE["hour0"] + 25, CASE["hour1"]
    g.hour, heard = first - 1, {}
    for hour in range(first, last + 1):
        api.at = hour
        g.check(hour * HOUR)
        if sent:
            heard[hour], sent[:] = list(sent), []
    (_, hour1, rising1, dipped1), (_, hour2, rising2, dipped2) = CASE["found"]
    assert list(heard) == [first, hour1, hour2] and all(len(x) == 1 for x in heard.values())
    assert "the market is rising" in heard[first][0] and "14% above" in heard[first][0]
    assert "first half" in heard[hour1][0] and f"{dipped1} of {rising1} strongly" in heard[hour1][0]
    assert "second half" in heard[hour2][0] and f"{dipped2} of {rising2} strongly" in heard[hour2][0]
    assert list(g.lots[1]["coins"]) == ["XRP", "SOL", "DOGE", "LINK", "PEPE"]
    assert "SOL itself is the simplest choice" in heard[hour2][0]


# ---------- a made-up market ----------
class Market:
    """12 coins that rise 2% a day and 20 that go nowhere (Bitcoin rises a little). `fall`: lost in 24 hours,
    `move`: afterwards."""

    def __init__(self):
        self.fall, self.spread, self.fail, self.now, self.move = {}, {}, False, NOW, {}
        self.up = [f"UP{k}" for k in range(12)]
        self.names = [*self.up, *(f"FLAT{k}" for k in range(18)), "SOL", "BTC"]

    def path(self, c, day):
        k = self.names.index(c)
        if c in self.up:
            return (k + 1) * 1.02 ** (day - T + 80) * (1 + 0.01 * math.sin(day * 2.1 + k))
        if c == "BTC":
            return 50_000 * 1.001 ** (day - T) * (1 + 0.02 * math.sin(day * 1.7))
        return (k + 1) * (1 + 0.03 * math.sin(day * 1.7 + k))

    def coins(self):
        if self.fail:
            raise ConnectionError("no internet")
        return list(self.names)

    def candles(self, c, kind, start, now):
        if self.fail:
            raise ConnectionError("no internet")
        if kind == "1hour":                              # nothing happens between the hourly checks
            a = self.prices()[c][1]
            return [[h * HOUR, a, a, 1.0] for h in range(math.ceil(start / HOUR), int(now // HOUR) + 1)]
        volume = 1e6 * (len(self.names) - self.names.index(c))
        return [[d * DAY, self.path(c, d), self.path(c, d + 1), volume] for d in range(int(start // DAY), T + 1)]

    def prices(self, tries=5):
        if self.fail:
            raise ConnectionError("no internet")
        return {c: (self.path(c, T) * (1 - self.fall.get(c, 0)) * (1 + self.move.get(c, 0)), self.path(c, T))
                for c in self.names}


@pytest.fixture
def world(tmp_path):
    sent, m = [], Market()
    g = G.GoodDips(send=sent.append, path=str(tmp_path / "dips.json"), api=m,
                   solana=lambda px: {c: f"mint{c}" for c in px if c in ("UP1", "UP2")})
    g.hour, g.told = int(NOW // HOUR) - 1, [True, 0.0]
    return g, m, sent


def test_quiet_market_no_call(world):
    g, m, sent = world
    assert g.check(NOW) is True and not sent and not g.lots
    assert g.check(NOW + 60) is False                                  # once an hour
    m.fall = dict.fromkeys(m.up[:4], 0.12)                             # a third of them, but fewer than 5
    assert g.check(NOW + HOUR) is True and not sent
    m.fall = dict.fromkeys(m.names[12:30], 0.12)                       # coins that weren't rising
    assert g.check(NOW + 2 * HOUR) is True and not sent


def test_first_half_then_second_half(world):
    g, m, sent = world
    m.fall = dict.fromkeys(m.up[:5], 0.12)
    g.check(NOW)
    assert len(sent) == 1 and "first half" in sent[0] and "5 of 12 strongly rising coins" in sent[0]
    assert list(g.lots[0]["coins"]) == m.up[:5] and g.lots[0]["usd"] == 500 == g.cash
    assert "UP1 <code>mintUP1</code>" in sent[0] and "UP0 -12%, now $" in sent[0] and "better leave it" in sent[0]
    m.fall = dict.fromkeys(m.up[1:8], 0.12)
    g.check(NOW + 5 * HOUR)
    assert len(sent) == 2 and "second half" in sent[1] and "7 of 12" in sent[1]
    assert list(g.lots[1]["coins"]) == m.up[1:6]                       # the 5 most traded dipped ones
    g.check(NOW + 6 * HOUR)
    assert len(sent) == 2                                              # not again within 3 days


def test_both_halves_at_once_use_all_the_money(world):
    g, m, sent = world
    m.fall = dict.fromkeys(m.up[:9], 0.12)
    g.check(NOW)
    assert len(sent) == 1 and "<b>GOOD DIP</b>" in sent[0] and "Use all of the money" in sent[0]
    assert g.cash == pytest.approx(0) and g.worth(m.prices()) == pytest.approx(1000 / 1.003)


def test_no_calls_while_bitcoin_is_below_its_long_average(world, monkeypatch):
    g, m, sent = world
    monkeypatch.setattr(G.time, "time", lambda: NOW)
    m.fall, m.move = dict.fromkeys(m.up[:9], 0.12), {"BTC": -0.3}
    g.check(NOW)
    assert len(sent) == 1 and "better not now" in sent[0] and "24% below" in sent[0] and not g.lots
    assert "Falling market" in g.status() and "No calls until" in g.status() and "A call needs" not in g.status()
    g.check(NOW + HOUR)
    assert len(sent) == 1                                              # said once
    m.move = {}
    g.check(NOW + 2 * HOUR)                                            # back above it: the call, but no new weather
    assert len(sent) == 2 and "GOOD DIP" in sent[1] and g.told == [False, NOW]
    g.day, g.hour = T + 3, int(NOW // HOUR) + 72
    m.fall = {}
    g.check(NOW + 73 * HOUR)
    assert len(sent) == 3 and "the market is rising" in sent[2] and g.told == [True, NOW + 73 * HOUR]


def test_the_first_message_of_a_new_bot(world):
    g, m, sent = world
    new = G.GoodDips(send=sent.append, path=None, api=m)
    new.check(NOW)
    assert len(sent) == 1 and "the market is rising" in sent[0] and "8% above" in sent[0]


def test_the_result_after_three_days(world, monkeypatch):
    g, m, sent = world
    monkeypatch.setattr(G.time, "time", lambda: NOW + 71 * HOUR)
    m.fall = dict.fromkeys(m.up[:5], 0.12)
    g.check(NOW)
    g.day, g.coins = T + 3, {}                                         # 3 days later nothing rises
    m.move = {"UP0": 0.10, "UP1": 0.10, "UP2": -0.05, "UP3": 0.0, "UP4": 0.05, "SOL": 0.02}
    g.hour = int(NOW // HOUR) + 70
    g.check(NOW + 71 * HOUR)
    assert len(sent) == 1 and "UP0" in g.status()                      # not yet
    g.check(NOW + 72 * HOUR)
    want = (1.04 * 0.997 / 1.003) - 1
    assert g.past[-1]["result"] == pytest.approx(want, abs=1e-6) and not g.lots
    assert g.cash == pytest.approx(1000 + 500 * want)
    assert "sell the coins" in sent[1] and f"{want:+.1%}" in sent[1] and "SOL itself: +2.0%" in sent[1]
    assert "1 finished call: 1 won" in sent[1] and "UP2 -5.0%" in sent[1]


def test_sold_at_the_price_of_that_hour_if_the_bot_was_off(world):
    g, m, sent = world
    m.fall = dict.fromkeys(m.up[:5], 0.12)
    g.check(NOW)
    g.day, g.coins, g.hour = T + 4, {}, int(NOW // HOUR) + 95
    m.move = {c: 0.5 for c in m.up}
    g.check(NOW + 96 * HOUR)
    assert g.past[-1]["coins"]["UP0"] == pytest.approx(1 / 0.88 - 1, abs=1e-3)     # the candle, not today's price


@pytest.mark.parametrize("hours, called", [(3, True), (20, False)])
def test_dips_while_the_bot_was_off(world, monkeypatch, hours, called):
    g, m, sent = world
    m.fall = dict.fromkeys(m.up[:9], 0.12)
    real = m.candles

    def candles(c, kind, start, now):
        if kind != "1hour":
            return real(c, kind, start, now)
        a, b = m.prices()[c][::-1]
        q = [[h * HOUR, a if h * HOUR < NOW - hours * HOUR - HOUR else b, a, 1.0]
             for h in range(math.ceil(start / HOUR), int(now // HOUR) + 1)]
        return q
    m.candles = candles
    g.hour = int(NOW // HOUR) - 24
    g.check(NOW)
    assert len(sent) == 1 and bool(g.lots) is called
    if called:
        assert f"started {hours} hours ago, while I was off" in sent[0] and g.lots[0]["due"] == NOW + 72 * HOUR
    else:
        assert "You missed a good dip" in sent[0] and g.past[-1]["missed"] and "missed" in g.status()
        h = G.GoodDips(send=sent.append, path=None, api=m)             # a brand-new bot doesn't talk about old dips
        h.check(NOW)
        assert len(sent) == 2 and "the market is rising" in sent[1] and not h.lots and h.last[0] > 0


def test_no_connection_changes_nothing(world):
    g, m, sent = world
    m.fall = dict.fromkeys(m.up[:9], 0.12)
    m.fail = True
    with pytest.raises(ConnectionError):
        g.check(NOW)
    assert not sent and g.last == [0, 0] and g.hour < int(NOW // HOUR) and not g.busy
    m.fail = False
    assert g.check(NOW + 120) and len(sent) == 1                       # tried again within the same hour
    assert "UP0" in g.command("") and g.problem == ""


def test_a_few_missing_coins_are_fine_many_are_not(world):
    g, m, _ = world
    real, lost = m.candles, {"FLAT0", "FLAT1"}

    def candles(c, *k):
        if c in lost:
            raise ConnectionError("KuCoin: HTTP 500")
        return real(c, *k)
    m.candles = candles
    g.load(NOW)
    assert len(g.coins) == 30
    g.day = None
    lost.update(m.up)
    with pytest.raises(ConnectionError):
        g.load(NOW)


def test_trouble_is_reported_and_retried(world, monkeypatch):
    g, m, _ = world
    m.fail, stop, waits = True, threading.Event(), []
    monkeypatch.setattr(stop, "wait", lambda s: (waits.append(s), stop.set()))
    monkeypatch.setattr(G.time, "time", lambda: NOW)
    g.run(stop)
    assert waits == [180.0] and "no internet" in g.status()


def test_a_restart_keeps_everything(world, tmp_path):
    g, m, _ = world
    m.fall = dict.fromkeys(m.up[:5], 0.12)
    g.check(NOW)
    h = G.GoodDips(path=str(tmp_path / "dips.json"), api=m)
    assert (h.cash, h.hour, h.last, h.told, h.lots, h.past, h.on) == (
        g.cash, g.hour, g.last, g.told, g.lots, g.past, True) and len(h.lots) == 1


@pytest.mark.parametrize("text", ["{oops", "[]", '{"on": true}'])
def test_a_broken_file_does_not_stop_the_bot(tmp_path, text):
    f = tmp_path / "dips.json"
    f.write_text(text, encoding="utf-8")
    g = G.GoodDips(path=str(f), api=Market())
    assert g.cash == 1000 and g.lots == [] and Path(str(f) + ".bad").exists()


def test_commands(world, monkeypatch):
    g, m, _ = world
    monkeypatch.setattr(G.time, "time", lambda: NOW)
    assert "Loading" in g.command("")
    assert "off" in g.command("off") and g.on is False
    assert g.command("on") and g.on is True
    g.check(NOW)
    text = g.command("")
    assert "12 coins rise strongly, 0 of them" in text and "A call needs 5" in text and "$1,000.00" in text
    assert "500" in g.command("reset 500") and g.cash == 500 and g.hour == int(NOW // HOUR)
    assert "Usage" in g.command("reset 5") and "Usage" in g.command("reset abc") and "/gooddip" in g.command("what")


def test_prices_are_written_in_full():
    assert [G.usd(x) for x in (47052.4, 68.3, 1.5, 0.1925, 0.00001234)] == [
        "$47,052", "$68.30", "$1.500", "$0.1925", "$0.00001234"]


# ---------- the outside world ----------
class Answers:
    """A fake connection that gives the prepared answers one by one."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def get(self, url, params, timeout):
        self.asked.append((url, params))
        j, code = self.answers.pop(0), 200
        if isinstance(j, int):
            j, code = {}, j
        r = type("R", (), {"status_code": code})()
        r.json = lambda: j
        return r


def ok(data):
    return {"code": "200000", "data": data}


def test_kucoin_answers():
    ticker = [{"symbol": s, "last": p, "open": o, "buy": b, "sell": a} for s, p, o, b, a in (
        ("BTC-USDT", "50000", "49000", "49995", "50005"), ("BONK-USDT", "0.00001", "0.000011", None, None),
        ("NEW-USDT", "1", None, "1", "1"), ("TSLA-USDT", "1", "1", "1", "1"), ("ETH-BTC", "0.05", "0.05", "1", "1"))]
    new = {"assetClass": "CRYPTO", "marketStage": "NORMAL", "quoteCurrency": "USDT"}
    contracts = [{**new, "baseCurrency": "XBT"}, {**new, "baseCurrency": "1000BONK"}, {**new, "baseCurrency": "GONE"},
                 {**new, "baseCurrency": "TSLA", "assetClass": "STOCK"},
                 {**new, "baseCurrency": "NEW", "marketStage": "PRE_MARKET"}]
    s = Answers(429, ok({"ticker": ticker}), ok(contracts), ok({"ticker": ticker}),
                ok([["7200", "3", "4", "5", "2", "10", "35"], ["3600", "2", "3", "4", "1", "10", "25"]]), ok(None))
    k = G.KuCoin(session=s, gap=0)
    assert k.coins() == ["BONK", "BTC"]                                # tried again after "too many requests"
    px = k.prices()
    assert px["BTC"] == (50000.0, 49000.0) and "NEW" not in px and "ETH" not in px
    assert k.spread["BTC"] == pytest.approx(0.0001) and k.spread["BONK"] == 0
    assert k.candles("BTC", "1hour", 0, 9000) == [[3600, 2.0, 3.0, 25.0], [7200, 3.0, 4.0, 35.0]]
    assert k.candles("BTC", "1day", 0, 9000) == []
    with pytest.raises(ConnectionError):
        G.KuCoin(session=Answers(*[500] * 5), gap=0).prices()


def test_the_most_traded_coins():
    day = 20 * 86400
    volume = {"A": 9.0, "B": 5.0, "C": 7.0, "D": 1.0, "OLD": 100.0, "WIF": 3.0}      # dollars a day before today
    today = {"A": 1.0, "B": 9.0, "C": 8.0, "D": 0.5, "OLD": 50.0, "WIF": 0.1, "USDC": 99.0}

    class Market(G.KuCoin):
        def ask(self, url, tries=5, **q):
            if url.endswith("/contracts/active"):
                return [dict(assetClass="CRYPTO", quoteCurrency="USDT", baseCurrency=c) for c in ("USDC", *"ABCD")]
            if url.endswith("/allTickers"):
                return {"ticker": [dict(symbol=f"{c}-USDT", volValue=str(v)) for c, v in today.items()]
                        + [dict(symbol="A-BTC", volValue="999")]}
            c = q["symbol"][:-5]
            assert (q["type"], q["startAt"], q["endAt"]) == ("1day", day - 7 * 86400, day)
            return [[str(day - k * 86400), "1", "1", "1", "1", "1", str(volume[c])] for k in range(1, 8)]
    top, v = Market().most_traded(day + 5000, 2, ("WIF", "GONE"))
    assert top == ["A", "C"]                             # OLD has no futures contract
    assert v == {"A": 9.0, "B": 5.0, "C": 7.0, "D": 1.0, "WIF": 3.0}


def test_solana_addresses_only_for_the_real_coin():
    def token(symbol, price, verified=True, pool=1e6, mint="real"):
        return {"symbol": symbol, "usdPrice": price, "isVerified": verified, "liquidity": pool, "id": mint}
    s = Answers([token("$WIF", 1.01), token("WIF", 1.0, verified=False, mint="copy")],
                [token("PEPE", 3.0, mint="another coin")], [token("LINK", 20.0, pool=1e4, mint="no money in it")],
                {"message": "too many requests"}, [token("XRP", 1.0, mint="from the other address")],
                {"message": "too many requests"}, {"message": "too many requests"})
    got = G.on_solana({"WIF": 1.0, "SOL": 60.0, "PEPE": 1.0, "LINK": 20.0, "XRP": 1.0, "TRX": 1.0}, session=s, gap=0)
    assert got == {"WIF": "real", "SOL": G.SOL_MINT, "XRP": "from the other address"}
