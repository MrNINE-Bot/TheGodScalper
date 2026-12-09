import time

from memebot.portfolio import Position
from tests.test_telegram import make_bot, snap, update


def say(bot, fake, text):
    n = len(fake.sent)
    bot.tg.handle_update(update(42, text))
    return "\n".join(m["text"] for m in fake.sent[n:]) or fake.sent[-1]["text"]


def test_set_tp_sl_applies_and_persists(tmp_path):
    bot, fake = make_bot(tmp_path)
    assert "80" in say(bot, fake, "/set tp 80%")
    assert bot.cfg.risk.take_profit_pct == 80
    say(bot, fake, "/set sl 15")
    say(bot, fake, "/set slippage 5")
    assert bot.cfg.execution.slippage_bps == 500
    bot2, _ = make_bot(tmp_path)                 # restart keeps changes
    assert bot2.cfg.risk.take_profit_pct == 80 and bot2.cfg.risk.stop_loss_pct == 15
    assert bot2.cfg.execution.slippage_bps == 500


def test_validation(tmp_path):
    bot, fake = make_bot(tmp_path)
    assert "between" in say(bot, fake, "/set sl 150")
    assert bot.cfg.risk.stop_loss_pct == 20
    assert "not a number" in say(bot, fake, "/set tp abc")
    assert "Unknown setting" in say(bot, fake, "/set takeprofit 50")
    assert "Usage" in say(bot, fake, "/set tp")
    say(bot, fake, "/set maxopen 4.6")
    assert bot.cfg.risk.max_open_positions == 5


def test_reset_and_show(tmp_path):
    bot, fake = make_bot(tmp_path)
    say(bot, fake, "/set tp 200")
    txt = say(bot, fake, "/settings")
    assert "Take profit" in txt and "200%" in txt and "✏️" in txt
    say(bot, fake, "/resetsettings")
    assert bot.cfg.risk.take_profit_pct == 60
    bot2, _ = make_bot(tmp_path)
    assert bot2.cfg.risk.take_profit_pct == 60


def test_new_tp_affects_open_position(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.pf.open(Position("T1", "X", 1e-6, 1e5, 0.1, time.time(), 1e-6))
    bot.manage_positions({"T1": snap(price=1.3e-6)})   # +30%: below default TP 60
    assert bot.pf.positions
    say(bot, fake, "/set tp 25")
    bot.manage_positions({"T1": snap(price=1.3e-6)})
    assert not bot.pf.positions
