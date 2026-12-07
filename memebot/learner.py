"""Runner mode keeps learning.

While the chain feed runs, every launch that gets some traction is recorded:
its stats at each 15 s step of its first 8 minutes (the numbers runner mode
filters on) and its price path for the next 45 minutes. Every few hours the
learner replays the recorded coins like the bot would (check the rule every
15 s, buy on the first match, exit with TP/SL/trailing/max hold, ~5% costs)
and searches for the rule + exits that made the most money.

To avoid fooling itself it learns on the older 65% of the data and judges on
the newest 35%. A new rule is only suggested when it beats the current rule
on that unseen part. Data: runner_data/*.jsonl next to the state file
(kept 7 days).
"""
from __future__ import annotations

import bisect
import itertools
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

GRID = [1 + 0.25 * i for i in range(29)]          # 1.0 ... 8.0 minutes
FEATS = ["buyers", "real", "devbuy", "devsold", "snipe", "devlaunch", "avgbuy", "net", "netshare",
         "speed10", "top3", "smart", "live60", "whale", "dip"]
FEAT_DEFAULTS = [0, 0, 0, 0, 0, 0, 0, 0, 0, 999, 1, 0, 999, 0, 0]  # for records made by older versions
TRACK_MIN = 45
MIN_BUYERS_TO_KEEP = 20
COST = 5.0                                         # % per round trip (fees + slippage)
KEEP_DAYS = 7

# rule = (minage, maxage, buyers, real, devbuy, devsold_ok, snipe, devlaunch, avgbuy, net,
#         netshare, speed10, top3, smart, recent buyers in the last 60 s, biggest wallet SOL,
#         max % below the price high)
RULE_KEYS = ["rminage", "rmaxage", "rbuyers", "rreal", "rdevbuy", "rdevsold", "rsnipe",
             "rdevlaunch", "ravgbuy", "rnet", "rnetshare", "rspeed", "rtop3", "rsmart", "rlive", "rwhale", "rdip"]
RULE_GRID = list(itertools.product(
    [1.5, 2, 3], [4, 6], [20, 40, 80], [0, 10], [99], [0, 1], [99], [1, 99], [99],
    [-99, 2, 4, 8, 15], [-99, 0.1, 0.25], [5, 10, 999], [0.3, 0.4, 1], [0, 1], [0, 2], [5, 99], [20, 100]))
# exits = (tp, sl, trail, trailstart, maxhold)
EXIT_KEYS = ["tp", "sl", "trail", "trailstart", "maxhold"]
EXIT_GRID = list(itertools.product([100, 200, 300, 500], [20, 30, 40], [15, 20, 30], [30, 60, 100],
                                   [15, 30, 45]))


def std_mcap(net: float) -> float:
    """Market cap in SOL on the standard pump.fun curve after `net` SOL went in."""
    return (30 + max(net, 0.0)) ** 2 / 32.19


def net_at_progress(pct: float) -> float:
    """Net SOL in when the standard bonding curve is pct% sold (70% ≈ 32 SOL)."""
    sold = min(max(pct, 0), 99.9) / 100 * 793.1                 # million tokens sold
    return 30 * 1073 / (1073 - sold) - 30


def rule_from_cfg(rn) -> tuple:
    return (rn.min_age_min, rn.max_age_min, rn.min_buyers, rn.min_real_buyers, rn.max_dev_buy_sol,
            int(rn.allow_dev_sold), rn.max_snipe_sol, rn.max_dev_launches, rn.max_avg_buy_sol,
            rn.min_net_sol, rn.min_net_share, rn.max_speed10_sec, rn.max_top3_share,
            rn.min_smart_wallets, getattr(rn, "min_recent_buyers", 0),
            getattr(rn, "max_wallet_sol", 99), getattr(rn, "max_dip_pct", 100))


def describe_rule(rule: tuple) -> str:
    (minage, maxage, buyers, real, devbuy, devsold, snipe, devlaunch, avgbuy, net, share,
     speed, top3, smart, *rest) = rule
    live = rest[0] if rest else 0
    whale = rest[1] if len(rest) > 1 else 99
    dip = rest[2] if len(rest) > 2 else 100
    parts = [f"{minage:g}-{maxage:g} min old", f"≥{buyers:g} buyers"]
    if whale < 99:
        parts.append(f"no wallet bought >{whale:g} SOL")
    if live > 0:
        parts.append(f"≥{live:g} buyers in the last minute")
    if dip < 100:
        parts.append(f"price ≤{dip:g}% below its high")
    if speed < 999:
        parts.append(f"10 buyers within {speed:g}s")
    if top3 < 1:
        parts.append(f"top 3 wallets ≤{top3:.0%} of buying")
    if smart > 0:
        parts.append(f"≥{smart:g} smart wallet(s) early")
    if real > 0:
        parts.append(f"≥{real:g} real buyers")
    if net > -99:
        parts.append(f"≥{net:g} SOL net in")
    if share > -1:
        parts.append(f"net ≥{share:.0%} of buys")
    if devbuy < 99:
        parts.append(f"dev buy ≤{devbuy:g}")
    if not devsold:
        parts.append("dev not sold")
    if snipe < 99:
        parts.append(f"snipers ≤{snipe:g} SOL")
    if devlaunch < 99:
        parts.append(f"≤{devlaunch:g} launches by dev")
    if avgbuy < 99:
        parts.append(f"avg buy ≤{avgbuy:g}")
    return ", ".join(parts)


def describe_exits(ex: tuple) -> str:
    tp, sl, trail, ts, hold = ex
    return f"TP +{tp:g}%, SL -{sl:g}%, trail {trail:g}% after +{ts:g}%, max {hold:g} min"


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------
def simulate(path: list, entry_min: float, ex: tuple, cost: float = COST) -> float:
    """% P&L buying at entry_min on a recorded [(minute, net_sol), ...] path."""
    tp, sl, trail, trailstart, hold = ex
    times = [p[0] for p in path]
    j = bisect.bisect_right(times, entry_min)
    entry = std_mcap(path[j - 1][1]) if j else std_mcap(0)
    peak = last = entry
    for t, net in path[j:]:
        if t > entry_min + hold:
            break
        p = std_mcap(net)
        last, peak = p, max(peak, p)
        r = (p / entry - 1) * 100
        if r <= -sl:
            return -sl - 5 - cost                    # stops slip on dumps
        if r >= tp:
            return tp - cost
        if (peak / entry - 1) * 100 >= trailstart and (p / peak - 1) * 100 <= -trail:
            return r - cost
        if p >= 400:                                 # graduation
            return r - cost
    return (last / entry - 1) * 100 - cost


class Dataset:
    """Recorded coins as a numpy array: coins x features x grid times (NaN = no data)."""

    def __init__(self, recs: list[dict], max_net: float = 1e9, cost: float = COST):
        import numpy as np
        self.cost = cost                           # % per round trip (measured on live trades)
        self.max_net = max_net                     # the bot skips coins past max bonding progress
        self.np = np
        self.recs = recs
        F = np.full((len(recs), len(FEATS), len(GRID)), np.nan)
        for i, rec in enumerate(recs):
            for gi, t in enumerate(GRID):
                f = rec["snaps"].get(f"{t:g}")
                if f:
                    F[i, :, gi] = list(f) + FEAT_DEFAULTS[len(f):]
        self.F = F
        self.times = np.array(GRID)
        self.cache: dict = {}

    def entries(self, rule: tuple):
        np, F = self.np, self.F
        (minage, maxage, buyers, real, devbuy, devsold, snipe, devlaunch, avgbuy, net, share,
         speed, top3, smart, *rest) = rule
        live = rest[0] if rest else 0
        whale = rest[1] if len(rest) > 1 else 99
        dip = rest[2] if len(rest) > 2 else 100
        with np.errstate(invalid="ignore"):
            m = ((F[:, 0] >= buyers) & (F[:, 1] >= real) & (F[:, 2] <= devbuy)
                 & ((F[:, 3] == 0) | bool(devsold)) & (F[:, 4] <= snipe) & (F[:, 5] <= devlaunch)
                 & (F[:, 6] <= avgbuy) & (F[:, 7] >= net) & (F[:, 8] >= share)
                 & (F[:, 9] <= speed) & (F[:, 10] <= top3) & (F[:, 11] >= smart)
                 & (F[:, 12] >= live) & (F[:, 13] <= whale) & (F[:, 14] <= dip)
                 & (F[:, 7] <= self.max_net))
        m &= ((self.times >= minage) & (self.times <= maxage))[None, :]
        hit = m.any(1)
        return np.nonzero(hit)[0], m.argmax(1)[hit]

    def backtest(self, rule: tuple, ex: tuple) -> "Result":
        rs = []
        for i, gi in zip(*self.entries(rule)):
            key = (int(i), int(gi), ex)
            if key not in self.cache:
                self.cache[key] = simulate(self.recs[i]["path"], GRID[gi], ex, self.cost)
            rs.append(self.cache[key])
        if not rs:
            return Result(0, 0.0, 0.0)
        return Result(len(rs), sum(rs) / len(rs), sum(r > 0 for r in rs) / len(rs))


@dataclass
class Result:
    n: int
    avg: float
    win: float

    def __str__(self):
        return f"{self.n} trades, avg {self.avg:+.1f}%/trade, {self.win:.0%} winners"


def _score(res: Result, rs_std: float = 60.0) -> float:
    # average minus a penalty for small samples (std of these trades is ~60%)
    return res.avg - rs_std / max(res.n, 1) ** 0.5 if res.n else -1e9


def search(train: "Dataset", rule0: tuple, ex0: tuple, min_trades: int = 10) -> tuple:
    """Best (rule, exits) on train. Rules first (with current exits), then exits."""
    best_rule, best = rule0, _score(train.backtest(rule0, ex0))
    for rule in RULE_GRID:
        res = train.backtest(rule, ex0)
        if res.n >= min_trades and _score(res) > best:
            best_rule, best = rule, _score(res)
    best_ex, best = ex0, _score(train.backtest(best_rule, ex0))
    for ex in EXIT_GRID:
        res = train.backtest(best_rule, ex)
        if res.n >= min_trades and _score(res) > best:
            best_ex, best = ex, _score(res)
    return best_rule, best_ex


# ---------------------------------------------------------------------------
# Recorder + scheduler
# ---------------------------------------------------------------------------
class RunnerLearner:
    def __init__(self, chain, folder: str | Path, every_hours: float = 6, min_coins: int = 300):
        self.chain = chain
        self.progress_source = None            # () -> max bonding progress % the bot buys at
        self.dir = Path(folder) / "runner_data"
        self.every = every_hours * 3600
        self.min_coins = min_coins
        self.track: dict[str, dict] = {}
        self.recorded = 0
        self.last_learn = time.time()
        self.suggestion: dict | None = None       # {"rule", "exits", "new", "old", "at"}
        self.last_report = ""
        self.on_suggestion = None                  # callback(dict)
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.rule_source = None                    # callable -> (rule, exits) currently in use
        self.cost_source = None                    # callable -> (% cost per trade, live trades)
        self.learning = False

    # ---- recording ----
    def _feats(self, c) -> list:
        ch = self.chain
        share = c.net_sol / c.buy_sol if c.buy_sol else 0.0
        return [len(c.buyers), ch.real_buyers(c), round(c.dev_buy, 4), int(c.dev_sold),
                round(c.snipe_sol, 4), ch.dev_launch_count(c.dev), round(c.avg_buy, 4),
                round(c.net_sol, 4), round(share, 4), round(c.speed10, 1), round(c.top3_share, 3),
                ch.smart.count(c.early - {c.dev}), c.buyers_last(60), round(c.whale, 3),
                round(c.dip_pct, 1)]

    def observe(self, now: float | None = None):
        """Sample every tracked coin. Call every few seconds."""
        now = now or time.time()
        with self.chain.lock:
            coins = list(self.chain.coins.values())
        live = set()
        for c in coins:
            age = (now - c.created) / 60
            if age > TRACK_MIN:
                continue
            live.add(c.mint)
            rec = self.track.get(c.mint)
            if rec is None:
                if age > GRID[0] + 0.5:           # started watching too late
                    continue
                rec = self.track[c.mint] = {"mint": c.mint, "symbol": c.symbol,
                                            "created": c.created, "snaps": {}, "path": []}
            with self.chain.lock:
                f = self._feats(c) if age <= GRID[-1] else None
                net = round(c.net_sol, 3)
            if f:
                for t in GRID:
                    if t <= age and f"{t:g}" not in rec["snaps"]:
                        rec["snaps"][f"{t:g}"] = f
            p = rec["path"]
            if not p or (net != p[-1][1] and age - p[-1][0] >= 0.03):
                p.append((round(age, 3), net))
        # finish coins that are old enough (or vanished)
        for mint in [m for m in self.track if m not in live]:
            self._finish(self.track.pop(mint))
        for mint, rec in list(self.track.items()):
            if age_of(rec, now) >= GRID[-1] and not self._keep(rec):
                self.track.pop(mint)                   # never got traction: drop early

    @staticmethod
    def _keep(rec: dict) -> bool:
        return any(f[0] >= MIN_BUYERS_TO_KEEP for f in rec["snaps"].values())

    def _finish(self, rec: dict):
        if not self._keep(rec) or age_of(rec, time.time()) < TRACK_MIN - 1:
            return
        self.dir.mkdir(exist_ok=True)
        day = time.strftime("%Y-%m-%d", time.gmtime(rec["created"]))
        with (self.dir / f"{day}.jsonl").open("a") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")
        self.recorded += 1

    def load(self) -> list[dict]:
        if not self.dir.exists():
            return []
        cutoff = time.time() - KEEP_DAYS * 86400
        recs = []
        for fp in sorted(self.dir.glob("*.jsonl")):
            if fp.stat().st_mtime < cutoff:
                fp.unlink(missing_ok=True)
                continue
            for line in fp.read_text().splitlines():
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    continue
        recs.sort(key=lambda r: r["created"])
        return recs

    # ---- learning ----
    def learn(self, rule0: tuple, ex0: tuple, max_progress: float | None = None) -> str:
        recs = self.load()
        if len(recs) < self.min_coins:
            self.last_report = (f"📚 Collecting data: {len(recs)}/{self.min_coins} coins recorded "
                                "(need more before learning).")
            return self.last_report
        try:
            import numpy  # noqa: F401  (compiled; some Windows security settings block it)
        except ImportError as e:
            self.last_report = ("📚 Learning needs numpy, which could not load on this PC "
                                f"({e}). Runner mode still trades; only /learn is off.")
            return self.last_report
        cut = int(len(recs) * 0.65)
        if max_progress is None:
            max_progress = self.progress_source() if self.progress_source else 100
        cap = net_at_progress(max_progress) if max_progress < 100 else 1e9
        cost, n_live = self.cost_source() if self.cost_source else (COST, 0)
        train, test = Dataset(recs[:cut], cap, cost), Dataset(recs[cut:], cap, cost)
        rule, ex = search(train, rule0, ex0)
        old_t, new_t = test.backtest(rule0, ex0), test.backtest(rule, ex)
        old_all = Dataset(recs, cap, cost).backtest(rule0, ex0)
        hours = (recs[-1]["created"] - recs[0]["created"]) / 3600
        lines = [f"📚 <b>Runner learning</b> ({len(recs)} coins, {hours:.0f}h of data)",
                 f"Current rule on all data: {old_all}",
                 f"Current rule on newest data: {old_t}",
                 (f"Costs: {cost:.1f}% per trade, measured on my last {n_live} live trades"
                  if n_live >= 5 else f"Costs: {cost:.0f}% per trade (assumed)")]
        better = (new_t.n >= 8 and new_t.avg > 0 and new_t.avg > old_t.avg + 2
                  and (rule, ex) != (rule0, ex0))
        if better:
            self.suggestion = {"rule": rule, "exits": ex, "new": str(new_t), "old": str(old_t),
                               "at": time.time()}
            lines += ["", "💡 <b>Found a better rule</b> (judged on the newest data it did not learn from):",
                      f"Buy: {describe_rule(rule)}", f"Sell: {describe_exits(ex)}",
                      f"Newest data: {new_t} (current: {old_t.avg:+.1f}%)"]
        else:
            self.suggestion = None
            lines.append("✅ Current rule is still the best found.")
        self.last_report = "\n".join(lines)
        return self.last_report

    def apply_values(self) -> dict:
        s = self.suggestion
        if not s:
            return {}
        vals = dict(zip(RULE_KEYS, s["rule"]))
        vals["rnetshare"] = max(vals["rnetshare"], -1)
        vals.update(zip(EXIT_KEYS, s["exits"]))
        return vals

    def _run(self):
        while not self._stop.is_set():
            try:
                self.observe()
                if time.time() - self.last_learn >= self.every and self.rule_source:
                    self.last_learn = time.time()
                    self.learning = True
                    rule0, ex0 = self.rule_source()
                    self.learn(rule0, ex0)
                    if self.suggestion and self.on_suggestion:
                        self.on_suggestion(self.suggestion)
            except Exception as e:
                log.warning("learner: %s", e)
            finally:
                self.learning = False
            self._stop.wait(3)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def status(self) -> str:
        n = sum(1 for _ in self.dir.glob("*.jsonl")) if self.dir.exists() else 0
        nxt = max(0, self.every - (time.time() - self.last_learn)) / 3600
        return (f"📚 learning: {self.recorded} coins recorded this run, {n} day file(s), "
                f"next check in {nxt:.1f}h")


def age_of(rec: dict, now: float) -> float:
    return (now - rec["created"]) / 60
