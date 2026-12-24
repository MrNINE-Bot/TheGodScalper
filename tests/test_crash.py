"""Crash calls: the calls match the research, and the practice money adds up."""
import json
import math
import threading
from pathlib import Path

import pytest

from memebot import crash as C
from memebot import dipcaller

CASE = json.loads(Path(__file__).with_name("crash_prices.json").read_text(encoding="utf-8"))
CALL = CASE["call"]                          # the minute in which the crash of 2026-06-04 reached the limit
SEEN = (CALL + 1) * 60.0                     # that minute is over


class Prices:
    """Answers like the exchange did, up to one moment. Nothing newer ever gets out."""

    def __init__(self, coins=None, btc=50_000.0):
        self.now, self.asked, self.down, self.btc = 0.0, [], False, btc     # btc: its price on all days before
        self.coins = coins or CASE["coins"]

    def candles(self, c, kind, start, now, tries=5):
        self.asked.append((c, kind))
        if self.down:
            raise ConnectionError("KuCoin: HTTP 503")
        x, now = self.coins[c], min(now, self.now)
        if kind == "1day":
            return [[d * 86400, self.btc, self.btc, 1.0] for d in range(int(start // 86400), int(now // 86400) + 1)]
        step, first, p = (60, CASE["minute0"], x["m"]) if kind == "1min" else (3600, CASE["hour0"], x["h"])
        q = []
        for k in range(len(p)):
            t = (first + k) * step
            if start <= t < now:
                done = t + step <= now
                close = p[k] if done and kind == "1min" else p[max(0, k - 1)] if kind == "1min" else p[k]
                q.append([t, p[k - 1] if k and kind == "1min" else p[k], close, 1.0])
        return q[-1500:]


@pytest.fixture
def world():
    api, sent = Prices(), []
    calls = C.CrashCalls(send=sent.append, path=None, api=api)

    def at(minutes: float, bot=None):
        """The check so many minutes after the crash was seen."""
        api.now = SEEN + minutes * 60 + 2
        sent[:] = []
        (bot or calls).check(api.now)
        return list(sent)
    return calls, api, at


def alone(coin: str) -> dict:
    """The same prices, but only this coin crashes."""
    out = {c: dict(h=x["h"], m=list(x["m"])) for c, x in CASE["coins"].items()}
    for c in out:
        if c != coin:
            out[c]["m"] = [out[c]["m"][0]] * len(out[c]["m"])
    return out


def test_the_scores_match_the_research(world):
    calls, api, _ = world
    api.now = SEEN + 250 * 60
    calls.load(api.now)
    for k, score in CASE["scores"].items():
        assert calls.score(CALL + int(k))[0] == pytest.approx(score, abs=2e-4), k


def test_the_usual_move():
    assert C.usual_move([0.0, 0.01, 0.0, 0.01]) == pytest.approx(0.01)
    assert C.usual_move([0.0, 0.0, 0.0]) == 0.002 and C.usual_move([0.0, 1.0]) == 0.2


def test_the_real_crash_minute_by_minute(world):
    calls, api, at = world
    heard = {k: x for k in range(-30, 245) if (x := at(k))}
    assert list(heard) == [0, 240] and all(len(x) == 1 for x in heard.values())
    text = heard[0][0]
    assert "CRASH: buy SOL now" in text and "best within 5 minutes" in text and C.clock(SEEN + 4 * 3600) in text
    p = {c: CASE["coins"][c]["m"][CALL - CASE["minute0"]] for c in C.RULE.coins}
    for c in C.RULE.coins:
        assert f"• {c} -" in text and C.usd(p[c]) in text
    then = CASE["coins"]["SOL"]["m"][CALL - CASE["minute0"] + 240]
    result = then * (1 - 0.0015) / (p["SOL"] * (1 + 0.0015)) - 1
    assert calls.past == [dict(t=SEEN, result=pytest.approx(result), px=[p["SOL"], then], watch=False)] and result > 0
    assert calls.cash == pytest.approx(1000 * (1 + result)) and calls.lot is None
    assert "✅" in heard[240][0] and "sell the SOL" in heard[240][0] and f"{result:+.1%}" in heard[240][0]


def test_only_watched_while_the_whole_market_falls(world):
    calls, api, at = world
    api.btc = 90_000.0
    text = at(0)[0]
    assert "only watch" in text and "below its average" in text and C.WATCH in text and "buy SOL" not in text
    assert calls.cash == 1000 and calls.lot["watch"] and calls.worth() == 1000
    assert "Watched crash" in calls.status() and "The market is falling" in calls.status()
    text = at(240)[0]
    assert "only to watch" in text and "1 watched only, in falling markets: 1 won" in text and "sell" not in text
    assert calls.cash == 1000 and calls.past[0]["watch"] and calls.past[0]["result"] > 0.03


def test_bitcoins_long_average(world):
    calls, api, at = world
    at(-30)
    btc = CASE["coins"]["BTC"]["m"][CALL - 30 - CASE["minute0"]]
    assert calls.market(api.now) == pytest.approx(btc / 50_000 - 1)
    assert "The market is rising" in calls.status()
    asked = len(api.asked)
    calls.market(api.now)
    assert len(api.asked) == asked                       # once a day is enough
    calls.days, api.down = (0, []), True
    with pytest.raises(ConnectionError):                 # no call without knowing the market
        calls.market(api.now)
    api.down, real = False, api.candles
    api.candles = lambda *a, **k: real(*a, **k)[-100:]
    with pytest.raises(ConnectionError, match="missing"):
        calls.market(api.now)


@pytest.mark.parametrize("coin", C.RULE.coins)
def test_one_coin_that_falls_alone_is_no_crash(world, coin):
    calls, api, at = world
    api.coins = alone(coin)
    assert not any(at(k) for k in range(-10, 60, 5)) and calls.lot is None and calls.score(CALL)[1][coin][0] > 0.8


@pytest.mark.parametrize("coin", C.RULE.coins)
def test_one_wrong_price_is_no_crash(world, coin):
    calls, api, at = world
    api.coins = {c: dict(h=x["h"], m=[x["m"][0]] * len(x["m"])) for c, x in CASE["coins"].items()}
    api.coins[coin]["m"][CALL - 30 - CASE["minute0"]] *= 0.3
    assert at(-31) == at(-30) == at(-29) == [] and calls.lot is None
    mean, scores = calls.score(CALL - 30)
    assert scores[coin][0] > 3 and mean == pytest.approx(2 / 3)


@pytest.mark.parametrize("late,called", [(1, True), (15, True), (19, True), (25, False), (200, False)])
def test_a_crash_while_the_bot_was_off(world, late, called):
    calls, api, at = world
    assert at(-20) == []
    texts = at(late)
    assert len(texts) == 1 and calls.last == SEEN
    if called:
        assert "CRASH: buy SOL now" in texts[0] and calls.lot["due"] == SEEN + 4 * 3600
        assert (f"since {late} minutes, I was off" in texts[0]) == (late >= 2)
    else:
        assert "You missed a crash call" in texts[0] and calls.lot is None and calls.cash == 1000
        assert calls.past == [dict(t=SEEN, missed=True)] and "missed, the bot was off" in calls.status()
    assert at(late + 1) == []


def test_a_missed_crash_in_a_falling_market_is_not_worth_a_message(world):
    calls, api, at = world
    api.btc = 90_000.0
    assert at(-20) == [] and at(60) == [] and calls.past == [] and calls.last == SEEN


def test_a_new_bot_does_not_report_old_crashes(world):
    calls, api, at = world
    assert at(60) == [] and calls.past == [] and calls.lot is None


@pytest.mark.parametrize("late", [3, 12])
def test_sold_at_the_price_of_that_time_if_the_bot_was_off(world, late):
    calls, api, at = world
    at(0)
    text = at(240 + late)[0]
    then = CASE["coins"]["SOL"]["m"][CALL + 240 + (0 if late < 2 else 1) - CASE["minute0"]]
    assert calls.past[0]["px"][1] == pytest.approx(then) and calls.lot is None
    assert "4 hours are over" in text


def test_a_day_later_the_price_is_asked_for(world):
    calls, api, at = world
    at(0)
    due = calls.lot["due"]
    calls.now["SOL"] = 1.0
    api.candles = lambda c, kind, start, now, tries=5: [[start, 77.0, 78.0, 1.0]] if start == due else []
    text = calls.sell(due + 86400)
    assert calls.past[0]["px"][1] == 78.0 and "It was time to sell the SOL on" in text


def test_no_connection_changes_nothing(world):
    calls, api, at = world
    at(-20)
    minute, api.down = calls.minute, True
    with pytest.raises(ConnectionError):
        at(0)
    assert calls.minute == minute and calls.lot is None
    api.down = False
    assert "CRASH" in at(3)[0]                           # found afterwards


def test_old_prices_are_not_taken_for_new_ones(world):
    calls, api, at = world
    api.now = (CASE["minute0"] + len(CASE["coins"]["SOL"]["m"]) + 30) * 60.0
    with pytest.raises(ConnectionError, match="no fresh prices"):
        calls.check(api.now)


def test_minutes_without_trades_keep_the_price(world):
    calls, api, at = world
    real = api.candles
    api.candles = lambda *a, **k: [x for x in real(*a, **k) if a[1] != "1min" or x[0] // 60 % 7]
    assert at(-30) == [] and all(CALL - 30 - k in calls.close["SOL"] for k in range(240))
    p = calls.close["SOL"]
    gap = next(m for m in sorted(p)[5:] if m % 7 == 0)
    assert p[gap] == p[gap - 1]


def test_a_restart_keeps_everything(world, tmp_path):
    _, api, at = world
    path = str(tmp_path / "crash_calls.json")
    a = C.CrashCalls(send=lambda x: None, path=path, api=api)
    at(0, a)
    b = C.CrashCalls(send=lambda x: None, path=path, api=api)
    assert b.lot == json.loads(json.dumps(a.lot)) and (b.cash, b.last, b.minute, b.on) == (0.0, SEEN, CALL, True)
    at(240, b)
    assert len(b.past) == 1 and b.cash > 1000
    assert C.CrashCalls(path=path, api=api).cash == pytest.approx(b.cash)


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"on": true}'])
def test_a_broken_file_does_not_stop_the_bot(tmp_path, text):
    path = tmp_path / "crash_calls.json"
    path.write_text(text, encoding="utf-8")
    assert C.CrashCalls(path=str(path), api=Prices()).cash == 1000
    assert (tmp_path / "crash_calls.json.bad").exists()


def test_commands(world):
    calls, api, at = world
    assert "Loading prices" in calls.command("")
    at(-60)
    text = calls.command("")
    assert "▶️ on" in text and "Crash meter: <b>37%" in text and "a call comes at 100%" in text
    assert "No finished calls" in text
    assert "⏸ off" in calls.command("off") and not calls.on
    minute = calls.minute
    assert "▶️ on" in calls.command("on") or calls.minute == 0
    assert minute and calls.on
    at(0)
    assert "💥 Open call of" in calls.status() and "Sell on" in calls.status()
    assert "$500" in calls.command("reset 500") and calls.cash == calls.usd0 == 500 and calls.lot is None
    assert calls.last == SEEN                            # the same crash isn't called again
    for bad in ("reset x", "reset 1", "what"):
        assert calls.command(bad).startswith("Us")


def test_trouble_is_shown_and_retried(world):
    calls, api, at = world
    stop, n = threading.Event(), []

    def check(now=None):
        n.append(1)
        if len(n) == 1:
            raise ConnectionError("KuCoin: HTTP 503")
        stop.set()
    calls.check = check
    stop.wait = lambda s: assert_wait(s)

    def assert_wait(s):
        assert 1 < s <= 62
        if len(n) == 1:
            assert "HTTP 503" in calls.status()
        return stop.is_set()
    calls.run(stop)
    assert len(n) == 2


def test_the_rule_is_frozen():
    r = C.RULE
    assert (r.coins, r.falls, r.most, r.usual, r.hold, r.cost, r.too_late) == (
        ("BTC", "ETH", "SOL"), ((60, 10.0), (120, 8.0), (240, 7.0)), 2.0, 720, 240, 0.0015, 20)
    # KuCoin sends 1,500 minutes at most: enough for the oldest minute looked at again
    assert C.LOOK_BACK + max(w for w, _ in r.falls) + 30 < 1500


def test_the_dip_caller_knows_the_command():
    assert "/crash" in dipcaller.HELP and "crash" in [x for x, _ in dipcaller.MENU]
    assert math.isclose(sum(x[1] for x in C.RULE.falls), 25.0)
