import time

import pytest

from memebot.xfeed import J7Auth, XBuzz
from tests.test_telegram import make_bot, snap

MINT = "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"


def post(pid, handle, followers, text, ca=None, verified=False):
    p = {"id": pid, "text": text, "tweetUrl": f"https://x.com/{handle}/status/{pid}",
         "author": {"handle": handle, "followersCount": followers, "verified": verified}}
    if ca:
        p["contractAddress"] = ca
    return p


def test_buzz_counts_each_account_once():
    xb = XBuzz(min_followers=10_000)
    xb.add_post(post("1", "whale", 1_000_000, "aping this", ca=MINT))
    xb.add_post(post("2", "whale", 1_000_000, f"still holding {MINT}"))
    xb.add_post(post("3", "smallguy", 500, f"look {MINT}"))
    b = xb.buzz(MINT)
    assert 3.0 <= b.score < 3.5          # 1M = 3.0, small account 0.25
    assert "@whale (1.0M)" in b.summary()
    assert xb.mentioned_mints() == [MINT]


def test_narrative_match_and_expiry():
    xb = XBuzz(window_min=10, min_followers=10_000)
    now = time.time()
    xb.add_post(post("1", "elon", 200_000_000, "Bring back Kekius soon"), now=now)
    xb.add_post(post("2", "kol", 50_000, "kekius is everywhere"), now=now)
    b = xb.buzz("SomeOtherMint", symbol="KEKIUS", name="Kekius Maximus", now=now)
    assert b.narrative == "kekius" and b.score == pytest.approx(1.5)
    assert xb.buzz("x", symbol="THE").score == 0          # stopwords ignored
    assert xb.buzz("x", symbol="KEKIUS", now=now + 11 * 60).score == 0   # expired


def test_token_meta_before_and_after_post():
    xb = XBuzz()
    xb.add_token_meta({"id": "9", "mint": MINT, "tokenMeta": {"mint": MINT}})
    xb.add_post(post("9", "kol", 100_000, "new gem"))
    assert xb.buzz(MINT).mentions[0].handle == "kol"


def test_xmode_only_and_boost(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.safety.is_safe = lambda t: (True, "ok")
    bot.safety.crowd = lambda t: (True, "")
    weak = snap(token=MINT)
    weak.buys_m5, weak.change_m5, weak.volume_h1 = 10, 0.5, 15_000   # fails normal filters
    weak.created_at_ms = int((time.time() - 3600) * 1000)
    weak.sells_m5, weak.fdv, weak.liquidity_usd = 5, 1_000_000, 50_000
    bot.cfg.scan.x_mode = "boost"
    bot.look_for_entries([MINT], {MINT: weak})
    assert not bot.pf.positions                           # no buzz: normal filters
    bot.xbuzz.add_post(post("1", "kol", 300_000, "this one", ca=MINT))
    bot.look_for_entries([MINT], {MINT: weak})
    assert MINT in bot.pf.positions                       # buzz: looser filters
    assert "🐦 X: @kol" in fake.sent[-1]["text"]


def test_xmode_only_blocks_without_buzz(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.safety.is_safe = lambda t: (True, "ok")
    bot.safety.crowd = lambda t: (True, "")
    good = snap(token="NOBUZZ")
    good.buys_m5, good.change_m5, good.volume_h1, good.sells_m5 = 50, 5, 100_000, 10
    good.created_at_ms = int((time.time() - 3600) * 1000)
    good.fdv, good.liquidity_usd = 1_000_000, 50_000
    bot.cfg.scan.x_mode = "only"
    bot.look_for_entries(["NOBUZZ"], {"NOBUZZ": good})
    assert not bot.pf.positions


def test_set_xmode_and_xtrend(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.tg.handle_update({"update_id": 1, "message": {"chat": {"id": 42}, "text": "/set xmode boost"}})
    assert bot.cfg.scan.x_mode == "boost" and "boost" in fake.sent[-1]["text"]
    bot.tg.handle_update({"update_id": 2, "message": {"chat": {"id": 42}, "text": "/set xmode maybe"}})
    assert "off, boost or only" in fake.sent[-1]["text"]
    bot.tg.handle_update({"update_id": 3, "message": {"chat": {"id": 42}, "text": "/xtrend"}})
    assert "not set up" in fake.sent[-1]["text"]


class FakeResp:
    def __init__(self, status, body, new_rt=None):
        self.status_code, self._body = status, body
        self.headers = {"content-type": "application/json"}
        self.cookies = {"__Host-j7_rt": new_rt} if new_rt else {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_refresh_token_rotates_and_is_saved(tmp_path, monkeypatch):
    f = tmp_path / "j7_refresh_token.txt"
    f.write_text("RT-OLD")
    auth = J7Auth(f)
    sent = []

    def fake_post(url, headers, cookies, timeout):
        sent.append((headers, cookies))
        return FakeResp(200, {"success": True, "token": "JWT1", "username": "me"}, new_rt="RT-NEW")
    monkeypatch.setattr(auth.s, "post", fake_post)
    assert auth.token() == "JWT1"
    assert f.read_text() == "RT-NEW"                       # newest token saved
    assert sent[0][0] == {"Origin": "https://j7tracker.io", "X-J7-Auth": "1"}
    assert sent[0][1] == {"__Host-j7_rt": "RT-OLD"}
    auth.token(force=True)
    assert sent[1][1] == {"__Host-j7_rt": "RT-NEW"}       # never reuses the old one


def test_refresh_401_is_clear(tmp_path, monkeypatch):
    f = tmp_path / "t.txt"
    f.write_text("RT")
    auth = J7Auth(f)
    monkeypatch.setattr(auth.s, "post", lambda *a, **k: FakeResp(401, {"reason": "reused"}))
    with pytest.raises(PermissionError, match="reused"):
        auth.token()
