"""Graduation mode: the bot itself buys the graduation picks and sells at +30% or 4:15."""
import time
from pathlib import Path

import pytest

from memebot import gradmode
from memebot.dipcaller import DipCaller
from memebot.executor import Fill
from memebot.gradcalls import DECIDE_S, EXTRA, SELL_BY_S, GradCall, fee
from memebot.gradcalls import PROOF_CALLS
from memebot.gradmode import BUY_LAG_S, SELL_LAG_S
from memebot.trapcheck import FirstBuyers
from tests.test_degen import say
from tests.test_gradcalls import STRONG, T0, WEAK, pool
from tests.test_momentum import pumping
from tests.test_telegram import make_bot

MINT, BUY_AT = STRONG["mint"], DECIDE_S + BUY_LAG_S


class World:
    """A bot in graduation mode, with a clock we move and prices we set."""

    def __init__(self, tmp_path, monkeypatch, coin=STRONG, who="others"):
        monkeypatch.setattr(FirstBuyers, "look", lambda self, mint, move: self.found.update({mint: who}))
        monkeypatch.setattr(DipCaller, "stream", lambda self, url, stop: None)
        monkeypatch.setattr(gradmode.GradMode, "_loop", lambda self, stop: None)
        monkeypatch.setattr(gradmode.GradMode, "_find_name", lambda self, m: self.names.update({m: "MOON"}))
        self.bot, self.fake = make_bot(tmp_path)
        self.now = T0
        monkeypatch.setattr(time, "time", lambda: self.now)
        self.snaps = {}
        monkeypatch.setattr(self.bot.dex, "best_pairs", lambda watch: self.snaps)
        monkeypatch.setattr(self.bot.dex, "discover_tokens", lambda: [])
        self.reply = say(self.bot, self.fake, "/grad on")
        self.bot.tick()
        self.pool = pool(coin)
        self.bot.grad.feed.pools[self.pool.pool] = self.pool

    def run(self, prices, until=SELL_BY_S + 10, start=DECIDE_S - 1):
        """Two steps a second; prices = {seconds after graduation: market cap in SOL}."""
        for i in range(int((until - start) * 2)):
            self.now = T0 + start + i / 2
            self.pool.price = prices.get(start + i / 2, self.pool.price)
            self.bot.grad.step()

    def sold(self):
        return [t for t in self.bot.pf.trades if t.side == "sell"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


class LiveExec:
    """Stands in for real swaps."""
    pubkey = "wallet"

    def __init__(self, world, fail=0):
        self.w, self.fail, self.calls = world, fail, []

    def buy(self, mint, sol, price, fee=None):
        self.calls.append(("buy", self.w.now - T0))
        return Fill(True, sol=sol, tokens=sol / (price * 1.02), price=price * 1.02, raw_tokens=1, sig="s")

    def sell(self, mint, tokens, raw, price, fee=None):
        self.calls.append(("sell", self.w.now - T0))
        if self.fail:
            self.fail -= 1
            return Fill(False, error="blockhash expired")
        return Fill(True, sol=tokens * price * .98, tokens=tokens, price=price * .98, sig="s")


def live(world, **kw):
    world.bot.cfg.execution.mode = "live"
    world.bot.exec = LiveExec(world, **kw)
    return world.bot.exec


def test_buys_the_pick_and_sells_at_30_percent(world):
    b, cash, size = world.bot, world.bot.pf.cash_sol, world.bot.cfg.risk.position_size_sol
    world.run({}, until=BUY_AT)
    assert not b.pf.positions                             # a real swap needs a few seconds to land
    world.run({BUY_AT: 520}, start=BUY_AT, until=BUY_AT + 1)
    pos = b.pf.positions[MINT]
    assert (pos.source, pos.symbol) == ("grad", "MOON") and pos.entry_price == pytest.approx(520e-9)
    assert pos.exits["take_profit_pct"] == pytest.approx(30)
    world.run({100: 520 * 1.31, 100 + SELL_LAG_S: 520 * 1.25}, start=BUY_AT + 1, until=110)
    got = size * (1 - fee(520) - EXTRA) * 1.25 * (1 - fee(650) - EXTRA)       # sold 2 s after the trigger
    assert not b.pf.positions and b.pf.cash_sol == pytest.approx(cash - size + got)
    assert "take profit +31" in world.sold()[0].reason
    c = b.grad.card.done[0]                               # the scorecard agrees with the trade
    assert c.pick and c.result == pytest.approx((got / size - 1) * 100, abs=0.2)
    texts = [m["text"] for m in world.fake.sent]
    buy = next(t for t in texts if "BUY" in t)
    assert "graduation pick" in buy and "Sells at +30% or 4:15" in buy and "RugCheck" not in buy
    assert "Copy to post" not in buy                      # readers would buy what the bot is selling
    assert '"MOON"' in Path(b.cfg.execution.state_file).read_text()              # saved right away


def test_sells_when_time_is_up_and_never_stops_out(world):
    world.run({60: 200})                                  # -60%: no stop loss, by design
    t = world.sold()[0]
    assert t.ts == T0 + SELL_BY_S + SELL_LAG_S and "max hold time" in t.reason and t.pnl_sol < 0
    assert not world.bot.grad.selling


def test_weak_coins_are_not_bought_but_scored(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, WEAK)
    w.run({})
    assert not w.bot.pf.trades and [c.pick for c in w.bot.grad.card.done] == [False]


def test_coins_that_their_maker_bought_alone_are_not_bought(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, who="maker")
    w.run({}, start=5)
    assert not w.bot.pf.trades and len(w.bot.grad.card.done) == 1
    c = w.bot.grad.card.done[0]
    assert c.maker and not c.pick
    w.bot.cfg.safety.skip_maker_owned = False            # [safety] in config.toml: buys them, too
    assert gradmode.GradMode(w.bot).card.first is None


def test_limits_stop_new_buys(world):
    for block in ({"paused": True}, {"paused": False, "close_all_requested": False}):
        for k, v in block.items():
            setattr(world.bot, k, v)
        if not world.bot.paused:
            world.bot.cfg.risk.max_open_positions = 0
        world.bot.grad.card.judged.clear()
        world.run({}, until=40)
        assert not world.bot.pf.trades


def test_live_mode_practises_until_it_is_proven(world):
    ex, g = live(world), world.bot.grad
    assert "Practice only" in say(world.bot, world.fake, "/grad")
    world.run({100: 800})
    assert not ex.calls and not world.bot.pf.trades       # not one real swap
    assert g.card.done[0].pick and any("no SOL used" in m["text"] for m in world.fake.sent)

    def record(results):
        g.card.done = [GradCall("m", "p", 0, 0, .9, True, 1, 1, "tp", 1, r) for r in results]
    record([40, -20] * (PROOF_CALLS // 2 - 1))
    assert not g.ready()                                  # good average, too few calls
    record([28, -20] * (PROOF_CALLS // 2))
    assert not g.ready()                                  # +4% on average, but that can still be luck
    record([40, -20] * (PROOF_CALLS // 2))
    assert g.ready() and "trades real SOL" in g.lock_text()
    record([40, -20] * (PROOF_CALLS // 2) + [-50] * 20)
    assert not g.ready()                                  # it went bad later: locked again
    record([])
    assert not g.ready()
    say(world.bot, world.fake, "/set gradlive 1")         # the owner's own choice
    assert g.ready() and "isn't proven" in g.lock_text()


def test_live_trades_do_not_wait_and_retry_failed_sells(world):
    ex = live(world, fail=2)
    world.bot.cfg.grad.live_now = True
    world.run({}, until=DECIDE_S + 1)
    pos = world.bot.pf.positions[MINT]
    assert ex.calls == [("buy", DECIDE_S)]
    # the fill cost 2% more than the market price; +30% still counts from the market price
    assert pos.entry_price * (1 + pos.exits["take_profit_pct"] / 100) == pytest.approx(500e-9 * 1.3)
    world.run({100: 500 * 1.31}, start=DECIDE_S + 1, until=120)
    assert ex.calls[1:] == [("sell", 100), ("sell", 105), ("sell", 110)]
    assert not world.bot.pf.positions


def test_main_loop_only_steps_in_when_the_feed_is_down(world):
    world.run({}, until=60)
    b, entry = world.bot, world.bot.pf.positions[MINT].entry_price
    world.snaps = {MINT: pumping(MINT, price=entry * 2)}  # a stale chart price must not sell it
    b.tick()
    assert MINT in b.pf.positions
    assert b._pos_pnl(b.pf.positions[MINT])[1] == pytest.approx(0)               # shows the chain price
    b.grad.feed.down_since = T0 + 60
    world.snaps = {MINT: pumping(MINT, price=entry * 1.1)}
    world.now = T0 + 120
    b.tick()
    assert MINT in b.pf.positions                         # no live price, time is not up yet
    world.now = T0 + SELL_BY_S + 1
    b.grad.step()
    assert b.wake.is_set() and MINT in b.pf.positions     # asks the main loop for a price
    b.tick()
    assert not b.pf.positions and world.sold()[0].price == pytest.approx(entry * 1.1)


def test_switching_off_still_sells_what_it_holds(world):
    world.run({}, until=60)
    assert "Graduation mode OFF" in say(world.bot, world.fake, "/grad off")
    world.bot.tick()
    assert world.bot.grad.feed and MINT in world.bot.pf.positions
    world.run({}, start=60)
    assert len(world.sold()) == 1
    world.bot.tick()
    assert world.bot.grad.feed is None


def test_a_restart_sells_leftovers_by_the_clock(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.run({}, until=60)
    w2 = World(tmp_path, monkeypatch)                     # same folder: positions and mode come back
    assert w2.bot.settings.grad and MINT in w2.bot.pf.positions
    del w2.bot.grad.feed.pools[w2.pool.pool]              # the new feed never saw this coin
    w2.snaps = {MINT: pumping(MINT, price=500e-9)}
    w2.now = T0 + SELL_BY_S + 5
    w2.bot.tick()
    assert not w2.bot.pf.positions


def test_mode_texts_and_settings(world):
    b = world.bot
    assert "GRADUATION MODE ON" in world.reply and "Paper mode" in world.reply
    assert b.settings.grad and b.cfg.execution.slippage_bps == 1500
    st = say(b, world.fake, "/status")
    assert "🎓" in st and "sells at +30% or 4:15" in st and "TP +" not in st
    assert "Graduation mode is <b>ON</b>" in say(b, world.fake, "/grad")
    assert "RUNNER MODE ON" in say(b, world.fake, "/runner on") and not b.settings.grad
    say(b, world.fake, "/runner off")
    assert b.cfg.execution.slippage_bps == 300            # back to config.toml's value
