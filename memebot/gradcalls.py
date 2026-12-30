"""Graduation calls: an alert-only rule for coins that have just moved from pump.fun to PumpSwap.

What 510 recorded graduations showed (Dec 2026): for the first ~5 minutes pump.fun's own "boost"
money (about 17.6 SOL) keeps buying the coin. Coins that many different people want (lots of wallets
in the first 2 seconds, few dust or bot-sized trades, no single big buyer) usually climb during those
minutes and then collapse: half are down about 40% by minute 10. So the call comes 20 seconds after
graduation, and the plan is +30% or out at 4:15, never hold.

The rule (grad_rule.json) was frozen on 2026-12-23 and is NOT proven: it won on three of the four
days it was built on, but new coins only broke even, no better than the skipped ones (NEW_COINS
below). Every graduation is followed, picked or not, so the scorecard shows whether the picks really
beat the coins it skipped.
"""
from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import mean, stdev

RULE = json.loads(Path(__file__).with_name("grad_rule.json").read_text(encoding="utf-8"))
DECIDE_S = RULE["decide_s"]              # judge the first 20 seconds after graduation
# Look up who bought it first, from this second on, if the score so far is nearly a pick. In 328 recorded graduations
# that were 28% of all coins, and every later pick had at least 5 seconds for the answer.
LOOK_S, NEARLY = 8, 0.05
TAKE_PROFIT = RULE["take_profit"]        # +30%
SELL_BY_S = 255                          # last sell alert: 4:15 after graduation
BUY_LAG_S, SELL_LAG_S = 15, 10           # the scorecard gives you this long to tap the buttons
MISSED_OK_S = 3                          # free feeds drop for a second every minute or so (see missed())
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
GRAD_CALLS_FILE = "gradcalls.jsonl"
# PumpSwap's total fee per side by market cap in SOL (it falls as the coin grows)
FEES = [(420, .0125), (1470, .012), (2460, .0115), (3440, .011), (4420, .0105), (9820, .01),
        (float("inf"), .0095)]
EXTRA = 0.005                            # priority fee + slippage per side


# The only fair test: coins the rule was NOT built on (graduated after it was frozen, or rebuilt from
# the chain for days it never saw). Average % per trade after fees, for a person and for the bot.
NEW_COINS = {"n": 106, "you": -2, "bot": -1, "crashed": 21}


def pct(x: int) -> str:
    """+5%, -5% or plain 0%."""
    return f"{x:+d}%" if x else "0%"


PROOF_CALLS = 100                        # the scorecard counts as proof after this many calls ...
PROOF_SE = 2                             # ... if their average is 2x its margin of error above zero


def is_graduation(mint: bytes, creator: bytes) -> bool:
    """True if pump.fun itself made the pool (only its program owns this creator address)."""
    from .solkeys import b58decode, find_program_address
    return find_program_address([b"pool-authority", mint], b58decode(PUMP))[0] == creator


def missed(gaps, t0: float) -> float:
    """Seconds of a coin's first 20 in which the chain feed was down.

    Tested by cutting random 3-second holes into 500 recorded graduations: 91-97% got the same verdict,
    almost every change was a pick turning into a skip, and the remaining picks did about as well."""
    return sum(max(0.0, min(end, t0 + DECIDE_S) - max(start, t0)) for start, end in gaps)


def clues(trades, t0: float) -> dict | None:
    """Six signs of real demand, from the (time, sol, is_buy, wallet) trades of the first seconds."""
    tr = [x for x in trades if x[0] - t0 < DECIDE_S]
    n = len(tr)
    if n < 10:
        return None
    sizes = sorted(x[1] for x in tr)
    bought: Counter = Counter()
    for _, sol, buy, who in tr:
        if buy:
            bought[who] += sol
    top = sorted(bought.values(), reverse=True)
    total = sum(top) or 1e-9
    return {
        "dust": sum(s < 0.05 for s in sizes) / n,                                # tiny trades
        "med": (sizes[(n - 1) // 2] + sizes[n // 2]) / 2,                        # typical size
        "same": Counter(round(s, 3) for s in sizes).most_common(1)[0][1] / n,    # bot-sized trades
        "top1": (top[0] if top else 0) / total,                                  # biggest buyer's share
        "top5": sum(top[:5]) / total,
        "first_wallets": len({who for t, _, buy, who in tr if buy and t - t0 < 2}),
    }


def score(c: dict) -> float:
    """0 to 1: the average rank of the six clues among the coins the rule was built on."""
    s = 0.0
    for k, sign in RULE["signs"].items():
        ref = RULE["ref"][k]
        s += ((bisect_left(ref, c[k]) + bisect_right(ref, c[k])) / 2 / len(ref) - 0.5) * sign
    return s / len(RULE["signs"]) + 0.5


def fee(mcap: float) -> float:
    return next(f for top, f in FEES if mcap < top)


def after_costs(buy: float, sell: float) -> float:
    """% made buying and selling at these market caps (SOL), after pool fees and slippage."""
    return (sell * (1 - fee(sell) - EXTRA) / (buy * (1 + fee(buy) + EXTRA)) - 1) * 100


@dataclass
class GradCall:
    mint: str
    pool: str
    grad: float                    # when it graduated
    t: float                       # when it was judged
    score: float
    pick: bool                     # False: the rule skipped it; followed silently for comparison
    price: float                   # market cap in SOL when judged
    entry: float = 0.0             # ... 15 s later: what you would have paid
    alert: str = ""                # "tp" or "time"
    alert_t: float = 0.0
    result: float | None = None    # % after costs
    sent: bool = False             # was the call sent (not paused / switched off)
    missed: float = 0.0            # seconds of its first 20 the feed was down
    maker: bool = False            # no pick, only because its maker had bought all of it alone


class GradCaller:
    def __init__(self, path: str | None = GRAD_CALLS_FILE, buy_lag: float = BUY_LAG_S,
                 sell_lag: float = SELL_LAG_S, on_pick=None, on_done=None, first=None):
        self.path = path
        self.first = first                               # who bought a coin first (trapcheck.FirstBuyers), optional
        self.buy_lag, self.sell_lag = buy_lag, sell_lag
        self.on_pick, self.on_done = on_pick, on_done    # (call, clues) / (call): graduation mode
        self.on = True
        self.judged: set[str] = set()
        self.open: list[GradCall] = []
        self.done: list[GradCall] = []
        if path and Path(path).exists():
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                try:
                    self.done.append(GradCall(**json.loads(line)))
                except Exception:
                    continue

    def check(self, pools: dict, now: float, gaps=(), down_s: float = 0.0,
              quiet: bool = False) -> list[str]:
        """Judge new graduations and follow the open ones. Returns the messages to send.

        gaps: (from, to) times the chain feed was down; down_s: seconds it has been down right now."""
        out: list[str] = []
        for key, p in pools.items():
            if key in self.judged or not p.canon:
                continue
            if now - p.created < DECIDE_S:
                if self.first and now - p.created >= LOOK_S:
                    c = clues(p.trades, p.created)
                    if c and score(c) >= RULE["threshold"] - NEARLY:
                        self.first(p.mint, p.move)
                continue
            self.judged.add(key)
            hole = missed(gaps, p.created)
            if now - p.created > DECIDE_S + 10 or hole > MISSED_OK_S:
                continue                          # joined late, or too many trades missed: can't judge it
            c = clues(p.trades, p.created)
            if not c or p.price <= 0:
                continue
            s = score(c)
            good = s >= RULE["threshold"]
            maker = good and bool(self.first) and self.first(p.mint, p.move) == "maker"
            call = GradCall(mint=p.mint, pool=key, grad=p.created, t=now, score=round(s, 3), maker=maker,
                            pick=good and not maker, price=p.price, missed=round(hole, 1))
            call.sent = call.pick and self.on and not quiet
            self.open.append(call)
            if call.sent:
                out.append(self._call_text(call, c))
            if call.pick and self.on_pick:
                self.on_pick(call, c)
        self.judged &= set(pools)
        for call in list(self.open):
            p = pools.get(call.pool)
            if p is None or down_s > 10:          # no prices: we can't know the real result
                self.open.remove(call)
                if call.sent and not call.alert:
                    out.append(f"⚠️ <b>SELL NOW</b> {call.mint[:6]}: the price feed dropped, so I can't "
                               "watch this one for you. It won't count in the scorecard.\n"
                               f"<code>{call.mint}</code>\n{links(call.mint)}")
                continue
            self._follow(call, p, now, out)
        return out

    def _follow(self, call: GradCall, p, now: float, out: list[str]):
        if not call.entry and now >= call.t + self.buy_lag:
            call.entry = p.price
        if call.entry and not call.alert:
            up = (p.price / call.entry - 1) * 100
            if up >= TAKE_PROFIT:
                call.alert = "tp"
            elif now - call.grad >= SELL_BY_S:
                call.alert = "time"
            if call.alert:
                call.alert_t = now
                if call.sent:
                    why = (f"💰 <b>SELL NOW</b> {call.mint[:6]}: up about {up:+.0f}%"
                           if call.alert == "tp" else
                           f"⏰ <b>SELL NOW</b> {call.mint[:6]}: time is up ({up:+.0f}%). The boost "
                           "buying ends in a minute and these coins usually crash right after")
                    out.append(f"{why}\n<code>{call.mint}</code>\n{links(call.mint)}")
        if call.alert and now >= call.alert_t + self.sell_lag:
            call.result = round(after_costs(call.entry, p.price), 1)
            self.open.remove(call)
            self.done.append(call)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(call)) + "\n")
            if call.sent:
                out.append(f"{'✅' if call.result > 0 else '❌'} {call.mint[:6]}: "
                           f"<b>{call.result:+.0f}%</b> after fees (buying {self.buy_lag:g} s after the call, "
                           f"selling {self.sell_lag:g} s after the alert)\n{self.stats_line()}")
            if self.on_done:
                self.on_done(call)

    # ---------- texts ----------
    def _call_text(self, call: GradCall, c: dict) -> str:
        return (f"🎓 <b>GRADUATION CALL</b> {call.mint[:6]}\n"
                f"Just moved to PumpSwap with strong real demand (score {call.score * 100:.0f}/100)\n"
                f"{c['first_wallets']} wallets bought in the first 2 seconds, biggest buyer "
                f"{c['top1'] * 100:.0f}%, tiny trades {c['dust'] * 100:.0f}%\n"
                f"Market cap {call.price:,.0f} SOL\n"
                f"<b>Plan:</b> buy within 30 seconds or skip it. I'll tell you when to sell: at "
                f"+{TAKE_PROFIT}%, or about 4 minutes from now no matter what. Don't hold it.\n"
                f"<code>{call.mint}</code>\n{links(call.mint)}\n{self._warning()}")

    def _warning(self) -> str:
        if self.proven():
            return f"⚠️ About 1 in 10 crashes before the sell alert, so keep it small. {self.stats_line()}."
        return (f"🧪 <b>Test call: watch it, don't use real money.</b> On the first {NEW_COINS['n']} new coins "
                f"these calls averaged {pct(NEW_COINS['you'])} each. {self.stats_line()}.")

    def results(self) -> list[float]:
        return [c.result for c in self.done if c.pick and c.result is not None]

    def proven(self) -> bool:
        """Enough finished calls, clearly above zero. If later calls go badly it's unproven again.

        In simulations a rule as good as the past test passes after 100 calls about 93% of the time,
        a worthless one about 4% of the time."""
        r = self.results()
        return len(r) >= PROOF_CALLS and mean(r) > PROOF_SE * stdev(r) / len(r) ** 0.5

    def stats_line(self) -> str:
        r = self.results()
        if not r:
            return "No finished graduation calls yet"
        return (f"Graduation calls: {len(r)} done, {100 * sum(x > 0 for x in r) / len(r):.0f}% won, "
                f"average {sum(r) / len(r):+.1f}% after fees")

    def stats(self) -> str:
        skipped = [c.result for c in self.done if not c.pick and c.result is not None]
        state = "" if self.on_pick else f" ({'on' if self.on else 'off'})"
        lines = [f"<b>🎓 Graduation call scorecard</b>{state}", self.stats_line()]
        if skipped:
            lines.append(f"Coins I skipped: {len(skipped)}, average {sum(skipped) / len(skipped):+.1f}%")
        lines.append(f"Results assume you buy {self.buy_lag:g} s after the call and sell "
                     f"{self.sell_lag:g} s after the alert. Wait for at least {PROOF_CALLS} calls before "
                     "trusting the average.")
        for c in [c for c in self.done if c.pick][-8:][::-1]:
            lines.append(f"• {c.mint[:6]} score {c.score * 100:.0f} → {c.result:+.0f}% "
                         f"({'+30% hit' if c.alert == 'tp' else 'time up'})")
        return "\n".join(lines)


def links(mint: str) -> str:
    return f"https://jup.ag/swap/SOL-{mint}\nhttps://dexscreener.com/solana/{mint}"
