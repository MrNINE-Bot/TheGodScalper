"""Entry filters and exit rules. Pure functions -> easy to test/tune."""
from __future__ import annotations

import time
from dataclasses import dataclass

from .config import RiskConfig, ScanConfig
from .dexscreener import PairSnapshot


def entry_signal(p: PairSnapshot, c: ScanConfig) -> tuple[bool, str]:
    checks = [
        (p.quote_symbol in c.quote_tokens, f"quote {p.quote_symbol} not allowed"),
        (not c.allowed_dexes or p.dex in c.allowed_dexes, f"dex {p.dex} not allowed"),
        (p.price_native > 0, "no price"),
        (p.liquidity_usd >= c.min_liquidity_usd, f"liq ${p.liquidity_usd:,.0f} too low"),
        (p.liquidity_usd <= c.max_liquidity_usd, "liq too high"),
        (p.volume_h1 >= c.min_volume_h1_usd, f"vol1h ${p.volume_h1:,.0f} too low"),
        (p.volume_m5 >= c.min_volume_m5_usd, f"vol5m ${p.volume_m5:,.0f} too low"),
        (p.age_min >= c.min_age_min, f"too new ({p.age_min:.0f}m)"),
        (p.age_min <= c.max_age_hours * 60, "too old"),
        (p.buys_m5 >= c.min_buys_m5, f"buys5m {p.buys_m5} too few"),
        (p.buy_sell_ratio_m5 >= c.min_buy_sell_ratio_m5,
         f"b/s {p.buy_sell_ratio_m5:.2f} too low"),
        (p.change_m5 >= c.min_price_change_m5, f"5m {p.change_m5:+.1f}% no momentum"),
        (p.change_h1 <= c.max_price_change_h1, f"1h {p.change_h1:+.0f}% overextended"),
        (0 < p.fdv and c.min_fdv_usd <= p.fdv <= c.max_fdv_usd,
         f"mcap ${p.fdv:,.0f} out of range"),
    ]
    for ok, why in checks:
        if not ok:
            return False, why
    return True, (f"liq ${p.liquidity_usd:,.0f} vol1h ${p.volume_h1:,.0f} "
                  f"5m {p.change_m5:+.1f}% b/s {p.buy_sell_ratio_m5:.2f}")


@dataclass
class ExitDecision:
    sell: bool
    reason: str = ""


def exit_signal(entry_price: float, peak_price: float, price: float,
                opened_at: float, r: RiskConfig, now: float | None = None) -> ExitDecision:
    now = now or time.time()
    pnl = (price / entry_price - 1) * 100
    peak_gain = (peak_price / entry_price - 1) * 100
    drawdown = (1 - price / peak_price) * 100 if peak_price else 0

    if pnl <= -r.stop_loss_pct:
        return ExitDecision(True, f"stop loss {pnl:+.1f}%")
    if pnl >= r.take_profit_pct:
        return ExitDecision(True, f"take profit {pnl:+.1f}%")
    if peak_gain >= r.trailing_activate_pct and drawdown >= r.trailing_stop_pct:
        return ExitDecision(True, f"trailing stop (peak {peak_gain:+.1f}%, now {pnl:+.1f}%)")
    if (now - opened_at) / 60 >= r.max_hold_min:
        return ExitDecision(True, f"max hold time ({pnl:+.1f}%)")
    return ExitDecision(False)
