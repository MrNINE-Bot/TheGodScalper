"""Configuration loading (TOML file + env overrides for secrets)."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class ScanConfig:
    chain: str = "solana"
    interval_sec: int = 30
    min_liquidity_usd: float = 20_000
    max_liquidity_usd: float = 2_000_000
    min_volume_h1_usd: float = 25_000
    min_volume_m5_usd: float = 0
    min_age_min: float = 10          # skip brand-new pairs (sniping honeypots)
    max_age_hours: float = 72
    min_buys_m5: int = 15
    min_buy_sell_ratio_m5: float = 1.3
    min_price_change_m5: float = 2.0   # % momentum required to enter
    max_price_change_h1: float = 300.0 # skip if already mooned too hard
    min_fdv_usd: float = 0
    max_fdv_usd: float = 20_000_000
    quote_tokens: list[str] = field(default_factory=lambda: ["SOL"])
    use_geckoterminal: bool = True     # extra coin source (new/trending pools)
    use_pumpportal: bool = False       # live pump.fun launch feed (degen mode)
    max_bonding_progress_pct: float = 100  # don't buy coins further along the curve
    min_bonding_progress_pct: float = 0    # need real SOL in the curve (anti wash-trading)
    # X / Twitter buzz from J7Tracker: "off", "boost" (buzzed coins get looser
    # filters) or "only" (buy only coins with buzz)
    x_mode: str = "off"
    x_min_buzz: float = 1.0            # 1 = one 10k-follower account; 2 = 100k ...
    x_min_followers: int = 10_000
    x_window_min: float = 30
    # e.g. ["pumpfun", "pumpswap"] = pump.fun coins only; empty = any DEX
    allowed_dexes: list[str] = field(default_factory=list)


@dataclass
class RunnerConfig:
    """Runner mode: what pump.fun runners had in common in their first minutes.

    Defaults come from a live on-chain study of ~2,100 launches (see README):
    the filters that mattered were many buyers AND real net SOL inflow. Dev buy,
    snipers, serial devs and average buy size did not improve results, so they
    are off (99) by default but can be tightened with /set.
    """
    min_age_min: float = 3
    max_age_min: float = 6
    min_buyers: int = 40             # unique wallets that bought
    min_real_buyers: int = 0         # ... not counting the dev and bot wallets
    max_dev_buy_sol: float = 99      # big dev buys = dev plans to dump
    max_snipe_sol: float = 99        # SOL bought in the first 3 s (snipers / bundles)
    max_dev_launches: int = 99       # launches by the same dev in the last hour
    max_avg_buy_sol: float = 99      # many small buyers, not a few whales
    min_net_sol: float = 8.0         # buys minus sells: real money in (beats fake volume)
    min_net_share: float = 0.10      # net SOL / buy SOL: wash-trading bots keep this near 0
    allow_dev_sold: bool = True
    max_speed10_sec: float = 10      # seconds until 10 different wallets bought (runners: ~3 s)
    max_top3_share: float = 0.4      # top 3 wallets' share of all buying (runners: ~15%)
    min_smart_wallets: int = 0       # early buyers that bought early into past runners
    min_recent_buyers: int = 2       # different wallets buying in the last 60 s (still alive)
    max_wallet_sol: float = 99       # biggest single wallet's total buys (whales dump); 99 = off
    max_dip_pct: float = 20          # skip if price is more than this % below its high; 100 = off
    learn_auto: bool = False         # apply better rules found by the learner automatically
    learn_always: bool = False       # keep the chain feed + learning on outside runner mode
    # 📈 Momentum add-on: in runner mode also buy coins pumping right now (DexScreener
    # momentum filters, /focus momentum), each with its own quick exits
    momentum: bool = False
    momentum_tp: float = 40          # % take profit for momentum trades
    momentum_sl: float = 20          # % stop loss
    momentum_trail: float = 15       # % trailing stop ...
    momentum_trailstart: float = 20  # ... once up this much
    momentum_maxhold: float = 60     # minutes


@dataclass
class SafetyConfig:
    use_rugcheck: bool = True
    max_rugcheck_score: int = 30       # rugcheck score_normalised, 0-100 (lower = safer)
    reject_on_danger_risk: bool = True
    skip_maker_owned: bool = True      # after pump.fun: skip coins that their maker bought alone (trapcheck.py)
    blacklist: list[str] = field(default_factory=list)


@dataclass
class RiskConfig:
    position_size_sol: float = 0.1
    max_open_positions: int = 3
    take_profit_pct: float = 60.0
    stop_loss_pct: float = 20.0
    trailing_stop_pct: float = 15.0    # from peak, once trailing activates
    trailing_activate_pct: float = 25.0
    max_hold_min: float = 120.0
    daily_loss_limit_sol: float = 0.5  # stop opening positions after this
    cooldown_min: float = 240.0        # don't re-buy a token for this long
    exit_bonding_progress_pct: float = 100  # sell before pump.fun graduation (100 = off)


@dataclass
class ExecConfig:
    mode: str = "paper"                # "paper" or "live"
    rpc_url: str = "https://api.mainnet-beta.solana.com"
    jupiter_base: str = "https://api.jup.ag/swap/v1"      # if it doesn't answer: its old address, see executor.py
    slippage_bps: int = 300
    priority_fee_lamports: int | str = "auto"
    paper_starting_sol: float = 2.0
    paper_fee_pct: float = 1.0         # simulated slippage+fees per side
    reclaim_deposits: bool = True      # live: close emptied token accounts, get their deposits back
    state_file: str = "state.json"


@dataclass
class KolConfig:
    """KOL copy mode: buy pump.fun coins right after wallets you follow buy them."""
    enabled: bool = False
    min_kols: int = 1                # different followed wallets that bought the coin (10 min)
    min_buy_sol: float = 0.3         # ignore small test buys
    fresh_sec: float = 15            # copy only buys seen in the last N seconds
    max_chase_pct: float = 30        # skip if price already this % above the KOL's buy
    max_progress_pct: float = 85     # skip coins this close to graduating
    sell_with_kol: bool = True       # sell when a KOL you copied sells


@dataclass
class GradConfig:
    """🎓 Graduation mode (/grad on)."""
    live_now: bool = False           # live mode: use real SOL before 100+ practice calls prove the rule


@dataclass
class TelegramConfig:
    enabled: bool = True               # active only if token + chat id are set
    summary_min: float = 60            # periodic status message; 0 = off
    notify_rejections: bool = False    # also message "unsafe token" skips
    token: str | None = None           # from env MEMEBOT_TELEGRAM_TOKEN
    chat_id: str | None = None         # from env MEMEBOT_TELEGRAM_CHAT_ID


@dataclass
class Config:
    scan: ScanConfig = field(default_factory=ScanConfig)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    kol: KolConfig = field(default_factory=KolConfig)
    grad: GradConfig = field(default_factory=GradConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    execution: ExecConfig = field(default_factory=ExecConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    private_key: str | None = None     # from env only, never the file


def _fill(dc_type, data: dict):
    known = {f.name for f in fields(dc_type)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown keys in [{dc_type.__name__}]: {sorted(unknown)}")
    return dc_type(**data)


class ConfigTypo(ValueError):
    """config.toml could not be read (a typo)."""


def load_config(path: str | Path | None) -> Config:
    raw: dict = {}
    if path and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8-sig")
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            import re
            m = re.search(r"line (\d+)", str(e))
            line = getattr(e, "lineno", None) or (int(m.group(1)) if m else None)
            bad = text.splitlines()[line - 1] if line and line <= len(text.splitlines()) else ""
            raise ConfigTypo(
                f"\n{path} has a typo on line {line}:\n    {bad}\n"
                "Numbers need no quotes or % sign (take_profit_pct = 30), use a dot for decimals "
                "(0.05, not 0,05), words need quotes (mode = \"paper\"), true/false are lowercase.") from None
    cfg = Config(
        scan=_fill(ScanConfig, raw.get("scan", {})),
        runner=_fill(RunnerConfig, raw.get("runner", {})),
        kol=_fill(KolConfig, raw.get("kol", {})),
        grad=_fill(GradConfig, raw.get("grad", {})),
        safety=_fill(SafetyConfig, raw.get("safety", {})),
        risk=_fill(RiskConfig, raw.get("risk", {})),
        execution=_fill(ExecConfig, raw.get("execution", {})),
        telegram=_fill(TelegramConfig, raw.get("telegram", {})),
    )
    cfg.telegram.token = os.getenv("MEMEBOT_TELEGRAM_TOKEN") or None
    cfg.telegram.chat_id = os.getenv("MEMEBOT_TELEGRAM_CHAT_ID") or None
    if os.getenv("MEMEBOT_RPC_URL"):
        cfg.execution.rpc_url = os.environ["MEMEBOT_RPC_URL"]
    cfg.private_key = os.getenv("MEMEBOT_PRIVATE_KEY")
    if cfg.execution.mode not in ("paper", "live"):
        raise ValueError("execution.mode must be 'paper' or 'live'")
    return cfg
