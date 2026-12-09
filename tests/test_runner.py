import struct
import time

from solders.keypair import Keypair

from memebot.chainfeed import CREATE_EVENT, TRADE_EVENT, ChainLaunches
from memebot.config import Config, RunnerConfig
from memebot.settings import SettingsStore


def pk():
    return Keypair().pubkey()


def s(x: str) -> bytes:
    b = x.encode()
    return struct.pack("<I", len(b)) + b


def create(mint, curve, dev):
    return CREATE_EVENT + s("Runner Coin") + s("RUN") + s("https://x/y.json") + \
        bytes(mint) + bytes(curve) + bytes(dev) + bytes(32)


def trade(mint, user, sol, buy=True):
    return (TRADE_EVENT + bytes(mint) + struct.pack("<QQB", int(sol * 1e9), 1000, int(buy))
            + bytes(user) + struct.pack("<qQQQQ", 0, 30 * 10**9, 10**15, 0, 0))


STRICT = RunnerConfig(min_age_min=1.5, max_age_min=6, min_buyers=20, min_real_buyers=5,
                      max_dev_buy_sol=0.5, max_snipe_sol=0.5, max_dev_launches=2,
                      max_avg_buy_sol=0.15, min_net_sol=0, min_net_share=0, allow_dev_sold=False,
                      min_recent_buyers=0)


def make_coin(feed, now, buyers=25, dev_buy=0.1, snipe=0.0, dev_sells=False, size=0.05,
              start=2, gap=0.5, recent=0):
    mint, curve, dev = pk(), pk(), pk()
    feed.handle_event(create(mint, curve, dev), now)
    feed.handle_event(trade(mint, dev, dev_buy), now)
    if snipe:
        feed.handle_event(trade(mint, pk(), snipe), now + 1)
    for i in range(buyers):
        feed.handle_event(trade(mint, pk(), size), now + start + i * gap)
    feed.handle_event(trade(mint, pk(), 0.02, buy=False), now + 60)
    for _ in range(recent):                  # still being bought right now
        feed.handle_event(trade(mint, pk(), size), time.time())
    if dev_sells:
        feed.handle_event(trade(mint, dev, 0.05, buy=False), now + 70)
    return str(mint)


def test_decode_and_runner_rules():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    t0 = time.time() - 180                  # coins launched 3 minutes ago
    good = make_coin(feed, t0)
    big_dev = make_coin(feed, t0, dev_buy=3)
    sniped = make_coin(feed, t0, snipe=2)
    dumped = make_coin(feed, t0, dev_sells=True)
    quiet = make_coin(feed, t0, buyers=4)
    c = feed.coins[good]
    assert c.symbol == "RUN" and c.n_buys == 26 and c.n_sells == 1
    assert abs(c.dev_buy - 0.1) < 1e-9 and len(c.buyers) == 26

    rn = STRICT
    hits = {m.mint: why for m, why in feed.matches(rn)}
    assert set(hits) == {good}
    assert "runner pattern" in hits[good]
    assert feed.check(feed.coins[big_dev], rn)[1].startswith("dev bought")
    assert feed.check(feed.coins[sniped], rn)[1].startswith("snipers")
    assert feed.check(feed.coins[dumped], rn)[1] == "dev sold"
    assert "buyers" in feed.check(feed.coins[quiet], rn)[1]
    # too young / too old
    assert not feed.check(c, rn, now=t0 + 30)[0]
    assert not feed.check(c, rn, now=t0 + 3600)[0]


def test_bots_and_serial_devs_do_not_count():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    now = time.time() - 180
    bot = Keypair()
    mints = []
    for _ in range(16):                     # one wallet buying 16 different coins = bot
        m, dev = pk(), pk()
        feed.handle_event(create(m, pk(), dev), now)
        feed.handle_event(trade(m, bot.pubkey(), 0.01), now + 10)
        mints.append(str(m))
    assert feed.is_bot(str(bot.pubkey()))
    assert feed.real_buyers(feed.coins[mints[0]]) == 0
    dev = pk()
    for _ in range(3):
        feed.handle_event(create(pk(), pk(), dev), now)
    assert feed.dev_launch_count(str(dev)) == 3


def test_default_rule_needs_real_money():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    t0 = time.time() - 240
    busy_but_fake = make_coin(feed, t0, buyers=60, size=0.05, recent=2)  # lots of wallets, ~3 SOL
    real = make_coin(feed, t0, buyers=45, size=0.3, recent=2)            # 14 SOL net in
    rn = RunnerConfig()
    assert feed.check(feed.coins[busy_but_fake], rn)[1].startswith("net")
    assert feed.check(feed.coins[real], rn)[0]
    # wash trading: big buys matched by big sells -> tiny net share
    wash = make_coin(feed, t0, buyers=30, size=0.4, recent=2)
    c = feed.coins[wash]
    c.sell_sol += 11.5                       # net 0.6 of 12.1 SOL bought = 5%
    assert not feed.check(c, RunnerConfig(min_net_sol=0))[0]


def test_runner_mode_toggle_restores(tmp_path):
    cfg = Config()
    st = SettingsStore(cfg, tmp_path / "s.json")
    st.set("tp", 60)
    txt = st.mode_on("runner")
    assert "RUNNER MODE ON" in txt and st.runner and cfg.risk.take_profit_pct == 300
    assert st.focus_title() == "🏃 RUNNER"
    st.set("rbuyers", 30)
    assert cfg.runner.min_buyers == 30
    st2 = SettingsStore(Config(), tmp_path / "s.json")
    assert st2.runner and st2.cfg.runner.min_buyers == 30
    st.mode_on("degen")                      # switching modes keeps the original settings
    assert st.degen and not st.runner
    st.mode_off()
    assert st.mode is None and cfg.risk.take_profit_pct == 60


def test_bot_buys_runner_in_paper(tmp_path, monkeypatch):
    from memebot import bot as botmod
    from memebot.pumpfun import Curve
    from tests.test_degen import say
    from tests.test_telegram import make_bot
    bot, fake = make_bot(tmp_path)
    monkeypatch.setattr(bot.chain, "start", lambda: None)
    bot.chain.live_since = time.time() - 3600
    assert "RUNNER MODE ON" in say(bot, fake, "/runner on")
    bot.cfg.runner = STRICT
    good = make_coin(bot.chain, time.time() - 180)
    make_coin(bot.chain, time.time() - 180, dev_buy=5)          # must be skipped
    monkeypatch.setattr(botmod, "read_curves",
                        lambda rpc, mints, keys=None: {m: Curve(3e-8, 12.0, False, 1.0) for m in mints})
    monkeypatch.setattr(bot.safety, "is_safe", lambda t: (True, "ok"))
    bot.look_for_runners()
    assert list(bot.pf.positions) == [good]
    assert "runner pattern" in fake.sent[-1]["text"]
    bot.look_for_runners()                                         # no double buy
    assert len(bot.pf.positions) == 1
    # the trade is journaled with the coin's stats, and the sell closes the record
    assert bot.journal.open[good]["feats"]["buyers"] >= 25
    bot.manage_positions({}, curves={good: Curve(1.35e-7, 40.0, False, 5.0)})  # +350%: TP
    rec = bot.journal.records()[-1]
    assert rec["mint"] == good and rec["chart_pct"] == 350 and not rec["live"]
    assert 330 < rec["real_pct"] < 350                                # paper fees
    assert "What my own trades say" in say(bot, fake, "/learn trades")
    assert "OFF" in say(bot, fake, "/runner off")


def test_speed_concentration_and_smart_wallets(tmp_path):
    feed = ChainLaunches("https://api.mainnet-beta.solana.com", tmp_path / "smart.json")
    t0 = time.time() - 240
    fast = make_coin(feed, t0 - 30, buyers=45, size=0.3, start=30, gap=1)  # slow: from second 30
    c = feed.coins[fast]
    assert 30 <= c.speed10 <= 40 and c.top3_share < 0.2
    rn = RunnerConfig(max_speed10_sec=10, min_recent_buyers=0)
    assert feed.check(c, rn)[1].startswith("10 buyers took")
    rn = RunnerConfig(max_speed10_sec=999, max_top3_share=0.05, min_recent_buyers=0)
    assert "top 3" in feed.check(c, rn)[1]
    # smart wallets: early buyers of a coin that ran get credit when it's pruned
    early = sorted(c.early)[:3]
    c.max_net_after = 80                                    # it ran
    c.created -= 4000                                       # an hour later...
    feed.prune()
    assert fast not in feed.coins and all(feed.smart.is_smart(w) for w in early)
    feed.smart.save()
    again = ChainLaunches("https://api.mainnet-beta.solana.com", tmp_path / "smart.json")
    assert again.smart.known() >= 3
    # a new coin where a smart wallet buys early
    from solders.pubkey import Pubkey
    m2 = make_coin(again, time.time() - 200, buyers=45, size=0.3, recent=2)
    c2 = again.coins[m2]
    c2.early.add(early[0])
    assert again.smart.count(c2.early) == 1
    assert again.check(c2, RunnerConfig(min_smart_wallets=1))[0]
    assert not again.check(c2, RunnerConfig(min_smart_wallets=2))[0]
    assert "smart wallet" in again.summary(c2)


def test_recent_buyers_filter():
    from solders.pubkey import Pubkey
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    now = time.time()
    m = make_coin(feed, now - 200, buyers=45, size=0.3)     # all buying happened in the first 25 s
    c = feed.coins[m]
    assert feed.check(c, RunnerConfig(min_recent_buyers=0))[0]
    ok, why = feed.check(c, RunnerConfig(min_recent_buyers=2))
    assert not ok and why == "only 0 buyers in the last minute"
    assert not feed.check(c, RunnerConfig())[0]        # on by default
    for _ in range(3):
        feed.handle_event(trade(Pubkey.from_string(m), pk(), 0.2), time.time())
    assert feed.check(c, RunnerConfig(min_recent_buyers=2))[0]


def test_whale_filter():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    m = make_coin(feed, time.time() - 200, buyers=45, size=0.3, recent=2)
    c = feed.coins[m]
    assert feed.check(c, RunnerConfig(max_wallet_sol=5))[0]
    whale = pk()
    for _ in range(3):
        feed.handle_event(trade(Pubkey_from(m), whale, 2.0), time.time())
    ok, why = feed.check(c, RunnerConfig(max_wallet_sol=5))
    assert not ok and why == "one wallet bought 6.0 SOL (whale)"
    assert feed.check(c, RunnerConfig())[0]              # off by default


def Pubkey_from(m):
    from solders.pubkey import Pubkey
    return Pubkey.from_string(m)


def test_dip_filter():
    feed = ChainLaunches("https://api.mainnet-beta.solana.com")
    m = make_coin(feed, time.time() - 200, buyers=45, size=0.3, recent=2)
    c = feed.coins[m]
    assert c.dip_pct < 1 and feed.check(c, RunnerConfig())[0]
    feed.handle_event(trade(Pubkey_from(m), pk(), 5.0, buy=False), time.time())
    assert c.dip_pct > 20                                  # big sell: price well below its high
    ok, why = feed.check(c, RunnerConfig())               # on by default (20%)
    assert not ok and "below its high" in why
    assert feed.check(c, RunnerConfig(max_dip_pct=100))[0]


def test_unstable_feed_pauses_runner_buys():
    import time
    from memebot.chainfeed import ChainLaunches, CoinStats, UNSTABLE_DROPS
    from memebot.config import RunnerConfig
    ch = ChainLaunches("https://example.invalid")
    c = CoinStats(mint="M", curve="C", dev="D", name="n", symbol="s", created=time.time() - 240)
    ok, why = ch.check(c, RunnerConfig())
    assert "unstable" not in why
    now = time.time()
    for k in range(UNSTABLE_DROPS):
        ch.drops.append(now - k)
    ok, why = ch.check(c, RunnerConfig())
    assert not ok and "unstable" in why
    assert "paused" in ch.stats()
    for k in range(UNSTABLE_DROPS):          # drops older than the window no longer count
        ch.drops[k] = now - 10_000
    ok, why = ch.check(c, RunnerConfig())
    assert "unstable" not in why


def test_broken_config_is_repaired(tmp_path):
    import shutil
    from pathlib import Path
    from memebot.__main__ import repair_config
    from memebot.config import ConfigTypo, load_config
    shutil.copyfile(Path(__file__).parent.parent / "config.example.toml", tmp_path / "config.example.toml")
    bad = tmp_path / "config.toml"
    bad.write_text('[execution]\nmode = "live"\n[risk]\nposition_size_sol = 0,05\n')
    try:
        load_config(bad)
        assert False, "typo not caught"
    except ConfigTypo as e:
        assert "line 4" in str(e)
        cfg = repair_config(str(bad), e)
    assert cfg.execution.mode == "paper"
    assert "0,05" in (tmp_path / "config.broken.toml").read_text()


def test_fast_stop_loss_from_live_trades(tmp_path, monkeypatch):
    """A held coin's on-chain trades feed its price straight into the exit check."""
    import struct
    from memebot import bot as botmod
    from memebot.chainfeed import TRADE_EVENT
    from memebot.pumpfun import Curve
    from memebot.solkeys import b58decode
    from tests.test_telegram import make_bot
    bot, fake = make_bot(tmp_path)
    monkeypatch.setattr(bot.safety, "is_safe", lambda t: (True, "ok"))
    mint = "8dthqT5Sxgg6SVam69LsAecVf4JCTcnPtX9K6HcZpump"
    assert bot._buy(mint, "FAST", 3e-8, "test", feats=[0] * 3)
    assert mint in bot.chain.held
    woke = []
    bot.chain.on_held = lambda: woke.append(1)

    def trade(vsol, vtok):
        b = TRADE_EVENT + b58decode(mint) + struct.pack("<QQB", 10**9, 10**6, 0) \
            + b"\1" * 32 + struct.pack("<qQQQQ", 0, int(vsol), int(vtok), 5 * 10**9, 10**14)
        bot.chain.handle_event(b)

    trade(30e9, 1000e12)                          # 3e-8: no change
    assert woke and abs(bot.chain.fresh_curves()[mint].price_sol - 3e-8) < 1e-12
    bot.manage_positions({}, curves=bot.chain.fresh_curves(), only=mint)
    assert mint in bot.pf.positions
    trade(19e9, 1000e12)                          # 1.9e-8 = -37%: below the stop loss
    bot.manage_positions({}, curves=bot.chain.fresh_curves(), only=mint)
    assert mint not in bot.pf.positions
    assert "stop loss" in bot.pf.trades[-1].reason
    monkeypatch.setattr(botmod.time, "time", lambda: 1e12)   # old prices are not used
    assert bot.chain.fresh_curves() == {}
