import struct
import time

from memebot.chainfeed import TRADE_EVENT, ChainLaunches
from memebot.config import KolConfig
from memebot.pumpfun import Curve
from memebot.solkeys import Keypair, b58decode
from tests.test_degen import say
from tests.test_telegram import make_bot
import os


def wallet() -> str:
    return Keypair(os.urandom(32)).pubkey()


def trade(mint: str, user: str, sol: float, buy=True, vsol=40e9, vtok=8e14, rtok=5.2e14):
    return (TRADE_EVENT + b58decode(mint) + struct.pack("<QQB", int(sol * 1e9), 1000, int(buy))
            + b58decode(user) + struct.pack("<qQQQQ", 0, int(vsol), int(vtok), 0, int(rtok)))


def test_kol_signals_and_sells():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    a, b, other, mint = wallet(), wallet(), wallet(), wallet()
    feed.kols = {a: "alpha", b: "beta"}
    now = time.time()
    feed.handle_event(trade(mint, other, 2.0), now)           # not followed: ignored
    feed.handle_event(trade(mint, a, 0.1), now)               # test buy: too small
    assert feed.kol_signals(KolConfig(), now) == []
    feed.handle_event(trade(mint, a, 1.0), now)
    sig = feed.kol_signals(KolConfig(), now)[0]
    assert sig["names"] == ["alpha"] and abs(sig["price"] - 40 / 800_000_000) < 1e-15
    assert 30 < sig["progress"] < 40                           # 5.2e14 of 7.931e14 left
    assert feed.kol_signals(KolConfig(min_kols=2), now) == []
    assert feed.kol_signals(KolConfig(), now + 60) == []       # stale
    feed.handle_event(trade(mint, b, 0.5), now + 30)
    assert feed.kol_signals(KolConfig(min_kols=2), now + 31)[0]["names"] == ["alpha", "beta"]
    assert feed.kol_sold(mint, [a], now) is None
    feed.handle_event(trade(mint, a, 0.9, buy=False), now + 40)
    assert feed.kol_sold(mint, [a], now) == "alpha" and feed.kol_sold(mint, [b], now) is None


def test_bot_copies_kol_and_sells_with_them(tmp_path, monkeypatch):
    from memebot import bot as botmod
    bot, fake = make_bot(tmp_path)
    k, mint = wallet(), wallet()
    assert "not a Solana wallet" in say(bot, fake, "/kol add hello")
    assert "Following <b>Ansem</b>" in say(bot, fake, f"/kol add {k} Ansem")
    assert "KOL copy mode (1/0)" in say(bot, fake, "/kol on") and bot.cfg.kol.enabled
    price = {"p": 5.2e-8}
    monkeypatch.setattr(botmod, "read_curves",
                        lambda rpc, mints, keys=None: {m: Curve(price["p"], 35.0, False, 10.0)
                                                       for m in mints})
    monkeypatch.setattr(bot.safety, "is_safe", lambda t: (True, "ok"))
    bot.chain.handle_event(trade(mint, k, 1.5))
    assert bot.kol_wake.is_set()
    bot.look_for_kols()
    assert list(bot.pf.positions) == [mint]
    assert "KOL Ansem bought 1.50 SOL" in fake.sent[-1]["text"]
    assert bot.journal.open[mint]["kols"] == [k]
    # they sell -> we sell
    price["p"] = 7e-8
    bot.chain.handle_event(trade(mint, k, 2.0, buy=False))
    bot.look_for_kols()
    assert not bot.pf.positions and "KOL Ansem sold" in fake.sent[-1]["text"]
    txt = say(bot, fake, "/kol")
    assert "Ansem" in txt and "1 copies" in txt
    # chasing: price already far above the KOL's buy -> skip
    mint2 = wallet()
    bot.chain.handle_event(trade(mint2, k, 1.0))
    price["p"] = 1e-7
    bot.look_for_kols()
    assert mint2 not in bot.pf.positions
    assert "Removed 1" in say(bot, fake, "/kol remove Ansem") and not bot.chain.kols
    assert "{}" in (tmp_path / "kol_wallets.json").read_text() or \
        (tmp_path / "kol_wallets.json").read_text().strip() == "{}"
