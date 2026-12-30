import base64
import json
import struct
import threading
import time
from pathlib import Path

import pytest

from memebot.solkeys import b58decode
from memebot.dipcaller import (BUY, CREATE_POOL, SELL, WSOL, DipCaller, after_trade,
                               virtual_quote)

POOL = b58decode("3LTrpBmaGjDb7vZp3LTrpBmaGjDb7vZp3LTrpBmaGjD")[:32].ljust(32, b"\1")
MINT = bytes(range(1, 33))
SOLB = b58decode(WSOL)


def create_event(pb, pq):
    b = bytearray(205)
    b[:8] = CREATE_POOL
    b[50:82] = MINT
    b[82:114] = SOLB
    b[114], b[115] = 6, 9
    struct.pack_into("<QQ", b, 132, pb, pq)
    b[173:205] = POOL
    return bytes(b)


VIRTUAL = int(17.58e9)          # what boosted graduated coins carry on top of the pool's own SOL


def trade_event(buy, mcap, liq_sol, sol, user, virtual=VIRTUAL):
    """Event (real on-chain layout) whose reserves AFTER the trade give this market cap and pool size."""
    pq_after = int(liq_sol * 1e9)
    pb_after = int((pq_after + virtual) * 1e6 / mcap)
    q = int(sol * 1e9)
    amt = 10_000
    pb, pq = (pb_after + amt, pq_after - q) if buy else (pb_after - amt, pq_after + q)
    ix = b"buy"
    b = bytearray(512 if buy else 449)
    b[:8] = BUY if buy else SELL
    struct.pack_into("<Q", b, 16, amt)
    struct.pack_into("<QQQ", b, 48, pb, pq, q)
    struct.pack_into("<Q", b, 104, q)
    b[120:152] = POOL
    b[152:184] = bytes([user]) * 32
    if buy:
        struct.pack_into("<I", b, 401, len(ix))
        b[405:405 + len(ix)] = ix
    at = 405 + len(ix) + 32 if buy else 392
    b[at:at + 16] = virtual.to_bytes(16, "little", signed=True)
    return bytes(b)


def logs(*events):
    return ["Program log: Instruction: Buy"] + ["Program data: " + base64.b64encode(e).decode() for e in events]


def run_dip(dc, t0, move=""):
    dc.handle_logs(logs(create_event(int(2e14), int(80e9))), t0, move)      # graduates at 400 SOL mcap
    dc.handle_logs(logs(trade_event(True, 1000, 120, 2, 1)), t0 + 60)        # runs to 1000
    dc.handle_logs(logs(trade_event(False, 500, 85, 3, 2)), t0 + 12 * 60)    # dumps 50%
    for i in range(7):                                                       # buyers come back
        dc.handle_logs(logs(trade_event(True, 500 + 8 * (i + 1), 85 + i, 0.5, 10 + i)), t0 + 14 * 60 + i)


def test_calls_a_dip_and_scores_it(tmp_path):
    sent = []
    dc = DipCaller(send=sent.append, calls_path=str(tmp_path / "calls.jsonl"))
    t0 = 1_000_000.0
    dc.check(t0 + 30)
    assert not sent                                     # too young, no run yet
    run_dip(dc, t0)
    dc.check(t0 + 14 * 60 + 10)
    assert len(sent) == 1 and "DIP CALL" in sent[0] and "Down <b>44%" in sent[0]
    dc.check(t0 + 14 * 60 + 20)
    assert len(sent) == 1                               # no repeat call
    dc.handle_logs(logs(trade_event(True, 700, 100, 1, 50)), t0 + 20 * 60)
    dc.check(t0 + 20 * 60 + 1)
    assert "scored <b>win</b>" in sent[-1]
    assert "1 wins / 0 losses" in dc.stats()
    # the scorecard survives a restart
    again = DipCaller(send=sent.append, calls_path=str(tmp_path / "calls.jsonl"))
    assert again.calls[-1].outcome == "win"


def test_coins_that_their_maker_bought_alone_are_not_called():
    who, asked, t0 = [""], [], 1_000_000.0

    def caller():
        sent = []
        dc = DipCaller(send=sent.append, calls_path=None, first=lambda *a: asked.append(a) or who[0])
        dc.check(t0 + 30)
        run_dip(dc, t0, "move1")
        assert not asked                                # only looked up once there is a dip to call
        dc.check(t0 + 14 * 60 + 10)
        return dc, sent
    dc, sent = caller()
    p = next(iter(dc.pools.values()))
    assert not sent and asked == [(p.mint, "move1")]                                # still looking it up
    who[0] = "others"
    dc.check(t0 + 14 * 60 + 13)
    assert len(sent) == 1 and "DIP CALL" in sent[0] and "who bought it first" not in sent[0]
    who[0] = "maker"
    asked.clear()
    dc, sent = caller()
    dc.check(t0 + 14 * 60 + 13)
    assert not sent and not dc.calls and len(dc.traps) == 1
    who[0] = "?"                                        # the blockchain didn't answer: call it, but say so
    asked.clear()
    dc, sent = caller()
    assert len(sent) == 1 and "I couldn't see who bought it first" in sent[0]


def test_no_call_while_sellers_dominate(tmp_path):
    sent = []
    dc = DipCaller(send=sent.append, calls_path=None)
    t0 = 2_000_000.0
    dc.handle_logs(logs(create_event(int(2e14), int(80e9))), t0)
    dc.handle_logs(logs(trade_event(True, 1000, 120, 2, 1)), t0 + 60)
    dc.handle_logs(logs(trade_event(False, 450, 85, 3, 2)), t0 + 12 * 60)
    dc.handle_logs(logs(trade_event(True, 500, 86, 0.2, 3)), t0 + 14 * 60)
    dc.handle_logs(logs(trade_event(False, 495, 85, 5, 4)), t0 + 14 * 60 + 5)
    dc.check(t0 + 14 * 60 + 10)
    assert not sent
    assert "few buyers" in dc.why_not(next(iter(dc.pools.values())), t0 + 14 * 60 + 10)


def test_hand_made_pools_and_other_pairs_are_ignored():
    dc = DipCaller(send=lambda m: None, calls_path=None)
    dc.handle_logs(logs(create_event(int(2e14), int(5e9))), 0)              # only 5 SOL: not a graduation
    b = bytearray(create_event(int(2e14), int(80e9)))
    b[82:114] = bytes(32)                                                   # not paired with SOL
    dc.handle_logs(logs(bytes(b)), 0)
    assert not dc.pools


def test_set_rule():
    dc = DipCaller(send=lambda m: None, calls_path=None)
    assert "dipmin = 40" in dc.set_rule("dipmin 40")
    assert dc.rules.dip_min == 40
    assert dc.set_rule("buyers 4").endswith("4") and dc.rules.min_buyers == 4
    assert "Usage" in dc.set_rule("nonsense 3")
    assert "not a number" in dc.set_rule("dipmin abc")


def test_watched_coins_survive_restart(tmp_path):
    path = str(tmp_path / "pools.json")
    dc = DipCaller(send=lambda m: None, calls_path=None, pools_path=path)
    run_dip(dc, 1_000_000.0)
    dc.check(1_000_000.0 + 14 * 60 + 10)
    again = DipCaller(send=lambda m: None, calls_path=None, pools_path=path)
    p = next(iter(again.pools.values()))
    assert round(p.peak) == 1000 and len(p.trades) == 9 and p.calls == 1


def test_fake_volume_is_ignored(tmp_path):
    """A volume bot buying and selling the same coin, plus dust buys, must not trigger a call."""
    sent = []
    dc = DipCaller(send=sent.append, calls_path=None)
    t0 = 3_000_000.0
    dc.handle_logs(logs(create_event(int(2e14), int(80e9))), t0)
    dc.handle_logs(logs(trade_event(True, 1000, 120, 2, 1)), t0 + 60)
    dc.handle_logs(logs(trade_event(False, 500, 85, 3, 2)), t0 + 12 * 60)
    price = 500
    for i in range(10):                     # 5 bot wallets each buy AND sell, slowly pushing price up
        price += 5
        dc.handle_logs(logs(trade_event(True, price, 86, 2, 20 + i % 5)), t0 + 14 * 60 + 2 * i)
        dc.handle_logs(logs(trade_event(False, price - 1, 86, 1.9, 20 + i % 5)), t0 + 14 * 60 + 2 * i + 1)
    for i in range(8):                      # dust buys from many wallets
        price += 1
        dc.handle_logs(logs(trade_event(True, price, 86, 0.01, 40 + i)), t0 + 14 * 60 + 30 + i)
    now = t0 + 14 * 60 + 40
    p = next(iter(dc.pools.values()))
    f = dc.flow(p, now)
    assert f["fake_pct"] > 90 and f["buyers"] == 0
    dc.check(now)
    assert not sent
    assert dc.why_not(p, now) == "fake volume"


PAIRS = json.loads((Path(__file__).parent / "pumpswap_events.json").read_text())


@pytest.mark.parametrize("kind", sorted(PAIRS))
def test_price_matches_the_chain(kind):
    """Real back-to-back swaps in the same pool: the pool we compute after the first one must be
    exactly the pool the second one starts from, and it must reproduce the second one's size."""
    first, second = (base64.b64decode(x) for x in PAIRS[kind])
    tokens, eff, _ = after_trade(first, first[:8] == BUY)
    buy = second[:8] == BUY
    pb, pq = struct.unpack_from("<QQ", second, 48)
    v = virtual_quote(second, buy)
    assert v > 10e9                                      # leaving this out is the bug this guards
    assert tokens == pb and abs(eff - (pq + v)) <= 2     # lamports
    amt, gross = struct.unpack_from("<Q", second, 16)[0], struct.unpack_from("<Q", second, 64)[0]
    want = amt * (pq + v) / (pb - amt if buy else pb + amt)
    without = amt * pq / (pb - amt if buy else pb + amt)
    assert abs(want / gross - 1) < 0.013                 # some buys report the size with ~1.2% fees
    assert abs(want / gross - 1) < abs(without / gross - 1)


def test_old_short_events_still_work():
    b = bytearray(trade_event(False, 500, 85, 1, 1, virtual=0)[:200])
    assert virtual_quote(bytes(b), False) == 0 and virtual_quote(bytes(b), True) == 0


def test_calls_with_the_old_wrong_prices_are_not_counted(tmp_path):
    path = tmp_path / "calls.jsonl"
    old = dict(mint="M", pool="P", t=1.0, price=100.0, dip=40.0, hi=130.0, lo=90.0, outcome="win")
    path.write_text(json.dumps(old) + "\n" + json.dumps(dict(old, t=2.0, pv=2, outcome="loss")) + "\n")
    dc = DipCaller(send=lambda m: None, calls_path=str(path))
    assert dc.stats_line() == "0 wins / 1 losses / 0 flat from 1 scored calls"
    pools = tmp_path / "pools.json"
    pools.write_text(json.dumps([{"pool": "P", "mint": "M", "created": 0, "mcap0": 1, "trades": []}]))
    assert not DipCaller(send=lambda m: None, calls_path=None, pools_path=str(pools)).pools


def test_a_cut_stream_comes_straight_back(monkeypatch):
    """The free public RPC cuts a stream every couple of minutes; a dead one is not hammered."""
    import websocket
    now, waits = [1000.0], []

    class Ws:
        def __init__(self):
            self.n = 0

        def send(self, _):
            pass

        def recv(self):
            self.n += 1
            if self.n == 1:
                return '{"result": 1}'                    # subscribed
            now[0] += 120 if not waits else 1             # the first one lasts 2 min, the next 1 s
            raise ConnectionError("Invalid close opcode 1006")

        def close(self):
            pass

    class Stop:
        def is_set(self):
            return len(waits) == 2

        def wait(self, s):
            waits.append(s)
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(websocket, "create_connection", lambda url, **kw: Ws())
    monkeypatch.setattr(DipCaller, "_watch_delay", lambda self, stop: None)
    dc = DipCaller(calls_path=None)
    dc.stream("wss://example", Stop())
    assert waits == [0.2, 3] and not dc.feed_ok and dc.down_since == 1121     # down since the second cut


def test_a_feed_that_runs_late_is_replaced(monkeypatch):
    """Two late checks in a row ask for a fresh connection; at most one swap every 2 minutes."""
    from memebot import rpcpool
    now, newest, slow = [1000.0], [1003], []

    class Stop:
        def __init__(self, checks):
            self.left = checks

        def wait(self, s):
            now[0] += s
            slow.append(dc.slow)
            self.left -= 1
            return self.left < 0
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(rpcpool, "newest_slot", lambda: newest[0])
    dc = DipCaller(calls_path=None)
    dc.feed_ok, dc.slot = True, 1000
    dc._watch_delay(Stop(5))
    assert not dc.slow and dc.delay == pytest.approx(0.66)                    # 3 blocks: normal
    newest[0] = 1030
    dc._watch_delay(Stop(1))
    assert not dc.slow and dc.delay == pytest.approx(6.6)                     # once can be a hiccup
    slow.clear()
    dc._watch_delay(Stop(3))
    assert slow == [False, False, True, True]


def test_swapping_a_late_feed_is_quick_and_counts_as_no_drop(monkeypatch):
    import websocket
    made = []

    class Ws:
        def __init__(self):
            self.n = 0

        def send(self, _):
            pass

        def recv(self):
            self.n += 1
            if self.n == 1:
                return '{"result": 1}'
            if len(made) == 2:
                stop.set()
            dc.slow = len(made) == 1                      # the first connection turns out to be late
            return '{"params": {"result": {"context": {"slot": 77}, "value": {"err": null, "logs": []}}}}'

        def close(self, timeout=3):
            assert timeout == 0                           # no waiting for the server's goodbye

    def connect(url, **options):
        made.append(url)
        return Ws()
    stop = threading.Event()
    monkeypatch.setattr(websocket, "create_connection", connect)
    monkeypatch.setattr(DipCaller, "_watch_delay", lambda self, stop: None)
    dc = DipCaller(calls_path=None)
    t = time.time()
    dc.stream("wss://example", stop)
    assert len(made) == 2 and dc.slot == 77 and not dc.drops and time.time() - t < 1
    assert len(dc.gaps) == 2 and dc.gaps[0][0] == 0.0 and dc.gaps[1][1] - dc.gaps[1][0] < 1
