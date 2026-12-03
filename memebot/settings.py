"""Settings that can be changed live from Telegram (/settings, /set).

Changes are applied to the running config immediately and saved to
settings_override.json (next to the state file) so they survive restarts.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from .config import Config

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Setting:
    section: str      # "risk" | "scan" | "execution"
    field: str
    label: str
    unit: str
    lo: float
    hi: float
    is_int: bool = False


# short name -> setting. Ranges are sanity limits to catch typos.
SETTINGS: dict[str, Setting] = {
    # exits
    "tp":         Setting("risk", "take_profit_pct", "Take profit", "%", 1, 10_000),
    "sl":         Setting("risk", "stop_loss_pct", "Stop loss", "%", 1, 95),
    "trail":      Setting("risk", "trailing_stop_pct", "Trailing stop (drop from peak)", "%", 1, 95),
    "trailstart": Setting("risk", "trailing_activate_pct", "Trailing starts after gain", "%", 0, 10_000),
    "maxhold":    Setting("risk", "max_hold_min", "Max hold time", "min", 1, 10_080),
    # sizing / risk
    "size":       Setting("risk", "position_size_sol", "Buy size", "SOL", 0.001, 5),
    "maxopen":    Setting("risk", "max_open_positions", "Max open positions", "", 1, 20, True),
    "dailyloss":  Setting("risk", "daily_loss_limit_sol", "Daily loss limit", "SOL", 0.001, 100),
    "cooldown":   Setting("risk", "cooldown_min", "Re-buy cooldown", "min", 0, 10_080),
    # entry filters
    "minliq":     Setting("scan", "min_liquidity_usd", "Min liquidity", "$", 0, 1e9),
    "minvol":     Setting("scan", "min_volume_h1_usd", "Min 1h volume", "$", 0, 1e9),
    "minbuys":    Setting("scan", "min_buys_m5", "Min buys (5m)", "", 0, 10_000, True),
    "minratio":   Setting("scan", "min_buy_sell_ratio_m5", "Min buy/sell ratio (5m)", "x", 0, 100),
    "min5m":      Setting("scan", "min_price_change_m5", "Min 5m pump", "%", -100, 10_000),
    "max1h":      Setting("scan", "max_price_change_h1", "Max 1h pump", "%", 0, 100_000),
    "maxfdv":     Setting("scan", "max_fdv_usd", "Max market cap (FDV)", "$", 1, 1e12),
    "minage":     Setting("scan", "min_age_min", "Min coin age", "min", 0, 100_000),
    "maxage":     Setting("scan", "max_age_hours", "Max coin age", "h", 0.1, 100_000),
    # execution
    "slippage":   Setting("execution", "slippage_bps", "Slippage", "%", 0.1, 50),
}
# slippage is stored in basis points but shown/entered in %
_BPS = {"slippage"}

GROUPS = [
    ("🎯 Exits", ["tp", "sl", "trail", "trailstart", "maxhold"]),
    ("💰 Size & risk", ["size", "maxopen", "dailyloss", "cooldown"]),
    ("🔎 Entry filters", ["minliq", "minvol", "minbuys", "minratio", "min5m", "max1h",
                         "maxfdv", "minage", "maxage"]),
    ("⚙️ Execution", ["slippage"]),
]


def _get(cfg: Config, key: str) -> float:
    s = SETTINGS[key]
    v = getattr(getattr(cfg, s.section), s.field)
    return v / 100 if key in _BPS else v


def _fmt(key: str, v: float) -> str:
    s = SETTINGS[key]
    if s.unit == "$":
        return f"${v:,.0f}"
    num = f"{v:g}" if not s.is_int else str(int(v))
    return f"{num}{'' if not s.unit else (s.unit if s.unit in '%x' else ' ' + s.unit)}"


class SettingsStore:
    def __init__(self, cfg: Config, path: str | Path):
        self.cfg = cfg
        self.path = Path(path)
        self.overrides: dict[str, float] = {}
        self.base = {k: _get(cfg, k) for k in SETTINGS}   # values from config.toml
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
        except Exception as e:
            log.error("ignoring broken %s: %s", self.path, e)
            return
        for k, v in data.items():
            if k in SETTINGS:
                try:
                    self._apply(k, float(v))
                except ValueError as e:
                    log.error("ignoring saved setting %s: %s", k, e)
        if self.overrides:
            log.info("telegram setting overrides: %s", self.overrides)

    def _apply(self, key: str, value: float):
        s = SETTINGS[key]
        if not (s.lo <= value <= s.hi):
            raise ValueError(f"{s.label} must be between {_fmt(key, s.lo)} and {_fmt(key, s.hi)}")
        stored = int(round(value)) if s.is_int else value
        if key in _BPS:
            stored = int(round(value * 100))
        setattr(getattr(self.cfg, s.section), s.field, stored)
        self.overrides[key] = value

    def set(self, key: str, value: float) -> str:
        key = key.lower()
        if key not in SETTINGS:
            raise KeyError(key)
        old = _get(self.cfg, key)
        self._apply(key, value)
        self.path.write_text(json.dumps(self.overrides, indent=2))
        return f"{SETTINGS[key].label}: {_fmt(key, old)} → <b>{_fmt(key, _get(self.cfg, key))}</b>"

    def reset(self) -> int:
        n = len(self.overrides)
        for k, v in self.base.items():   # restore without range checks
            st = SETTINGS[k]
            raw = int(round(v * 100)) if k in _BPS else v
            setattr(getattr(self.cfg, st.section), st.field, raw)
        self.overrides.clear()
        if self.path.exists():
            self.path.unlink()
        return n

    def show(self) -> str:
        lines = ["<b>⚙️ Settings</b>  (change: <code>/set tp 80</code>)"]
        for title, keys in GROUPS:
            lines.append(f"\n<b>{title}</b>")
            for k in keys:
                mark = " ✏️" if k in self.overrides else ""
                lines.append(f"<code>{k:<10}</code> {SETTINGS[k].label}: "
                             f"<b>{_fmt(k, _get(self.cfg, k))}</b>{mark}")
        lines.append("\n✏️ = changed from Telegram. /resetsettings goes back to config.toml.")
        return "\n".join(lines)
