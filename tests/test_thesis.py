from memebot.config import RiskConfig
from memebot.thesis import build


def test_runner_thesis_has_signals_plan_and_disclosure():
    why = ("🏃 runner pattern: 77 buyers (57 real) | 10 buyers in 0s | top3 18% | score 29 | curve 50%")
    private, post = build("GOAT", "A8e3pump", why, "RugCheck ok", RiskConfig(), "runner", "paper")
    assert "Thesis $GOAT" in private and "• 77 buyers (57 real)" in private
    assert "score" not in private.split("Signals")[1].split("Safety")[0]
    assert "stop -" in private and "paper trade" in private
    assert post.startswith("$GOAT:") and "Disclosure: my bot bought this (paper trade)" in post
    assert post.endswith("CA: A8e3pump")


def test_live_and_kol():
    private, post = build("X", "mint", "👑 KOL ansem bought 2 SOL", "ok", RiskConfig(), "", "live")
    assert "wallets you follow" in private and "real SOL at risk" in private
    assert "(paper trade)" not in post
