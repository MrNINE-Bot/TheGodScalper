"""Crash calls: the calls match the research, and the practice money adds up."""
import json
import math
import threading
from pathlib import Path

import pytest

from memebot import crash as C
from memebot import dipcaller
from memebot.telegram import split_message, swap_link

CASE = json.loads(Path(__file__).with_name("crash_prices.json").read_text(encoding="utf-8"))
CALL = CASE["call"]                          # the minute in which the crash of 2026-06-04 reached the limit
SEEN = (CALL + 1) * 60.0                     # that minute is over


# other coins: how far each fell in the 4 hours before the call, and rose in the 4 hours after it
OTHERS = {f"C{k}": (-k / 100, 0.05) for k in range(1, 25)}
OTHERS |= {"WIF": (-0.14, 0.12), "BONK": (-0.12, 0.09), "PENGU": (-0.13, -0.03), "JUP": (-0.05, 0.02),
           "FARTCOIN": (-0.30, 0.5)}
VOLUME = {f"C{k}": 1e9 / k for k in range(1, 25)} | {c: 5e6 for c in OTHERS if c in C.SOLANA} | {"FARTCOIN": 4e5}


def other(c: str, minute: int) -> float:
    """The price of one of these coins at the end of a minute."""
    fall, rise = OTHERS[c]
    down, up = min(1.0, max(0.0, (minute - CALL + 240) / 240)), min(1.0, max(0.0, (minute - CALL) / 240))
    return 100 * (1 + fall * down) * (1 + rise * up)


class Prices:
    """Answers like the exchange did, up to one moment. Nothing newer ever gets out."""

    def __init__(self, coins=None, btc=50_000.0):
        self.now, self.asked, self.down, self.btc = 0.0, [], False, btc     # btc: its price on all days before
        self.coins, self.others = coins or CASE["coins"], True

    def most_traded(self, now, n, also=()):
        if self.down or not self.others:
            raise ConnectionError("KuCoin: HTTP 503")
        self.asked.append(("all", "most_traded"))
        return sorted((c for c in VOLUME if c not in C.SOLANA), key=lambda c: -VOLUME[c])[:n], dict(VOLUME)

    def prices(self, tries=5):
        if self.down:
            raise ConnectionError("KuCoin: HTTP 503")
        m = int(self.now // 60) - 1
        out = {c: x["m"][m - CASE["minute0"]] for c, x in self.coins.items()} | {c: other(c, m) for c in OTHERS}
        return {c: (px, px) for c, px in out.items()}

    def candles(self, c, kind, start, now, tries=5):
        self.asked.append((c, kind))
        if self.down or (c in OTHERS and not self.others):
            raise ConnectionError("KuCoin: HTTP 503")
        now = min(now, self.now)
        if c in OTHERS:
            return [[m * 60, 1.0, other(c, min(m, int(now // 60) - 1)), 1.0]
                    for m in range(math.ceil(start / 60), math.ceil(now / 60))][-1500:]
        x = self.coins[c]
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
    for c in C.RULE.coins:
        calls.load(c, api.now)
    for k, score in CASE["scores"].items():
        assert calls.score(CALL + int(k))[0] == pytest.approx(score, abs=2e-4), k


def test_the_usual_move():
    assert C.usual_move([0.0, 0.01, 0.0, 0.01]) == pytest.approx(0.01)
    assert C.usual_move([0.0, 0.0, 0.0]) == 0.002 and C.usual_move([0.0, 1.0]) == 0.2


def gain(way: str, first: float, second: float, end: float) -> float:
    cost = 0.0015 if way == "sol" else 0.003
    return end * (1 - cost) / (1 + cost) * (1 / first + 1 / second) / 2 - 1


def test_the_real_crash_minute_by_minute(world):
    calls, api, at = world
    heard = {k: t for k in range(-15, 260) if (t := at(k))}
    assert list(heard) == [0, 10, 240] and all(len(t) == 1 for t in heard.values())
    text = heard[0][0]
    assert "CRASH: buy now" in text and "half now, half at" in text and C.clock(SEEN + 4 * 3600) in text
    assert "since" not in text.split("\n")[1]
    p = {c: CASE["coins"][c]["m"][CALL - CASE["minute0"]] for c in C.RULE.coins}
    for c in C.RULE.coins:
        assert f"• {c} -" in text and C.usd(p[c]) in text
    sol = [CASE["coins"]["SOL"]["m"][CALL - CASE["minute0"] + k] for k in (0, 10, 240)]
    text = heard[10][0]
    assert "Now buy the second half" in text and f"SOL {sol[1] / sol[0] - 1:+.1%}" in text and "WIF +0.5%" in text

    def one(way, *coins):
        return sum(gain(way, *(other(c, CALL + k) for k in (0, 10, 240))) for c in coins) / 3
    result = dict(sol=gain("sol", *sol), solana=one("solana", "WIF", "PENGU", "BONK"),
                  any=one("any", "C20", "C19", "C18"))
    assert calls.past == [dict(t=SEEN, watch=False, result=pytest.approx(result))] and result["sol"] > 0
    assert calls.cash == pytest.approx({way: 1000 * (1 + r) for way, r in result.items()}) and calls.lot is None
    text = heard[240][0]
    assert "✅" in text and "sell all of it" in text and all(f"{r:+.1%}" in text for r in result.values())
    assert f"SOL, bought at {C.usd(sol[0])} and {C.usd(sol[1])}, now {C.usd(sol[2])}" in text and "WIF +11" in text
    assert text.count("1 of 1 won") == 3 and "Watched only" not in text


def test_which_coins_to_buy(world):
    calls, api, at = world
    text = at(0)[0]
    # the hardest falls: C21 to C24 aren't among the 20 most traded, FARTCOIN has too few trades
    assert list(calls.lot["buy"]["any"]) == ["C20", "C19", "C18"]
    assert "C20 -20%, C19 -19%, C18 -18%. If one isn't there, take the next: C17 -17%, C16 -16%" in text
    assert list(calls.lot["buy"]["solana"]) == ["WIF", "PENGU", "BONK"] and "FARTCOIN" not in text
    for c in ("WIF", "PENGU", "BONK"):
        assert f"• {c} {OTHERS[c][0]:+.0%} 👉 {swap_link(C.USDC, C.SOLANA[c])}" in text
        assert calls.lot["buy"]["solana"][c] == [pytest.approx(100 * (1 + OTHERS[c][0]))]
    for x in C.TESTED.values():
        assert x in text
    assert calls.lot["part"] == pytest.approx(dict(sol=500, solana=500 / 3, any=500 / 3))
    assert calls.cash == pytest.approx(dict(sol=500, solana=500, any=500))
    assert "The second half is still to buy" in calls.status()
    at(10)
    assert calls.cash == pytest.approx(dict(sol=0, solana=0, any=0), abs=1e-9) and "still to buy" not in calls.status()


def test_links_to_the_right_coins(world):
    calls, api, at = world
    text = at(0)[0]
    assert len(split_message(text)) == 1 and swap_link(C.USDC, C.SOL_MINT) in text
    second = at(10)[0]
    assert "Now buy the second half" in second and second.count("https://jup.ag/swap?sell=" + C.USDC) == 4
    sale = at(240)[0]
    for mint in (C.SOL_MINT, *(C.SOLANA[c] for c in ("WIF", "PENGU", "BONK"))):
        assert swap_link(mint, C.USDC) in sale


def test_the_second_half_after_the_bot_was_off(world):
    calls, api, at = world
    at(0)
    text = at(30)[0]
    assert "but I was off" in text and calls.lot["later"] is None
    assert calls.lot["buy"]["any"]["C20"][1] == pytest.approx(other("C20", CALL + 11))       # the price of that minute


def test_off_until_the_sale(world):
    calls, api, at = world
    at(0)
    text, = at(256)                                      # one message: a purchase that is over isn't worth one
    assert "It was time to sell on" in text and calls.cash["any"] == pytest.approx(
        1000 * (1 + gain("any", *(other("C20", CALL + k) for k in (0, 11, 241)))))


def test_the_coins_are_picked_by_their_fall_until_the_call_also_when_it_is_late(world):
    calls, api, at = world
    at(-20)
    at(15)
    assert list(calls.lot["buy"]["any"]) == ["C20", "C19", "C18"]
    assert calls.lot["buy"]["any"]["C20"] == [pytest.approx(80 * (1 + 0.05 * 15 / 240))]     # but bought now
    assert at(24) == [] and "Now buy the second half" in at(25)[0]


def test_no_prices_of_other_coins(world):
    calls, api, at = world
    api.others = False
    text = at(0)[0]
    assert "CRASH: buy now" in text and "<b>SOL</b>" in text and "2️⃣" not in text and "3️⃣" not in text
    assert "Choose" not in text and list(calls.lot["buy"]) == ["sol"]
    assert calls.cash == dict(sol=500, solana=1000, any=1000)
    at(10)
    text = at(240)[0]
    assert calls.cash["sol"] > 1000 and list(calls.past[0]["result"]) == ["sol"] and text.count("of 1 won") == 1


def test_the_lists_of_coins_are_loaded_once_a_day(world):
    calls, api, at = world
    at(-30)
    asked = lambda: api.asked.count(("all", "most_traded"))
    api.others = False
    calls.lists(api.now)
    assert calls.top == [] and calls.listed == 0
    api.others = True
    calls.lists(api.now + 60)
    assert asked() == 0                                  # not again within 10 minutes
    calls.lists(api.now + 660)
    assert asked() == 1 and len(calls.top) == 20 and calls.solana == ["BONK", "WIF", "JUP", "PENGU"]
    calls.lists(api.now + 7000)
    assert asked() == 1
    calls.lists(api.now + 86400)
    assert asked() == 2


def test_only_watched_while_the_whole_market_falls(world):
    calls, api, at = world
    api.btc = 90_000.0
    text = at(0)[0]
    assert "only watch" in text and "below its average" in text and C.WATCH in text and "buy" not in text.lower()
    assert calls.cash == dict(sol=1000, solana=1000, any=1000) and calls.lot["watch"]
    assert "Watched crash" in calls.status() and "The market is falling" in calls.status()
    assert at(10) == [] and len(calls.lot["buy"]["sol"]["SOL"]) == 2 and "still to buy" not in calls.status()
    text = at(240)[0]
    assert "only to watch" in text and "Watched only, in falling markets:" in text and "sell" not in text
    assert text.count("1 of 1 won") == 3 and calls.past[0]["watch"] and calls.past[0]["result"]["sol"] > 0.03
    assert calls.cash == dict(sol=1000, solana=1000, any=1000)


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
        assert "CRASH: buy now" in texts[0] and calls.lot["due"] == SEEN + 4 * 3600
        assert (f"since {late} minutes, I was off" in texts[0]) == (late >= 2)
    else:
        assert "You missed a crash call" in texts[0] and calls.lot is None and calls.cash["sol"] == 1000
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
    at(10)
    text = at(240 + late)[0]
    then = CASE["coins"]["SOL"]["m"][CALL + 241 - CASE["minute0"]]
    assert f"now {C.usd(then)}" in text and calls.lot is None and "4 hours are over" in text


def test_a_day_later_the_price_is_asked_for(world):
    calls, api, at = world
    at(0)
    at(10)
    due = calls.lot["due"]
    api.candles = lambda c, kind, start, now, tries=5: [[start, 77.0, 78.0, 1.0]] if start == due else []
    text = calls.sell(due + 86400)
    assert "now $78.00" in text and "It was time to sell on" in text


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
    assert b.lot == json.loads(json.dumps(a.lot)) and (b.last, b.minute, b.on) == (SEEN, CALL, True)
    assert b.cash == pytest.approx(dict(sol=500, solana=500, any=500))
    at(10, b)
    at(240, b)
    assert len(b.past) == 1 and min(b.cash.values()) > 1000
    assert C.CrashCalls(path=path, api=api).cash == pytest.approx(b.cash)


OLD = '{"on": true, "minute": 1, "last": 0, "usd0": 9, "cash": 9, "lot": null, "past": []}'


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"on": true}', OLD])
def test_a_broken_file_does_not_stop_the_bot(tmp_path, text):
    path = tmp_path / "crash_calls.json"
    path.write_text(text, encoding="utf-8")
    assert C.CrashCalls(path=str(path), api=Prices()).cash["any"] == 1000
    assert (tmp_path / "crash_calls.json.bad").exists()


def test_commands(world):
    calls, api, at = world
    assert "Loading prices" in calls.command("")
    at(-60)
    text = calls.command("")
    assert "▶️ on" in text and "Crash meter: <b>37%" in text and "a call comes at 100%" in text
    assert text.count("$1,000.00") == 3 and "Finished calls" not in text
    assert "⏸ off" in calls.command("off") and not calls.on
    minute = calls.minute
    assert "▶️ on" in calls.command("on") or calls.minute == 0
    assert minute and calls.on
    at(0)
    assert "💥 Open call of" in calls.status() and "Sell on" in calls.status()
    api.down = True
    assert "💥 Open call of" in calls.status()           # with the prices of the purchase
    api.down = False
    assert "$500" in calls.command("reset 500") and calls.cash["sol"] == calls.usd0 == 500 and calls.lot is None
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
    assert (r.wait, r.pick, r.of, r.spare, r.fell, r.min_volume, r.cost_coins) == (10, 3, 20, 2, 240, 5e5, 0.003)
    assert len(C.SOLANA) == 12 and all(32 <= len(a) <= 44 for a in C.SOLANA.values())
    # KuCoin sends 1,500 minutes at most: enough for the oldest minute looked at again
    assert C.LOOK_BACK + max(w for w, _ in r.falls) + 30 < 1500


def test_the_dip_caller_knows_the_command():
    assert "/crash" in dipcaller.HELP and "crash" in [x for x, _ in dipcaller.MENU]
    assert math.isclose(sum(x[1] for x in C.RULE.falls), 25.0)
