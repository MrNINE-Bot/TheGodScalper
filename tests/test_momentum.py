"""Runner mode + momentum add-on: momentum coins are bought with their own exits."""
import time

from memebot.config import Config
from memebot.dexscreener import PairSnapshot
from memebot.settings import momentum_exits, preset_scan


def pumping(token, price=1e-6, change_m5=15.0, **kw):
    base = dict(token=token, symbol="MOMO", pair_address="P" + token, dex="pumpswap",
                quote_symbol="SOL", price_native=price, price_usd=price * 200,
                liquidity_usd=80_000, fdv=400_000, volume_m5=20_000, volume_h1=150_000,
                buys_m5=120, sells_m5=40, change_m5=change_m5, change_h1=80.0,
                created_at_ms=int((time.time() - 3 * 3600) * 1000))
    base.update(kw)
    return PairSnapshot(**base)


def test_preset_scan_leaves_running_config_alone():
    cfg = Config()
    before = (cfg.scan.min_price_change_m5, list(cfg.scan.allowed_dexes))
    sc = preset_scan(cfg, "momentum")
    assert sc.min_price_change_m5 == 8 and sorted(sc.allowed_dexes) == ["pumpfun", "pumpswap"]
    assert (cfg.scan.min_price_change_m5, list(cfg.scan.allowed_dexes)) == before
    ex = momentum_exits(cfg)
    assert ex["take_profit_pct"] == 40 and ex["stop_loss_pct"] == 20


def test_runner_mode_buys_momentum_coins_with_own_exits(tmp_path, monkeypatch):
    from tests.test_degen import say
    from tests.test_telegram import make_bot
    bot, fake = make_bot(tmp_path)
    monkeypatch.setattr(bot.chain, "start", lambda: None)
    monkeypatch.setattr(bot.learner, "start", lambda: None)
    monkeypatch.setattr(bot.safety, "is_safe", lambda t: (True, "ok"))
    monkeypatch.setattr(bot.safety, "crowd", lambda t: (True, "250 transactions on pump.fun"))
    bot.chain.live_since = time.time() - 3600
    assert "rmomentum 1" in say(bot, fake, "/runner on")            # hint how to add momentum
    assert bot.cfg.risk.take_profit_pct == 300                       # runner exits

    hot, flat = "HOTmint", "FLATmint"
    snaps = {hot: pumping(hot), flat: pumping(flat, change_m5=1.0)}  # flat: no momentum
    monkeypatch.setattr(bot.dex, "discover_tokens", lambda: [hot, flat])
    monkeypatch.setattr(bot.dex, "best_pairs", lambda watch: {t: snaps[t] for t in watch if t in snaps})
    bot.gecko = None

    bot.tick()                                                        # add-on off: nothing
    assert not bot.pf.positions

    assert "→ <b>1</b>" in say(bot, fake, "/set rmomentum 1") or bot.cfg.runner.momentum
    assert "Momentum ON" in bot.settings.show_runner()
    bot.tick()
    assert list(bot.pf.positions) == [hot]
    pos = bot.pf.positions[hot]
    assert pos.source == "momentum" and pos.exits["take_profit_pct"] == 40
    assert bot.journal.open[hot]["source"] == "momentum"
    assert any("momentum" in m["text"] and "TP +40%" in m["text"] for m in fake.sent)

    snaps[hot] = pumping(hot, price=1.2e-6)                           # +20%: hold
    bot.tick()
    assert hot in bot.pf.positions
    snaps[hot] = pumping(hot, price=1.45e-6)                          # +45%: momentum TP (40), not runner TP (300)
    bot.tick()
    assert hot not in bot.pf.positions
    assert "take profit" in bot.pf.trades[-1].reason
    assert bot.journal.records()[-1]["source"] == "momentum"


def test_old_state_files_still_load(tmp_path):
    import json
    from memebot.portfolio import Portfolio
    p = tmp_path / "state.json"
    Portfolio.load(p, 2.0).save(p)
    d = json.loads(p.read_text())
    d["positions"] = {"X": {"token": "X", "symbol": "X", "entry_price": 1.0, "amount": 1.0,
                            "cost_sol": 0.1, "opened_at": 0.0, "peak_price": 1.0}}
    p.write_text(json.dumps(d))
    pos = Portfolio.load(p, 2.0).positions["X"]
    assert pos.exits == {} and pos.source == ""
