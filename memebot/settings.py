"""Settings that can be changed live from Telegram (/settings, /set, /focus).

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
    "exitprogress": Setting("risk", "exit_bonding_progress_pct", "Sell at bonding curve", "%", 1, 100),
    # sizing / risk
    "size":       Setting("risk", "position_size_sol", "Buy size", "SOL", 0.001, 5),
    "maxopen":    Setting("risk", "max_open_positions", "Max open positions", "", 1, 20, True),
    "dailyloss":  Setting("risk", "daily_loss_limit_sol", "Daily loss limit", "SOL", 0.001, 100),
    "cooldown":   Setting("risk", "cooldown_min", "Re-buy cooldown", "min", 0, 10_080),
    # entry filters
    "minfdv":     Setting("scan", "min_fdv_usd", "Min market cap", "$", 0, 1e12),
    "maxfdv":     Setting("scan", "max_fdv_usd", "Max market cap", "$", 1, 1e12),
    "minliq":     Setting("scan", "min_liquidity_usd", "Min liquidity", "$", 0, 1e9),
    "maxliq":     Setting("scan", "max_liquidity_usd", "Max liquidity", "$", 1, 1e10),
    "minvol":     Setting("scan", "min_volume_h1_usd", "Min 1h volume", "$", 0, 1e9),
    "minvol5m":   Setting("scan", "min_volume_m5_usd", "Min 5m volume", "$", 0, 1e9),
    "minprogress": Setting("scan", "min_bonding_progress_pct", "Min bonding curve to buy", "%", 0, 100),
    "maxprogress": Setting("scan", "max_bonding_progress_pct", "Max bonding curve to buy", "%", 0, 100),
    "minbuys":    Setting("scan", "min_buys_m5", "Min buys (5m)", "", 0, 10_000, True),
    "minratio":   Setting("scan", "min_buy_sell_ratio_m5", "Min buy/sell ratio (5m)", "x", 0, 100),
    "min5m":      Setting("scan", "min_price_change_m5", "Min 5m pump", "%", -100, 10_000),
    "max1h":      Setting("scan", "max_price_change_h1", "Max 1h pump", "%", 0, 100_000),
    "minage":     Setting("scan", "min_age_min", "Min coin age", "min", 0, 100_000),
    "maxage":     Setting("scan", "max_age_hours", "Max coin age", "h", 0.1, 100_000),
    # execution
    "slippage":   Setting("execution", "slippage_bps", "Slippage", "%", 0.1, 50),
    "interval":   Setting("scan", "interval_sec", "Scan every", "s", 3, 600, True),
    # X / Twitter buzz (J7Tracker)
    "xminbuzz":   Setting("scan", "x_min_buzz", "Min buzz score", "", 0.1, 1000),
    "xfollowers": Setting("scan", "x_min_followers", "Count accounts with followers ≥", "", 0, 1e9, True),
    "xwindow":    Setting("scan", "x_window_min", "Buzz window", "min", 1, 1440),
}
# slippage is stored in basis points but shown/entered in %
_BPS = {"slippage"}

# /set dex VALUE
DEX_CHOICES: dict[str, list[str]] = {
    "pumpfun": ["pumpfun"],              # still on the pump.fun bonding curve
    "pumpswap": ["pumpswap"],            # graduated to PumpSwap
    "pump": ["pumpfun", "pumpswap"],     # any pump.fun coin
    "all": [],                           # any DEX
}
X_MODES = {
    "off": "off",
    "boost": "boost: coins buzzing on X/pump.fun get easier filters",
    "only": "only: buy ONLY coins buzzing on X/pump.fun",
}
DEX_LABEL = {
    "pumpfun": "pump.fun bonding curve (new)",
    "pumpswap": "PumpSwap (graduated)",
    "pump": "all pump.fun coins",
    "all": "any DEX",
}

# One-tap filter presets for /focus. Only entry filters (+ dex) change;
# TP/SL/size stay as you set them.
PRESETS: dict[str, dict] = {
    "launch": {
        "title": "🚀 New launches",
        "desc": "Fresh pump.fun coins still on the bonding curve, with heavy buying. "
                "Highest risk, biggest moves.",
        "values": {"dex": "pumpfun", "minliq": 0, "maxliq": 1e9, "minfdv": 8_000,
                   "maxfdv": 70_000, "minvol": 10_000, "minbuys": 40, "minratio": 1.5,
                   "min5m": 5, "max1h": 500, "minage": 3, "maxage": 3},
    },
    "graduated": {
        "title": "🎓 Just graduated",
        "desc": "Coins that recently moved from pump.fun to PumpSwap, with real liquidity.",
        "values": {"dex": "pumpswap", "minliq": 10_000, "maxliq": 500_000, "minfdv": 30_000,
                   "maxfdv": 2_000_000, "minvol": 30_000, "minbuys": 20, "minratio": 1.3,
                   "min5m": 3, "max1h": 400, "minage": 5, "maxage": 24},
    },
    "momentum": {
        "title": "📈 Momentum",
        "desc": "Any pump.fun coin that is pumping hard right now with lots of volume.",
        "values": {"dex": "pump", "minliq": 0, "maxliq": 1e9, "minfdv": 20_000,
                   "maxfdv": 20_000_000, "minvol": 50_000, "minbuys": 50, "minratio": 1.5,
                   "min5m": 8, "max1h": 600, "minage": 10, "maxage": 72},
    },
    "safer": {
        "title": "🛡 Safer",
        "desc": "Bigger, older coins on any DEX. Fewer trades, smaller swings.",
        "values": {"dex": "all", "minliq": 50_000, "maxliq": 50_000_000, "minfdv": 500_000,
                   "maxfdv": 100_000_000, "minvol": 50_000, "minbuys": 10, "minratio": 1.2,
                   "min5m": 1, "max1h": 150, "minage": 360, "maxage": 720},
    },
}

# 🔥 Degen mode: snipe fresh pump.fun launches with volume at tiny market caps,
# flip fast, and always get out before the coin graduates from the curve.
DEGEN: dict = {
    # what to buy
    "dex": "pumpfun", "minliq": 0, "maxliq": 1e9, "minfdv": 4_000, "maxfdv": 30_000,
    "minvol": 0, "minvol5m": 2_000, "minbuys": 20, "minratio": 1.3, "min5m": 3,
    "max1h": 5_000, "minage": 1, "maxage": 0.5, "minprogress": 5, "maxprogress": 60,
    # how to get out
    "tp": 35, "sl": 15, "trail": 10, "trailstart": 15, "maxhold": 8, "exitprogress": 80,
    "cooldown": 60,
    # speed
    "slippage": 20, "interval": 5,
}

GROUPS = [
    ("🎯 Exits", ["tp", "sl", "trail", "trailstart", "maxhold", "exitprogress"]),
    ("💰 Size & risk", ["size", "maxopen", "dailyloss", "cooldown"]),
    ("🔎 Filters", ["dex", "minfdv", "maxfdv", "minliq", "maxliq", "minvol", "minvol5m",
                   "minbuys", "minratio", "min5m", "max1h", "minage", "maxage", "minprogress", "maxprogress"]),
    ("🐦 Social buzz (X + pump.fun calls)", ["xmode", "xminbuzz", "xfollowers", "xwindow"]),
    ("⚙️ Execution", ["slippage", "interval"]),
]
FILTER_KEYS = GROUPS[2][1]


def _dex_name(dexes: list[str]) -> str:
    for name, lst in DEX_CHOICES.items():
        if sorted(lst) == sorted(dexes):
            return name
    return ",".join(dexes)


def _get(cfg: Config, key: str):
    if key == "dex":
        return _dex_name(cfg.scan.allowed_dexes)
    if key == "xmode":
        return cfg.scan.x_mode
    s = SETTINGS[key]
    v = getattr(getattr(cfg, s.section), s.field)
    return v / 100 if key in _BPS else v


def _fmt(key: str, v) -> str:
    if key == "dex":
        return DEX_LABEL.get(v, v)
    if key == "xmode":
        return X_MODES.get(v, v)
    s = SETTINGS[key]
    if s.unit == "$":
        return f"${v:,.0f}"
    num = f"{v:g}" if not s.is_int else str(int(v))
    return f"{num}{'' if not s.unit else (s.unit if s.unit in '%x' else ' ' + s.unit)}"


def _parse_dex(value: str) -> list[str]:
    v = value.strip().lower()
    if v in DEX_CHOICES:
        return list(DEX_CHOICES[v])
    parts = [p.strip() for p in v.split(",") if p.strip()]
    if not parts or not all(p.replace("-", "").replace("_", "").isalnum() for p in parts):
        raise ValueError("dex must be one of: " + ", ".join(DEX_CHOICES)
                         + " (or DEX ids like raydium,meteora)")
    return parts


class SettingsStore:
    def __init__(self, cfg: Config, path: str | Path):
        self.cfg = cfg
        self.path = Path(path)
        self.overrides: dict = {}
        self.focus: str | None = None
        self.degen = False
        self.pre_degen: dict = {}
        self.base_pumpportal = cfg.scan.use_pumpportal
        self.base = {k: _get(cfg, k) for k in [*SETTINGS, "dex", "xmode"]}   # from config.toml
        self._load()

    # ---- persistence ----
    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
        except Exception as e:
            log.error("ignoring broken %s: %s", self.path, e)
            return
        self.focus = data.pop("_focus", None)
        self.degen = bool(data.pop("_degen", False))
        self.pre_degen = data.pop("_pre_degen", {}) or {}
        if self.degen:
            self.cfg.scan.use_pumpportal = True
        for k, v in data.items():
            try:
                self._apply(k, v)
            except (ValueError, KeyError, TypeError) as e:
                log.error("ignoring saved setting %s: %s", k, e)
        if self.overrides:
            log.info("telegram setting overrides: %s (focus: %s)", self.overrides, self.focus)

    def _save(self):
        data = dict(self.overrides)
        if self.focus:
            data["_focus"] = self.focus
        if self.degen:
            data["_degen"] = True
            data["_pre_degen"] = self.pre_degen
        self.path.write_text(json.dumps(data, indent=2))

    # ---- changing values ----
    def _apply(self, key: str, value):
        if key == "dex":
            dexes = _parse_dex(str(value))
            self.cfg.scan.allowed_dexes = dexes
            self.overrides["dex"] = _dex_name(dexes)
            return
        if key == "xmode":
            v = str(value).strip().lower()
            if v not in X_MODES:
                raise ValueError("xmode must be: off, boost or only")
            self.cfg.scan.x_mode = v
            self.overrides["xmode"] = v
            return
        s = SETTINGS[key]
        value = float(value)
        if not (s.lo <= value <= s.hi):
            raise ValueError(f"{s.label} must be between {_fmt(key, s.lo)} and {_fmt(key, s.hi)}")
        stored = int(round(value)) if s.is_int else value
        if key in _BPS:
            stored = int(round(value * 100))
        setattr(getattr(self.cfg, s.section), s.field, stored)
        self.overrides[key] = value

    def set(self, key: str, value) -> str:
        key = key.lower()
        if key not in ("dex", "xmode") and key not in SETTINGS:
            raise KeyError(key)
        old = _get(self.cfg, key)
        self._apply(key, value)
        if key in FILTER_KEYS:
            self.focus = None          # hand-tuned filters = custom focus
        self._save()
        label = {"dex": "Coins from", "xmode": "X buzz"}.get(key) or SETTINGS[key].label
        return f"{label}: {_fmt(key, old)} → <b>{_fmt(key, _get(self.cfg, key))}</b>"

    def degen_on(self) -> str:
        if not self.degen:
            self.pre_degen = {k: _get(self.cfg, k) for k in DEGEN}
        for k, v in DEGEN.items():
            self._apply(k, v)
        self.degen, self.focus = True, None
        self.cfg.scan.use_pumpportal = True
        self._save()
        return self.show_degen()

    def degen_off(self) -> str:
        if not self.degen:
            return "Degen mode is already off."
        for k, v in self.pre_degen.items():
            try:
                self._apply(k, v)
            except (ValueError, KeyError):
                pass
        self.degen, self.pre_degen = False, {}
        self.cfg.scan.use_pumpportal = self.base_pumpportal
        self._save()
        return "🧊 <b>Degen mode OFF</b>. Your previous settings are back.\n\n" + self.show()

    def show_degen(self) -> str:
        r, sc = self.cfg.risk, self.cfg.scan
        return (
            "🔥 <b>DEGEN MODE ON</b>: maximum risk\n\n"
            "<b>Buys:</b> fresh pump.fun launches (live feed), "
            f"{sc.min_age_min:g}-{sc.max_age_hours * 60:g} min old, "
            f"mcap ${sc.min_fdv_usd:,.0f}-${sc.max_fdv_usd:,.0f}, "
            f"≥ ${sc.min_volume_m5_usd:,.0f} volume and ≥ {sc.min_buys_m5} buys in 5 min, "
            f"bonding curve {sc.min_bonding_progress_pct:g}-{sc.max_bonding_progress_pct:g}%, "
            "skips coins that already dumped\n"
            f"<b>Sells:</b> +{r.take_profit_pct:g}% TP | -{r.stop_loss_pct:g}% SL | "
            f"trail {r.trailing_stop_pct:g}% after +{r.trailing_activate_pct:g}% | "
            f"max {r.max_hold_min:g} min | <b>before graduation at "
            f"{r.exit_bonding_progress_pct:g}% of the curve</b>\n"
            f"<b>Speed:</b> scan every {sc.interval_sec}s, slippage "
            f"{self.cfg.execution.slippage_bps / 100:g}%\n"
            f"<b>Buy size:</b> {r.position_size_sol:g} SOL (change: <code>/set size 0.02</code>)\n\n"
            "Tweak anything with /set. Turn off with <code>/degen off</code>.\n"
            "⚠️ Most new launches go to zero within minutes. Use money you can lose.")

    def apply_preset(self, name: str) -> str:
        if self.degen:
            self.degen_off()
        p = PRESETS[name]
        for k, v in p["values"].items():
            self._apply(k, v)
        self.focus = name
        self._save()
        return f"✅ Focus: <b>{p['title']}</b>\n{p['desc']}\n\n" + self.show_filters(header=False)

    def reset(self) -> int:
        n = len(self.overrides)
        for k, v in self.base.items():   # restore without range checks
            if k == "dex":
                self.cfg.scan.allowed_dexes = _parse_dex(v) if v else []
                continue
            if k == "xmode":
                self.cfg.scan.x_mode = v
                continue
            st = SETTINGS[k]
            raw = int(round(v * 100)) if k in _BPS else v
            setattr(getattr(self.cfg, st.section), st.field, raw)
        self.overrides.clear()
        self.focus = None
        self.degen, self.pre_degen = False, {}
        self.cfg.scan.use_pumpportal = self.base_pumpportal
        if self.path.exists():
            self.path.unlink()
        return n

    # ---- display ----
    def _line(self, k: str) -> str:
        mark = " ✏️" if k in self.overrides else ""
        label = {"dex": "Coins from", "xmode": "X buzz"}.get(k) or SETTINGS[k].label
        return f"<code>{k:<10}</code> {label}: <b>{_fmt(k, _get(self.cfg, k))}</b>{mark}"

    def focus_title(self) -> str:
        if self.degen:
            return "🔥 DEGEN"
        if self.focus in PRESETS:
            return PRESETS[self.focus]["title"]
        return "✏️ Custom" if any(k in self.overrides for k in FILTER_KEYS) else "config.toml"

    def show_filters(self, header: bool = True) -> str:
        lines = []
        if header:
            lines.append(f"<b>🔎 Filters</b>  focus: <b>{self.focus_title()}</b>")
        lines += [self._line(k) for k in FILTER_KEYS]
        if header:
            lines.append("\nTap a focus below, or set one filter: "
                         "<code>/set minfdv 10000</code>, <code>/set dex pumpswap</code>")
        return "\n".join(lines)

    def show(self) -> str:
        lines = [f"<b>⚙️ Settings</b>  focus: <b>{self.focus_title()}</b>\n"
                 "(change: <code>/set tp 80</code>, pick coins: /focus)"]
        for title, keys in GROUPS:
            lines.append(f"\n<b>{title}</b>")
            lines += [self._line(k) for k in keys]
        lines.append("\n✏️ = changed from Telegram. /resetsettings goes back to config.toml.")
        return "\n".join(lines)


def focus_buttons() -> list[list[tuple[str, str]]]:
    names = list(PRESETS)
    rows = [[(PRESETS[n]["title"], f"/focus {n}") for n in names[i:i + 2]]
            for i in range(0, len(names), 2)]
    rows.append([("🔥 Degen mode", "/degen on"), ("⚙️ All settings", "/settings")])
    return rows
