"""Positions, PnL bookkeeping and persistence."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path


@dataclass
class Position:
    token: str
    symbol: str
    entry_price: float        # SOL per token
    amount: float             # tokens held (UI units)
    cost_sol: float
    opened_at: float
    peak_price: float
    raw_amount: int = 0       # base units (live mode)
    exits: dict = field(default_factory=dict)   # own exit rules (RiskConfig fields), e.g. momentum trades
    source: str = ""          # "runner", "momentum", "kol", "grad" or "" (scanner)


@dataclass
class Trade:
    token: str
    symbol: str
    side: str
    sol: float
    price: float
    ts: float
    reason: str = ""
    pnl_sol: float = 0.0
    sig: str = ""


@dataclass
class Portfolio:
    cash_sol: float = 0.0
    positions: dict[str, Position] = field(default_factory=dict)
    trades: list[Trade] = field(default_factory=list)
    last_exit: dict[str, float] = field(default_factory=dict)

    # --- bookkeeping -------------------------------------------------
    def open(self, pos: Position, sig: str = "", reason: str = ""):
        self.positions[pos.token] = pos
        self.cash_sol -= pos.cost_sol
        self.trades.append(Trade(pos.token, pos.symbol, "buy", pos.cost_sol,
                                 pos.entry_price, time.time(), reason, sig=sig))

    def close(self, token: str, proceeds_sol: float, price: float, reason: str, sig: str = ""):
        pos = self.positions.pop(token)
        pnl = proceeds_sol - pos.cost_sol
        self.cash_sol += proceeds_sol
        self.last_exit[token] = time.time()
        self.trades.append(Trade(token, pos.symbol, "sell", proceeds_sol, price,
                                 time.time(), reason, pnl, sig))
        return pnl

    def realized_today(self) -> float:
        today = date.today()
        return sum(t.pnl_sol for t in self.trades
                   if t.side == "sell" and date.fromtimestamp(t.ts) == today)

    def stats(self) -> dict:
        sells = [t for t in self.trades if t.side == "sell"]
        wins = [t for t in sells if t.pnl_sol > 0]
        return {
            "closed": len(sells),
            "win_rate": (len(wins) / len(sells) * 100) if sells else 0.0,
            "realized_sol": sum(t.pnl_sol for t in sells),
            "open": len(self.positions),
        }

    # --- persistence -------------------------------------------------
    def save(self, path: str | Path):
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps({
            "cash_sol": self.cash_sol,
            "positions": {k: asdict(v) for k, v in self.positions.items()},
            "trades": [asdict(t) for t in self.trades],
            "last_exit": self.last_exit,
        }, indent=2))
        tmp.replace(path)

    @classmethod
    def load(cls, path: str | Path, starting_cash: float) -> "Portfolio":
        p = Path(path)
        if not p.exists():
            return cls(cash_sol=starting_cash)
        d = json.loads(p.read_text())
        return cls(
            cash_sol=d["cash_sol"],
            positions={k: Position(**v) for k, v in d["positions"].items()},
            trades=[Trade(**t) for t in d["trades"]],
            last_exit=d.get("last_exit", {}),
        )
