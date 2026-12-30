import time

from memebot.pumpcalls import Caller, PumpCallouts
from tests.test_telegram import make_bot, snap

MINT = "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"


def callout(mint=MINT, uid="u1", name="caller1", bought=0, chain="solana"):
    return {"coinMint": mint, "symbol": "GEM", "chain": chain, "marketCap": 12000,
            "position": {"userId": uid, "userName": name, "amountBoughtUsd": bought}}


def test_weights_top_callers_and_skin_in_game():
    pc = PumpCallouts("k")
    pc.callers = {"top": Caller(rank=3, two_x_pct=30, avg_multiple=1.8)}
    pc.add(callout(uid="nobody"))
    assert pc.score(MINT)[0] == 0.5
    pc.add(callout(uid="nobody"))                     # same caller twice counts once
    assert pc.score(MINT)[0] == 0.5
    pc.add(callout(uid="top", name="alpha", bought=200))
    score, txt = pc.score(MINT)
    assert score == 0.5 + 1.5 + 1.5 + 0.25
    assert "#3 caller alpha (30% hit 2x) +1 more" in txt


def test_ignores_other_chains_and_expires():
    pc = PumpCallouts("k", window_min=10)
    pc.add(callout(mint="0x" + "a" * 40, chain="base"))
    assert pc.called_mints() == []
    now = time.time()
    pc.add(callout(), now=now)
    assert pc.called_mints(now=now) == [MINT]
    assert pc.called_mints(now=now + 11 * 60) == []


class FakeStream:
    status_code = 200
    headers = {}

    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_lines(self, decode_unicode=True):
        yield from self.lines


def test_sse_stream_parsing_and_resume(monkeypatch):
    pc = PumpCallouts("k")
    pc.last_event_id = "prev"                          # skip the initial feed read
    import json
    lines = ["retry: 2000", "", "id: 1-0", "event: callout",
             "data: " + json.dumps(callout(uid="a")), "", ": ping", "",
             "id: 2-0", "event: callout", "data: " + json.dumps(callout(uid="b")), "",
             ": closing, reconnect with Last-Event-ID"]
    seen = {}

    def fake_get(url, headers=None, stream=False, timeout=None, **k):
        seen["headers"] = headers
        return FakeStream(lines)
    monkeypatch.setattr(pc.s, "get", fake_get)
    assert pc._stream_once() == 2                      # server closed: reconnect soon
    assert seen["headers"]["Last-Event-ID"] == "prev"
    assert pc.last_event_id == "2-0" and pc.score(MINT)[0] == 1.0


def test_limit_event_pauses_stream(monkeypatch):
    pc = PumpCallouts("k")
    pc.last_event_id = "x"
    monkeypatch.setattr(pc.s, "get", lambda *a, **k: FakeStream(
        ["event: limit", 'data: {"limit":250000}', ""]))
    assert pc._stream_once() == 3600


def test_callouts_boost_entry(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.safety.is_safe = lambda t: (True, "ok")
    bot.safety.crowd = lambda t: (True, "")
    bot.cfg.scan.x_mode = "boost"
    bot.calls.key = "k"
    bot.calls.smart_money = lambda t: (0.0, "", False)
    bot.calls.callers = {"top": Caller(1, 40, 2.0)}
    weak = snap(token=MINT)
    weak.buys_m5, weak.change_m5, weak.volume_h1, weak.sells_m5 = 10, 0.5, 15_000, 5
    weak.created_at_ms = int((time.time() - 3600) * 1000)
    weak.fdv, weak.liquidity_usd = 1_000_000, 50_000
    bot.look_for_entries([MINT], {MINT: weak})
    assert not bot.pf.positions
    bot.calls.add(callout(uid="top", name="alpha"))
    bot.look_for_entries([MINT], {MINT: weak})
    assert MINT in bot.pf.positions
    assert "pump.fun calls: #1 caller alpha" in fake.sent[-1]["text"]


def test_smart_money_buyers_and_dumpers():
    from memebot.pumpcalls import PumpCallouts
    pc = PumpCallouts("pf_live_test", window_min=30)
    now = 1_800_000_000
    data = {"traders": [{"userId": "a", "bestRank": 3}, {"userId": "b", "bestRank": 40},
                        {"userId": "c", "bestRank": 20}],
            "trades": [{"userId": "a", "isBuy": True, "amountUsd": 500, "timestamp": (now - 60) * 1000},
                       {"userId": "b", "isBuy": True, "amountUsd": 100, "timestamp": now - 120},
                       {"userId": "c", "isBuy": True, "amountUsd": 900, "timestamp": now - 7200}]}
    score, txt, dumping = pc.score_smart_money(data, now=now)
    assert score == 2.5 and not dumping          # c's trade is too old
    assert "2 top traders bought $600" in txt and "#3" in txt

    data["trades"] = [{"userId": u, "isBuy": False, "amountUsd": 300,
                       "timestamp": "2027-01-15T08:00:00Z"} for u in "ab"]
    from memebot.pumpcalls import _iso
    score, txt, dumping = pc.score_smart_money(data, now=_iso("2027-01-15T08:05:00Z"))
    assert score == 0 and dumping and "selling" in txt


def test_trending_and_unconfigured():
    from memebot.pumpcalls import PumpCallouts
    assert PumpCallouts(None).trending_mints() == []
    assert PumpCallouts(None).smart_money("x") == (0.0, "", False)
    pc = PumpCallouts("k")
    mint = "So11111111111111111111111111111111111111112"
    pc._get = lambda path, **p: {"coins": [{"coinMint": mint, "chain": "solana"},
                                           {"coinMint": "0xabc", "chain": "base"}]}
    assert pc.trending_mints() == [mint]
