"""Graduation calls. tests/graduations.json holds the first 20 s of trades of 4 real coins (public chain data)."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from memebot.dipcaller import CREATE_POOL, DipCaller, Pool
from memebot.gradcalls import (BUY_LAG_S, DECIDE_S, LOOK_S, RULE, SELL_BY_S, SELL_LAG_S, GradCall, GradCaller,
                               after_costs, clues, is_graduation, score)
from memebot.solkeys import b58decode
from tests.test_dipcaller import create_event, logs, trade_event

COINS = json.loads(Path(__file__).with_name("graduations.json").read_text(encoding="utf-8"))
STRONG, WEAK = [c for c in COINS if c["pick"]][0], [c for c in COINS if not c["pick"]][-1]
T0 = 1_000_000.0


def pool(coin, price=500.0, canon=True):
    p = Pool(pool=coin["pool"], mint=coin["mint"], created=T0, mcap0=410, price=price, canon=canon)
    p.trades.extend((T0 + t, sol, bool(buy), who) for t, sol, buy, who in coin["trades"])
    return p


def run(g, p, prices, start=DECIDE_S, **kw):
    """Tick once a second; prices = {seconds after graduation: market cap}."""
    out = []
    for s in range(start, SELL_BY_S + 30):
        p.price = prices.get(s, p.price)
        out += g.check({p.pool: p}, T0 + s, **kw)
    return out


@pytest.mark.parametrize("coin", COINS, ids=[c["mint"][:6] for c in COINS])
def test_score_matches_the_research(coin):
    p = pool(coin)
    s = score(clues(p.trades, T0))
    assert s == pytest.approx(coin["score"], abs=0.001)
    assert (s >= RULE["threshold"]) == coin["pick"]


def test_real_graduations_are_recognised():
    for c in COINS:
        assert is_graduation(b58decode(c["mint"]), b58decode(c["creator"]))
        assert not is_graduation(b58decode(c["mint"]), b58decode(c["pool"]))     # somebody else's pool


def test_call_then_sell_at_30_percent(tmp_path):
    path = tmp_path / "grads.jsonl"
    g, p = GradCaller(str(path)), pool(STRONG)
    assert g.check({p.pool: p}, T0 + DECIDE_S - 1) == []                         # still watching
    buy_at, up_at = DECIDE_S + BUY_LAG_S, 100
    out = run(g, p, {buy_at: 520, up_at: 520 * 1.31, up_at + SELL_LAG_S: 520 * 1.25})
    assert len(out) == 3
    assert "GRADUATION CALL" in out[0] and STRONG["mint"] in out[0]
    assert "SELL NOW" in out[1] and "+31%" in out[1]
    c = g.done[0]                       # bought 15 s after the call, sold 10 s after the alert, costs off
    assert (c.entry, c.alert, c.pick) == (520, "tp", True)
    assert c.result == pytest.approx(after_costs(520, 520 * 1.25), abs=0.1) and 20 < c.result < 22
    assert "1 done, 100% won" in g.stats()
    assert GradCaller(str(path)).done == g.done                                  # survives a restart


def test_sell_alert_when_time_is_up():
    g, p = GradCaller(None), pool(STRONG)
    out = run(g, p, {60: 450, 200: 400})
    assert len(out) == 3 and "time is up (-20%)" in out[1]
    assert g.done[0].alert == "time" and g.done[0].alert_t == T0 + SELL_BY_S
    assert g.done[0].result == pytest.approx(after_costs(500, 400), abs=0.1)


def test_weak_coins_are_skipped_but_followed_for_comparison():
    g, p = GradCaller(None), pool(WEAK)
    assert run(g, p, {}) == []
    assert len(g.done) == 1 and not g.done[0].pick
    assert "Coins I skipped: 1" in g.stats() and "No finished graduation calls yet" in g.stats()


def test_a_coin_that_its_maker_bought_alone_is_never_a_pick(tmp_path):
    for who, picked in (("maker", False), ("others", True), ("?", True), ("", True)):
        asked, path = [], tmp_path / f"grads{who == 'maker'}.jsonl"
        g, p = GradCaller(str(path), first=lambda *a: asked.append(a) or who), pool(STRONG)
        p.move = "move1"
        assert g.check({p.pool: p}, T0 + LOOK_S - 1) == [] and not asked          # the move must be on the chain first
        assert g.check({p.pool: p}, T0 + LOOK_S) == [] and asked == [(STRONG["mint"], "move1")]
        out = run(g, p, {})
        assert bool(out) == picked and g.done[0].pick == picked and g.done[0].maker == (who == "maker")
        assert g.done[0].score >= RULE["threshold"]
        if who == "maker":
            assert "Coins I skipped: 1" in g.stats() and GradCaller(str(path)).done == g.done
    asked = []
    g = GradCaller(None, first=lambda *a: asked.append(a) or "maker")
    assert run(g, pool(WEAK), {}, start=1) == [] and not asked and not g.done[0].maker      # far from a pick


def test_nothing_is_judged_on_incomplete_trades():
    for gaps in ([(T0 + 5, T0 + 9)], [(0.0, T0 + 4)], [(T0 + 2, T0 + 4), (T0 + 18, T0 + 30)]):
        g = GradCaller(None)                                                     # the feed missed too much
        assert run(g, pool(STRONG), {}, gaps=gaps) == [] and not g.done
    g = GradCaller(None)                                                         # the bot joined too late
    assert run(g, pool(STRONG), {}, start=DECIDE_S + 11) == [] and not g.done
    g = GradCaller(None)                                                         # not made by pump.fun
    assert run(g, pool(STRONG, canon=False), {}) == [] and not g.done


def test_calls_say_dont_use_real_money_until_the_scorecard_proves_them():
    g, p = GradCaller(None), pool(STRONG)
    assert "don't use real money" in g.check({p.pool: p}, T0 + DECIDE_S)[0]
    done = GradCall("m", "p", 0, 0, .8, True, 1, 1, "tp", 1, None)
    g = GradCaller(None)
    g.done = [replace(done, result=r) for r in [40, -20] * 50]                   # 100 calls, +10% each
    text = g.check({p.pool: p}, T0 + DECIDE_S)[0]
    assert "don't use real money" not in text and "keep it small" in text


def test_a_short_feed_drop_does_not_cost_the_coin():
    g = GradCaller(None)
    gaps = [(0.0, T0 - 50), (T0 + 6, T0 + 7.2), (T0 + 19, T0 + 20.4), (T0 + 90, T0 + 95)]
    assert len(run(g, pool(STRONG), {60: 450, 200: 400}, gaps=gaps)) == 3        # called, alerted, scored
    assert g.done[0].missed == 2.2                                               # noted in the scorecard file


def test_feed_drop_during_a_call():
    g, p = GradCaller(None), pool(STRONG)
    assert len(g.check({p.pool: p}, T0 + DECIDE_S)) == 1
    assert g.check({p.pool: p}, T0 + 40, gaps=[(T0 + 38, T0 + 40)], down_s=2) == []    # a hiccup: go on
    out = g.check({p.pool: p}, T0 + 60, gaps=[(T0 + 38, T0 + 60)], down_s=22)
    assert len(out) == 1 and "SELL NOW" in out[0] and "feed dropped" in out[0]
    assert not g.open and not g.done                                             # not in the scorecard


def test_off_or_paused_sends_nothing_but_keeps_score():
    for g, kw in ((GradCaller(None), {"quiet": True}), (GradCaller(None), {})):
        g.on = bool(kw)
        assert run(g, pool(STRONG), {}, **kw) == []
        assert g.done[0].pick and not g.done[0].sent


def test_through_the_dip_caller(tmp_path):
    """Raw chain events in, Telegram messages out."""
    sent = []
    dc = DipCaller(send=sent.append, calls_path=None, pools_path=str(tmp_path / "pools.json"),
                   grads=GradCaller(None))
    ev = bytearray(create_event(int(2e14), int(80e9)))
    assert bytes(ev[:8]) == CREATE_POOL
    dc.handle_logs(logs(bytes(ev)), T0)
    p = next(iter(dc.pools.values()))
    assert not p.canon                                                           # a random creator
    ev[50:82], ev[18:50] = b58decode(STRONG["mint"]), b58decode(STRONG["creator"])
    dc.handle_logs(logs(bytes(ev)), T0)
    assert dc.pools[p.pool].canon
    for i in range(40):                                                          # 40 wallets, all different sizes
        dc.handle_logs(logs(trade_event(True, 450 + i, 85, 0.3 + i / 100, i + 1)), T0 + 0.5 + i / 30)
    dc.check_grads(T0 + DECIDE_S)
    assert len(sent) == 1 and "GRADUATION CALL" in sent[0] and "40 wallets" in sent[0]
    assert "off" in dc.dips_command("off") and "(off)" in dc.grads_command("off")
    dc.save_pools(T0 + 100)
    again = DipCaller(send=sent.append, calls_path=None, pools_path=str(tmp_path / "pools.json"),
                      grads=GradCaller(None))
    assert not again.dips_on and not again.grads.on and again.pools[p.pool].canon  # remembered
