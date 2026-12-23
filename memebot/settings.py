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
from .gradcalls import NEW_COINS, pct
from .gradmode import PLAN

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
    # 🏃 runner mode (on-chain launch stats)
    "rminage":    Setting("runner", "min_age_min", "Runner: min coin age", "min", 0, 60),
    "rmaxage":    Setting("runner", "max_age_min", "Runner: max coin age", "min", 0.5, 60),
    "rbuyers":    Setting("runner", "min_buyers", "Runner: min unique buyers", "", 0, 10_000, True),
    "rreal":      Setting("runner", "min_real_buyers", "Runner: min real buyers (no bots/dev)", "", 0, 10_000, True),
    "rdevbuy":    Setting("runner", "max_dev_buy_sol", "Runner: max dev buy", "SOL", 0, 100),
    "rsnipe":     Setting("runner", "max_snipe_sol", "Runner: max sniper SOL (first 3s)", "SOL", 0, 1000),
    "rdevlaunch": Setting("runner", "max_dev_launches", "Runner: max launches by dev (1h)", "", 1, 1000, True),
    "ravgbuy":    Setting("runner", "max_avg_buy_sol", "Runner: max average buy", "SOL", 0.001, 100),
    "rnet":       Setting("runner", "min_net_sol", "Runner: min net SOL in", "SOL", -100, 1000),
    "rnetshare":  Setting("runner", "min_net_share", "Runner: min net/buy volume", "x", -1, 1),
    "rspeed":     Setting("runner", "max_speed10_sec", "Runner: 10 buyers within", "s", 1, 999),
    "rtop3":      Setting("runner", "max_top3_share", "Runner: max top-3 wallets' share", "x", 0.01, 1),
    "rlive":      Setting("runner", "min_recent_buyers", "Runner: buyers in the last minute", "", 0, 1000),
    "rwhale":     Setting("runner", "max_wallet_sol", "Runner: max SOL bought by one wallet", "SOL", 0.1, 99),
    "rdip":       Setting("runner", "max_dip_pct", "Runner: max % below its price high", "%", 1, 100),
    "rsmart":     Setting("runner", "min_smart_wallets", "Runner: min smart wallets early", "", 0, 100, True),
    "rdevsold":   Setting("runner", "allow_dev_sold", "Runner: allow dev sold (1=yes 0=no)", "", 0, 1, True),
    "learnauto":  Setting("runner", "learn_auto", "Learning: auto-apply (1=yes 0=ask)", "", 0, 1, True),
    "kol":        Setting("kol", "enabled", "KOL copy mode (1/0)", "", 0, 1, True),
    "kolmin":     Setting("kol", "min_kols", "KOL: different KOLs that bought", "", 1, 20, True),
    "kolsol":     Setting("kol", "min_buy_sol", "KOL: min buy to copy", "SOL", 0, 100),
    "kolfresh":   Setting("kol", "fresh_sec", "KOL: copy buys up to", "s", 1, 600),
    "kolchase":   Setting("kol", "max_chase_pct", "KOL: max price rise since their buy", "%", 0, 1000),
    "kolprogress": Setting("kol", "max_progress_pct", "KOL: max bonding curve", "%", 1, 100),
    "kolsell":    Setting("kol", "sell_with_kol", "KOL: sell when they sell (1/0)", "", 0, 1, True),
    "rmomentum":  Setting("runner", "momentum", "Runner: also buy momentum coins (1/0)", "", 0, 1, True),
    "mtp":        Setting("runner", "momentum_tp", "Momentum trades: take profit", "%", 1, 1000),
    "msl":        Setting("runner", "momentum_sl", "Momentum trades: stop loss", "%", 1, 95),
    "mtrail":     Setting("runner", "momentum_trail", "Momentum trades: trailing stop", "%", 1, 95),
    "mtrailstart": Setting("runner", "momentum_trailstart", "Momentum trades: trail once up", "%", 0, 1000),
    "mmaxhold":   Setting("runner", "momentum_maxhold", "Momentum trades: max hold", "min", 1, 10_000),
    "gradlive":   Setting("grad", "live_now", "Graduation mode: real SOL before it's proven (1/0)", "", 0, 1, True),
    "learnalways": Setting("runner", "learn_always", "Learning: also outside runner mode (1/0)", "", 0, 1, True),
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

# 🏃 Runner mode: buy launches that look like past runners in their first
# minutes (on-chain stats, see RunnerConfig), ride them longer than degen mode.
# Exits: runners pay off through a few big winners, so let them run.
RUNNER: dict = {
    "tp": 300, "sl": 30, "trail": 20, "trailstart": 60, "maxhold": 30, "exitprogress": 100,
    "cooldown": 240, "slippage": 15, "interval": 5, "maxprogress": 70,
}
# 🎓 Graduation mode: its entry and exit rules are fixed (gradcalls.py, gradmode.py).
GRAD: dict = {"slippage": 15}
MODES = {"degen": DEGEN, "runner": RUNNER, "grad": GRAD}
MODE_TITLE = {"degen": "🔥 DEGEN", "runner": "🏃 RUNNER", "grad": "🎓 GRADUATION"}
MODE_NAME = {"degen": "Degen", "runner": "Runner", "grad": "Graduation"}

GROUPS = [
    ("🎯 Exits", ["tp", "sl", "trail", "trailstart", "maxhold", "exitprogress"]),
    ("💰 Size & risk", ["size", "maxopen", "dailyloss", "cooldown"]),
    ("🔎 Filters", ["dex", "minfdv", "maxfdv", "minliq", "maxliq", "minvol", "minvol5m",
                   "minbuys", "minratio", "min5m", "max1h", "minage", "maxage", "minprogress", "maxprogress"]),
    ("🐦 Social buzz (X + pump.fun calls)", ["xmode", "xminbuzz", "xfollowers", "xwindow"]),
    ("🏃 Runner mode", ["rminage", "rmaxage", "rbuyers", "rreal", "rdevbuy", "rsnipe",
                        "rdevlaunch", "ravgbuy", "rnet", "rnetshare", "rspeed", "rtop3", "rsmart",
                        "rlive", "rwhale", "rdip", "rdevsold",
                        "rmomentum", "mtp", "msl", "mtrail", "mtrailstart", "mmaxhold",
                        "learnauto", "learnalways"]),
    ("👑 KOL copy", ["kol", "kolmin", "kolsol", "kolfresh", "kolchase", "kolprogress", "kolsell"]),
    ("🎓 Graduation mode", ["gradlive"]),
    ("⚙️ Execution", ["slippage", "interval"]),
]
FILTER_KEYS = GROUPS[2][1]


# Average result per trade after fees when each strategy's own rules were replayed on coins recorded
# in December 2026 (without RugCheck): (number of buys, average %). Graduation mode has its own scorecard.
TESTED = {"degen": (449, -11), "launch": (107, -13), "graduated": (181, -11), "momentum": (110, -6),
          "default": (58, -4), "runner": (185, -1), "kol": (3177, -7)}


def tested(name: str | None) -> str:
    """One honest line about how a strategy did in testing."""
    if name == "grad":
        return (f"🧪 Tested: +11% a trade on the past coins it was built on, but {pct(NEW_COINS['bot'])} on "
                f"the first {NEW_COINS['n']} new ones. Not proven, so keep it on paper.")
    if name not in TESTED:
        return "🧪 Not tested yet, so try it on paper first."
    n, avg = TESTED[name]
    return f"🧪 Tested on {n:,} past buys: <b>{avg:+d}% a trade</b> after fees, so keep it on paper."


def preset_scan(cfg: Config, name: str):
    """The scan filters of a /focus preset, without touching the running config."""
    import dataclasses
    sc = dataclasses.replace(cfg.scan)
    for k, v in PRESETS[name]["values"].items():
        if k == "dex":
            sc.allowed_dexes = list(DEX_CHOICES[v])
        elif k in SETTINGS and SETTINGS[k].section == "scan":
            setattr(sc, SETTINGS[k].field, int(round(v)) if SETTINGS[k].is_int else v)
    return sc


def momentum_exits(cfg: Config) -> dict:
    rn = cfg.runner
    return {"take_profit_pct": rn.momentum_tp, "stop_loss_pct": rn.momentum_sl,
            "trailing_stop_pct": rn.momentum_trail, "trailing_activate_pct": rn.momentum_trailstart,
            "max_hold_min": rn.momentum_maxhold}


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
        self.mode: str | None = None      # "degen" | "runner" | "grad" | None
        self.pre_mode: dict = {}
        self.runner_exits: dict = {}      # learned exits, used whenever runner mode is on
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
        self.mode = data.pop("_mode", None) or ("degen" if data.pop("_degen", False) else None)
        self.pre_mode = data.pop("_pre_mode", None) or data.pop("_pre_degen", {}) or {}
        data.pop("_pre_degen", None)
        self.runner_exits = data.pop("_runner_exits", {}) or {}
        if self.mode not in MODES:
            self.mode = None
        if self.mode == "degen":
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
        if self.mode:
            data["_mode"] = self.mode
            data["_pre_mode"] = self.pre_mode
        if self.runner_exits:
            data["_runner_exits"] = self.runner_exits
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

    @property
    def degen(self) -> bool:
        return self.mode == "degen"

    @property
    def runner(self) -> bool:
        return self.mode == "runner"

    @property
    def grad(self) -> bool:
        return self.mode == "grad"

    def mode_on(self, name: str) -> str:
        if self.mode and self.mode != name:
            self.mode_off()
        bundle = {**MODES[name], **(self.runner_exits if name == "runner" else {})}
        if not self.mode:
            self.pre_mode = {k: _get(self.cfg, k) for k in bundle}
        for k, v in bundle.items():
            self._apply(k, v)
        self.mode, self.focus = name, None
        self.cfg.scan.use_pumpportal = name == "degen" or self.base_pumpportal
        self._save()
        return {"degen": self.show_degen, "runner": self.show_runner, "grad": self.show_grad}[name]()

    def mode_off(self, name: str | None = None) -> str:
        if not self.mode or (name and self.mode != name):
            return f"{MODE_NAME.get(name, 'That')} mode is already off."
        old = self.mode
        for k, v in self.pre_mode.items():
            try:
                self._apply(k, v)
            except (ValueError, KeyError):
                pass
        self.mode, self.pre_mode = None, {}
        self.cfg.scan.use_pumpportal = self.base_pumpportal
        self._save()
        return f"🧊 <b>{MODE_NAME[old]} mode OFF</b>. Your previous settings are back.\n\n" + self.show()

    def apply_learned(self, values: dict) -> list[str]:
        """Apply learner output: runner filters + exits (exits stick to runner mode)."""
        changed = []
        exits = {k: v for k, v in values.items() if k in RUNNER}
        for k, v in values.items():
            if k in exits and not self.runner:
                continue                        # exits only take effect inside runner mode
            old = _get(self.cfg, k)
            self._apply(k, v)
            if old != _get(self.cfg, k):
                changed.append(k)
        self.runner_exits.update(exits)
        if self.mode == "runner":
            self.pre_mode.update({k: self.pre_mode.get(k, _get(self.cfg, k)) for k in exits})
        self._save()
        return changed

    def degen_on(self) -> str:
        return self.mode_on("degen")

    def degen_off(self) -> str:
        return self.mode_off("degen")

    def show_runner(self) -> str:
        r, rn = self.cfg.risk, self.cfg.runner
        return (
            "🏃 <b>RUNNER MODE ON</b>\n\n"
            "Watches every new pump.fun launch live on-chain and buys the ones that look like "
            "past runners in their first minutes:\n"
            f"• {rn.min_age_min:g}-{rn.max_age_min:g} min old\n"
            f"• ≥ {rn.min_buyers} unique buyers"
            f"{f', ≥ {rn.min_real_buyers} of them real (not bots/dev)' if rn.min_real_buyers else ''}\n"
            f"• ≥ {rn.min_net_sol:g} SOL net buying (buys minus sells), ≥ "
            f"{rn.min_net_share:.0%} of volume is real money (skips fake-volume bots)\n"
            + (f"• 10 different buyers within {rn.max_speed10_sec:g} s of launch (hype)\n"
               if rn.max_speed10_sec < 999 else "")
            + (f"• top 3 wallets ≤ {rn.max_top3_share:.0%} of all buying (broad demand)\n"
               if rn.max_top3_share < 1 else "")
            + (f"• ≥ {rn.min_smart_wallets} smart wallet(s) bought early\n"
               if rn.min_smart_wallets else "")
            + (f"• ≥ {rn.min_recent_buyers} different buyers in the last minute (still alive)\n"
               if rn.min_recent_buyers else "")
            + (f"• no wallet bought more than {rn.max_wallet_sol:g} SOL (no whales)\n"
               if rn.max_wallet_sol < 99 else "")
            + (f"• price no more than {rn.max_dip_pct:g}% below its high (not dumping)\n"
               if getattr(rn, "max_dip_pct", 100) < 100 else "")
            + (f"• dev bought ≤ {rn.max_dev_buy_sol:g} SOL\n" if rn.max_dev_buy_sol < 99 else "")
            + ("• dev has not sold\n" if not rn.allow_dev_sold else "")
            + (f"• ≤ {rn.max_dev_launches} launches by this dev in the last hour\n"
               if rn.max_dev_launches < 99 else "")
            + (f"• snipers ≤ {rn.max_snipe_sol:g} SOL in the first 3 s\n" if rn.max_snipe_sol < 99 else "")
            + (f"• average buy ≤ {rn.max_avg_buy_sol:g} SOL\n" if rn.max_avg_buy_sol < 99 else "")
            + f"• bonding curve ≤ {self.cfg.scan.max_bonding_progress_pct:g}%, passes RugCheck\n\n"
            f"<b>Sells:</b> +{r.take_profit_pct:g}% TP | -{r.stop_loss_pct:g}% SL | "
            f"trail {r.trailing_stop_pct:g}% after +{r.trailing_activate_pct:g}% | "
            f"max {r.max_hold_min:g} min\n"
            f"<b>Buy size:</b> {r.position_size_sol:g} SOL\n\n"
            + (f"📈 <b>+ Momentum ON:</b> also buys coins pumping right now (/focus momentum "
               f"filters) with their own exits: +{rn.momentum_tp:g}% TP | -{rn.momentum_sl:g}% SL | "
               f"trail {rn.momentum_trail:g}% after +{rn.momentum_trailstart:g}% | "
               f"max {rn.momentum_maxhold:g} min. Off: <code>/set rmomentum 0</code>\n\n"
               if rn.momentum else
               "📈 Add momentum coins too: <code>/set rmomentum 1</code>\n\n")
            + "Tune with /set (keys starting with r, see /settings). "
            "Off: <code>/runner off</code>.\n"
            + tested("runner") + "\n28% of the buys won: many small losses, a few big winners, "
            "no profit overall.")

    def show_grad(self) -> str:
        return (
            "🎓 <b>GRADUATION MODE ON</b>\n\n"
            "Watches every coin that moves from pump.fun to PumpSwap. After 20 seconds it scores the "
            "demand (many different buyers, few tiny or bot-sized trades, no single big buyer) and buys "
            "about the best fifth: 2-3 coins an hour.\n"
            f"<b>Sells:</b> {PLAN[6:]}, whichever comes first. No stop loss: these crashes take one "
            "second, and every stop I tested made the results worse.\n"
            f"<b>Buy size:</b> {self.cfg.risk.position_size_sol:g} SOL (<code>/set size 0.05</code>)\n\n"
            f"{tested('grad')} /grad shows your own score.\n"
            "Off: <code>/grad off</code>.")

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
            + tested("degen") + "\nThese coins can fall 50-90% in one second, so the "
            f"-{r.stop_loss_pct:g}% stop often sells much lower.")

    def apply_preset(self, name: str) -> str:
        if self.mode:
            self.mode_off()
        p = PRESETS[name]
        for k, v in p["values"].items():
            self._apply(k, v)
        self.focus = name
        self._save()
        return (f"✅ Focus: <b>{p['title']}</b>\n{p['desc']}\n{tested(name)}\n\n"
                + self.show_filters(header=False))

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
        self.mode, self.pre_mode = None, {}
        self.runner_exits = {}
        self.cfg.scan.use_pumpportal = self.base_pumpportal
        if self.path.exists():
            self.path.unlink()
        return n

    # ---- display ----
    def _line(self, k: str) -> str:
        mark = " ✏️" if k in self.overrides else ""
        label = {"dex": "Coins from", "xmode": "X buzz"}.get(k) or SETTINGS[k].label
        return f"<code>{k:<10}</code> {label}: <b>{_fmt(k, _get(self.cfg, k))}</b>{mark}"

    def tested(self) -> str:
        """The test result of whatever the bot is trading right now."""
        custom = any(k in self.overrides for k in FILTER_KEYS)
        return tested(self.mode or self.focus or ("custom" if custom else "default"))

    def focus_title(self) -> str:
        if self.mode:
            return MODE_TITLE[self.mode]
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
    rows.append([("🔥 Degen mode", "/degen on"), ("🏃 Runner mode", "/runner on")])
    rows.append([("🎓 Graduation mode", "/grad")])
    rows.append([("⚙️ All settings", "/settings")])
    return rows
