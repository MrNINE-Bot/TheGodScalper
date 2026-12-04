import json
import time

from memebot.chainfeed import ChainLaunches
from memebot.config import Config, RunnerConfig
from memebot.learner import (GRID, Dataset, RunnerLearner, rule_from_cfg, simulate, std_mcap)
from memebot.settings import SettingsStore
from tests.test_runner import make_coin


def rec(net_at_3, after, buyers=50, share=0.3, created=0.0):
    """A recorded coin: stats at each grid time, then a price path."""
    snaps = {f"{t:g}": [buyers, 20, 0.1, 0, 0.0, 1, 0.2, net_at_3 if t >= 3 else 0, share]
             for t in GRID}
    path = [(0.5, 0.0), (3.0, net_at_3)] + [(3.0 + i, n) for i, n in enumerate(after, 1)]
    return {"mint": f"m{created}", "symbol": "X", "created": created, "snaps": snaps, "path": path}


def test_std_mcap_and_simulate_exits():
    assert abs(std_mcap(0) - 27.96) < 0.01 and std_mcap(85) > 400
    ex = (100, 30, 20, 60, 30)
    up = [(3, 10), (4, 60)]                        # 10 SOL -> 60 SOL net: > +100%
    assert simulate(up, 3.0, ex) == 100 - 5
    down = [(3, 10), (4, 0)]
    assert simulate(down, 3.0, ex) == -30 - 5 - 5
    flat = [(3, 10), (4, 10.2)]
    assert -6 < simulate(flat, 3.0, ex) < -3          # ~+1% move minus 5% costs


def test_dataset_first_match_and_backtest():
    recs = [rec(10, [60]), rec(10, [0]), rec(1, [60]), rec(10, [60], buyers=5)]
    ds = Dataset(recs)
    rule = rule_from_cfg(RunnerConfig(max_speed10_sec=999, max_top3_share=1))            # 40 buyers, net >= 8, 10% share, 3-6 min
    idx, gi = ds.entries(rule)
    assert list(idx) == [0, 1] and all(GRID[g] == 3 for g in gi)
    res = ds.backtest(rule, (100, 30, 20, 60, 30))
    assert res.n == 2 and res.win == 0.5


def test_learner_records_and_learns(tmp_path):
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    L = RunnerLearner(feed, tmp_path, min_coins=5)
    t0 = time.time() - 60
    mint = make_coin(feed, t0, buyers=30, size=0.4)
    L.observe(now=t0 + 70)
    L.observe(now=t0 + 200)                          # 3.3 min: snaps up to 3.25
    r = L.track[mint]
    assert "3.25" in r["snaps"] and r["snaps"]["3.25"][0] == 31
    L._finish(dict(r, created=time.time() - 50 * 60))   # pretend it's 50 min old
    assert L.recorded == 1 and len(L.load()) == 1
    # learning with too little data just reports progress
    assert "Collecting data" in L.learn(rule_from_cfg(RunnerConfig()), (300, 30, 20, 60, 30))
    # with data where a looser rule wins on the newest part, it suggests it
    d = tmp_path / "runner_data"
    d.mkdir(exist_ok=True)
    recs = []
    for i in range(400):
        win = i % 2 == 0
        recs.append(rec(5, [80] if win else [5.5], created=1000 + i))   # net 5 < default 8
    (d / "x.jsonl").write_text("\n".join(json.dumps(x) for x in recs))
    L.min_coins = 100
    txt = L.learn(rule_from_cfg(RunnerConfig()), (300, 30, 20, 60, 30))
    assert "Found a better rule" in txt and L.suggestion
    vals = L.apply_values()
    assert vals["rnet"] <= 5 and "tp" in vals


def test_apply_learned_sticks_to_runner_mode(tmp_path):
    cfg = Config()
    st = SettingsStore(cfg, tmp_path / "s.json")
    st.set("tp", 60)
    st.mode_on("runner")
    st.apply_learned({"rnet": 4, "rbuyers": 60, "tp": 500, "sl": 40})
    assert cfg.runner.min_net_sol == 4 and cfg.risk.take_profit_pct == 500
    st.mode_off()
    assert cfg.risk.take_profit_pct == 60            # normal mode keeps your own TP
    st.mode_on("runner")
    assert cfg.risk.take_profit_pct == 500 and cfg.risk.stop_loss_pct == 40
    st2 = SettingsStore(Config(), tmp_path / "s.json")
    assert st2.runner_exits["tp"] == 500 and st2.cfg.runner.min_buyers == 60


def test_learn_command(tmp_path):
    from tests.test_degen import say
    from tests.test_telegram import make_bot
    bot, fake = make_bot(tmp_path)
    assert "Not recording" in say(bot, fake, "/learn")
    assert "No suggestion" in say(bot, fake, "/learn apply")
    bot.learner.suggestion = {"rule": (2, 8, 60, 0, 99, 1, 99, 99, 99, 4, 0.1, 10, 0.3, 0, 2, 5, 20),
                              "exits": (200, 30, 20, 60, 30)}
    txt = say(bot, fake, "/learn apply")
    assert "Applied" in txt and bot.cfg.runner.min_buyers == 60 and bot.cfg.runner.max_wallet_sol == 5
    assert "→ <b>1</b>" in say(bot, fake, "/learn auto on") and bot.cfg.runner.learn_auto


def test_curve_cap_and_recent_buyers():
    from memebot.learner import net_at_progress
    assert 30 < net_at_progress(70) < 34 and 80 < net_at_progress(100) < 90   # ~85 SOL fills the curve
    recs = [rec(10, [60]), rec(40, [80])]              # 2nd coin is already ~80% up the curve
    rule = rule_from_cfg(RunnerConfig(max_speed10_sec=999, max_top3_share=1))
    assert list(Dataset(recs).entries(rule)[0]) == [0, 1]
    assert list(Dataset(recs, net_at_progress(70)).entries(rule)[0]) == [0]
    # old records have no "buyers in the last minute": they pass; new ones are filtered
    recs[0]["snaps"] = {k: v + [999, 1, 0, 1] for k, v in recs[0]["snaps"].items()}
    live = rule_from_cfg(RunnerConfig(max_speed10_sec=999, max_top3_share=1, min_recent_buyers=2))
    assert list(Dataset(recs).entries(live)[0]) == [1]
