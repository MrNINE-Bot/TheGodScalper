import time

from memebot.config import RiskConfig, ScanConfig, ExecConfig
from memebot.dexscreener import PairSnapshot
from memebot.executor import PaperExecutor
from memebot.portfolio import Portfolio, Position
from memebot.strategy import entry_signal, exit_signal


def snap(**kw):
    base = dict(token="M", symbol="DOGE2", pair_address="P", dex="raydium",
                quote_symbol="SOL", price_native=1e-6, price_usd=2e-4,
                liquidity_usd=50_000, fdv=1_000_000, volume_m5=10_000, volume_h1=80_000,
                buys_m5=40, sells_m5=20, change_m5=5, change_h1=40,
                created_at_ms=int((time.time() - 3600) * 1000))
    base.update(kw)
    return PairSnapshot(**base)


def test_entry_pass():
    ok, _ = entry_signal(snap(), ScanConfig())
    assert ok


def test_entry_rejects():
    c = ScanConfig()
    assert not entry_signal(snap(liquidity_usd=1000), c)[0]
    assert not entry_signal(snap(sells_m5=60), c)[0]
    assert not entry_signal(snap(change_m5=-3), c)[0]
    assert not entry_signal(snap(change_h1=900), c)[0]
    assert not entry_signal(snap(quote_symbol="USDC"), c)[0]
    assert not entry_signal(snap(created_at_ms=int(time.time() * 1000)), c)[0]


def test_exits():
    r = RiskConfig()
    now = time.time()
    assert exit_signal(1, 1, 0.79, now, r, now).sell                  # stop loss
    assert exit_signal(1, 1.7, 1.61, now, r, now).sell                # take profit
    assert exit_signal(1, 1.4, 1.18, now, r, now).sell                # trailing
    assert not exit_signal(1, 1.2, 1.05, now, r, now).sell            # trailing not active
    assert exit_signal(1, 1, 1.0, now - 3 * 3600, r, now).sell        # time stop
    assert not exit_signal(1, 1.1, 1.05, now, r, now).sell


def test_paper_roundtrip(tmp_path):
    ex = PaperExecutor(ExecConfig(paper_fee_pct=1))
    pf = Portfolio(cash_sol=1.0)
    f = ex.buy("M", 0.1, 1e-6)
    pf.open(Position("M", "X", f.price, f.tokens, f.sol, time.time(), f.price))
    s = ex.sell("M", f.tokens, 0, 2e-6)
    pnl = pf.close("M", s.sol, 2e-6, "tp")
    assert 0.09 < pnl < 0.1   # ~2x minus 2 * 1% fees
    pf.save(tmp_path / "s.json")
    pf2 = Portfolio.load(tmp_path / "s.json", 0)
    assert pf2.cash_sol == pf.cash_sol and pf2.stats()["closed"] == 1


def test_allowed_dexes():
    c = ScanConfig(allowed_dexes=["pumpfun", "pumpswap"])
    assert entry_signal(snap(dex="pumpswap"), c)[0]
    assert not entry_signal(snap(dex="raydium"), c)[0]
