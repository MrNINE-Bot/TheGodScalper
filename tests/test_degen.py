import struct
import time

from memebot.pumpfun import INITIAL_REAL_TOKENS, Curve, PumpLaunches, decode_curve
from memebot.portfolio import Position
from tests.test_telegram import make_bot, snap


def say(bot, fake, text):
    n = len(fake.sent)
    bot.tg.handle_update({"update_id": 1, "message": {"chat": {"id": 42}, "text": text}})
    return "\n".join(m["text"] for m in fake.sent[n:]) or fake.sent[-1]["text"]


def raw_curve(real_tokens, vsol=40e9, vtok=800e12, complete=0):
    return b"\0" * 8 + struct.pack("<5Q", int(vtok), int(vsol), int(real_tokens), 5, 10**15) \
        + bytes([complete]) + b"\0" * 32


def test_decode_curve():
    c = decode_curve(raw_curve(INITIAL_REAL_TOKENS))
    assert c.progress == 0 and not c.complete
    c = decode_curve(raw_curve(INITIAL_REAL_TOKENS * 0.2))
    assert abs(c.progress - 80) < 1e-6
    assert abs(c.price_sol - (40 / 800e6)) < 1e-15
    assert decode_curve(raw_curve(0, complete=1)).complete


def test_degen_on_off_restores(tmp_path):
    bot, fake = make_bot(tmp_path)
    say(bot, fake, "/set tp 70")
    txt = say(bot, fake, "/degen on")
    assert "DEGEN MODE ON" in txt
    sc, r = bot.cfg.scan, bot.cfg.risk
    assert sc.use_pumpportal and sc.allowed_dexes == ["pumpfun"] and sc.interval_sec == 5
    assert r.take_profit_pct == 35 and r.exit_bonding_progress_pct == 80
    assert "DEGEN" in say(bot, fake, "/status")
    bot2, _ = make_bot(tmp_path)                     # survives restart
    assert bot2.settings.degen and bot2.cfg.scan.use_pumpportal
    say(bot, fake, "/degen off")
    assert not bot.cfg.scan.use_pumpportal
    assert bot.cfg.risk.take_profit_pct == 70 and bot.cfg.scan.interval_sec == 30
    assert bot.cfg.risk.exit_bonding_progress_pct == 100


def test_focus_turns_degen_off(tmp_path):
    bot, fake = make_bot(tmp_path)
    say(bot, fake, "/degen on")
    say(bot, fake, "/focus graduated")
    assert not bot.settings.degen and bot.cfg.risk.take_profit_pct == 60
    assert bot.cfg.scan.allowed_dexes == ["pumpswap"]


def test_sells_before_graduation_using_chain_price(tmp_path):
    bot, fake = make_bot(tmp_path)
    say(bot, fake, "/degen on")
    bot.pf.open(Position("T1", "SNIPE", 1e-6, 1e5, 0.1, time.time(), 1e-6))
    # DexScreener price is stale/flat; chain says +10% and curve 70% -> hold
    bot.manage_positions({"T1": snap(price=1e-6)}, curves={"T1": Curve(1.1e-6, 70, False, 50)})
    assert bot.pf.positions and bot.pf.positions["T1"].peak_price == 1.1e-6
    # curve reaches 82% -> exit before graduation
    bot.manage_positions({"T1": snap(price=1e-6)}, curves={"T1": Curve(1.2e-6, 82, False, 70)})
    assert not bot.pf.positions
    assert any("before graduation" in m["text"] for m in fake.sent)


def test_launch_scheduler():
    pl = PumpLaunches(first_check_sec=50)
    now = time.time()
    pl.add("NEW", "c1", now - 10)       # too young to look up
    pl.add("DUE", "c2", now - 60)
    pl.add("DEAD", "c3", now - 70)
    assert pl.to_check(now) == ["DEAD", "DUE"] or set(pl.to_check(now)) == {"DUE", "DEAD"}
    active = snap(token="DUE")
    active.buys_m5 = 30
    dead = snap(token="DEAD")
    dead.buys_m5, dead.volume_m5 = 0, 0
    pl.update(["DUE", "DEAD"], {"DUE": active, "DEAD": dead}, now=now)
    assert "DEAD" not in pl.launches and pl.launches["DUE"].hot_until > now
    assert pl.to_check(now + 5) == ["DUE"]   # hot coins re-checked every cycle
