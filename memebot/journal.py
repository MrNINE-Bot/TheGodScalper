"""The bot learns from its own trades.

Every runner-mode and KOL-copy trade is written to runner_data/trades.jsonl with the coin's
stats at entry (the numbers the runner rule filters on), the price the bot saw
and the price it really got, on both the buy and the sell.

Two things are learned from them:

* Real costs. The learner's replays assume ~5% per round trip (fees +
  slippage). Live fills on pump.fun can cost more. After a few live trades the
  learner uses the bot's own measured cost instead, so the rules it suggests
  are judged on what trading really costs this wallet.
* Which KOLs are worth copying (/kol): each followed wallet's copy results.
* Which clues worked on the bot's own trades (/learn trades): for each clue,
  how trades with a better value did against trades with a worse value.
  This is a report only: a handful of trades is too few to change the rule on
  its own. Rule changes still come from the learner's replays of thousands
  of recorded launches.

Checked and rejected: pausing after a losing streak. On six live sessions the
trade after a losing run did no worse than the trade after a winning run, so
the bot keeps trading through streaks (the daily loss limit still applies).
"""
from __future__ import annotations

import json
import statistics
import threading
import time
from pathlib import Path

DEFAULT_COST = 5.0      # % per round trip used until enough live trades are measured
MIN_LIVE_FOR_COST = 5
COST_WINDOW = 30        # newest live trades used to measure costs

# (feature name in learner.FEATS, label, True if a lower value is better)
CLUES = [("speed10", "10 buyers fast", True), ("top3", "top 3 wallets small share", True),
         ("dip", "near its price high", True), ("live60", "many buyers last minute", False),
         ("whale", "no big wallet", True), ("buyers", "many buyers", False),
         ("net", "much net SOL in", False), ("netshare", "net share of buys", False)]


class TradeJournal:
    def __init__(self, folder: str | Path):
        self.dir = Path(folder) / "runner_data"
        self.path = self.dir / "trades.jsonl"
        self.open_path = self.dir / "open_trades.json"
        self.lock = threading.Lock()
        try:
            self.open: dict[str, dict] = json.loads(self.open_path.read_text())
        except (OSError, ValueError):
            self.open = {}

    # ---- recording ----
    def _save_open(self):
        self.dir.mkdir(exist_ok=True)
        self.open_path.write_text(json.dumps(self.open))

    def opened(self, token: str, symbol: str, quote: float, fill: float, sol: float,
               live: bool, feats: list | None = None, feat_names: list | None = None,
               rule: str = "", kols: list | None = None, source: str = ""):
        with self.lock:
            self.open[token] = {
                "mint": token, "symbol": symbol, "t_in": time.time(), "sol_in": sol,
                "quote_in": quote, "fill_in": fill, "live": live, "rule": rule,
                "source": source or ("kol" if kols else "runner"), "kols": list(kols or []),
                "feats": dict(zip(feat_names, feats)) if feats and feat_names else {}}
            self._save_open()

    def closed(self, token: str, quote: float, fill: float, sol_out: float, reason: str) -> dict | None:
        with self.lock:
            rec = self.open.pop(token, None)
            if rec is None:
                return None
            self._save_open()
            real = (sol_out / rec["sol_in"] - 1) * 100 if rec["sol_in"] else 0.0
            chart = (quote / rec["quote_in"] - 1) * 100 if rec["quote_in"] else real
            rec.update(t_out=time.time(), sol_out=sol_out, quote_out=quote, fill_out=fill,
                       reason=reason, real_pct=round(real, 2), chart_pct=round(chart, 2),
                       cost_pct=round(chart - real, 2))
            with self.path.open("a") as f:
                f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            return rec

    def forget(self, token: str):
        with self.lock:
            if self.open.pop(token, None) is not None:
                self._save_open()

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    # ---- learning ----
    def cost_pct(self, recs: list[dict] | None = None) -> tuple[float, int]:
        """(% round-trip cost the learner should assume, live trades it is based on)."""
        recs = self.records() if recs is None else recs
        live = [r["cost_pct"] for r in recs            # graduated coins cost less than launches
                if r.get("live") and r.get("source") != "grad"][-COST_WINDOW:]
        if len(live) < MIN_LIVE_FOR_COST:
            return DEFAULT_COST, len(live)
        return min(max(statistics.median(live), 2.0), 30.0), len(live)

    def summary(self) -> str:
        recs = self.records()
        if not recs:
            return "📒 No trades recorded yet."
        real = [r["real_pct"] for r in recs]
        cost, n_live = self.cost_pct(recs)
        txt = (f"📒 {len(recs)} trade(s): avg {statistics.mean(real):+.1f}%/trade, "
               f"{sum(x > 0 for x in real) / len(real):.0%} winners")
        if n_live >= MIN_LIVE_FOR_COST:
            txt += f" | real cost {cost:.1f}%/round trip (from {n_live} live trades)"
        return txt

    def report(self, min_trades: int = 10) -> str:
        recs = self.records()
        lines = ["📒 <b>What my own trades say</b>", self.summary()]
        if not recs:
            return "\n".join(lines)
        chart = statistics.mean(r["chart_pct"] for r in recs)
        real = statistics.mean(r["real_pct"] for r in recs)
        lines.append(f"Price moved {chart:+.1f}% on average; after fees and slippage "
                     f"the bot kept {real:+.1f}%.")
        cost, n_live = self.cost_pct(recs)
        if n_live < MIN_LIVE_FOR_COST:
            lines.append(f"Learner assumes {cost:.0f}% costs per trade until it has "
                         f"{MIN_LIVE_FOR_COST} live trades ({n_live} so far).")
        else:
            lines.append(f"Learner now judges rules with the real cost: {cost:.1f}% per trade.")
        with_f = [r for r in recs if r.get("feats") and r.get("source", "runner") == "runner"]
        if len(with_f) < min_trades:
            lines.append(f"\nClue check starts after {min_trades} trades ({len(with_f)} so far).")
            return "\n".join(lines)
        lines.append("\n<b>Clues on my trades</b> (better half vs worse half, avg per trade):")
        for key, label, low_good in CLUES:
            vals = [(r["feats"][key], r["real_pct"]) for r in with_f if key in r["feats"]]
            if len(vals) < min_trades:
                continue
            med = statistics.median(v for v, _ in vals)
            good = [p for v, p in vals if (v < med if low_good else v > med)]
            bad = [p for v, p in vals if (v >= med if low_good else v <= med)]
            if not good or not bad:
                continue
            g, b = statistics.mean(good), statistics.mean(bad)
            mark = "✅" if g > b + 5 else ("❌" if g < b - 5 else "➖")
            lines.append(f"{mark} {label}: {g:+.0f}% (n={len(good)}) vs {b:+.0f}% (n={len(bad)})")
        lines.append("Few trades = noisy. The rule itself changes only through /learn, "
                     "which tests on thousands of recorded launches.")
        return "\n".join(lines)

    def kol_results(self) -> dict[str, list[float]]:
        """wallet -> real % of each closed copy of that KOL."""
        out: dict[str, list[float]] = {}
        for r in self.records():
            for w in r.get("kols") or []:
                out.setdefault(w, []).append(r["real_pct"])
        return out
