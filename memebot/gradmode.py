"""🎓 Graduation mode (/grad): the bot trades the graduation-call rule (gradcalls.py) by itself.

A call only works if you act within seconds, day and night, so the bot does it. Replayed through this
code, 104 picks out of 510 recorded graduations (Dec 11-23, 2026) averaged +11% after fees at bot
speed (buy 3 s after the pick, sell 2 s after the trigger) against +10% at human speed (15 s and
10 s), and 6% of them lost more than half against 9%.

That is a test on past coins, not proof. So in live mode it only practises, without spending SOL,
until 100 finished practice calls average clearly more than zero (or you /set gradlive 1 yourself).

It has its own stream of PumpSwap trades: the dip caller's feed with the calls switched off.
"""
from __future__ import annotations

import dataclasses
import logging
import statistics
import threading
import time
from pathlib import Path

from .dexscreener import DexScreener
from .dipcaller import DipCaller
from .gradcalls import SELL_BY_S, TAKE_PROFIT, GradCall, GradCaller
from .strategy import exit_signal

log = logging.getLogger("memebot")

SOURCE = "grad"                  # marks these positions in the portfolio
FILE = "gradmode.jsonl"          # the practice scorecard
BUY_LAG_S, SELL_LAG_S = 3, 2     # what a swap needs to land: paper trades wait this long too
TOO_LATE_S = 15                  # still not bought this long after the pick: skip it
PROOF_CALLS = 100                # finished practice calls before live mode may use real SOL ...
PROOF_SE = 2                     # ... and their average must be 2x its margin of error above zero
KEEP_S = 900                     # forget a coin 15 min after it graduated
SAFE = "pump.fun's own pool: no minting, no freezing, liquidity locked"
PLAN = f"sells at +{TAKE_PROFIT}% or {SELL_BY_S // 60}:{SELL_BY_S % 60:02d} after graduation"
NO_STOP = {"take_profit_pct": TAKE_PROFIT, "stop_loss_pct": 100, "trailing_stop_pct": 100,
           "trailing_activate_pct": 1e9}


class GradMode:
    def __init__(self, bot):
        self.bot = bot
        folder = Path(bot.cfg.execution.state_file).resolve().parent
        self.card = GradCaller(str(folder / FILE), BUY_LAG_S, SELL_LAG_S,
                               on_pick=self._picked, on_done=self._scored)
        self.card.on = False                     # it only keeps the score; the trades write messages
        self.on = False                          # may buy
        self.feed: DipCaller | None = None
        self.stopper = threading.Event()
        self.todo: list[tuple[GradCall, dict]] = []                  # picks waiting to be bought
        self.selling: dict[str, tuple[float, str, int]] = {}         # coin -> (when, why, tries)
        self.names: dict[str, str] = {}

    @property
    def live(self) -> bool:
        return self.bot.cfg.execution.mode == "live"

    def held(self) -> list[str]:
        return [t for t, p in list(self.bot.pf.positions.items()) if p.source == SOURCE]

    # ---------- on / off ----------
    def run(self, on: bool):
        """Called on every tick. The feed stays up while the mode is on or a coin is still held."""
        self.on = on
        if on or self.held():
            self.start()
        else:
            self.stop()

    def start(self):
        if self.feed:
            return
        url = self.bot.cfg.execution.rpc_url
        url = url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        self.stopper = threading.Event()
        self.feed = DipCaller(send=lambda text: None, calls_path=None, grads=self.card)
        threading.Thread(target=self.feed.stream, args=(url, self.stopper), daemon=True).start()
        threading.Thread(target=self._loop, args=(self.stopper,), daemon=True).start()

    def stop(self):
        self.stopper.set()
        self.feed = None
        self.todo.clear()

    def _loop(self, stop: threading.Event):
        while not stop.wait(0.5):
            try:
                self.step()
            except Exception:
                log.exception("graduation mode: step failed")

    # ---------- trading ----------
    def step(self):
        """Twice a second: judge new graduations, buy the picks, watch the exits."""
        f, now = self.feed, time.time()
        if f is None:
            return
        f.check_grads(now)
        held = self.held()
        with f.lock:
            for k in [k for k, p in f.pools.items() if now - p.created > KEEP_S and p.mint not in held]:
                del f.pools[k]
            new = [p.mint for p in f.pools.values() if p.canon and p.mint not in self.names]
        for mint in new:                         # ask in the background: a buy must not wait for a name
            self.names[mint] = ""
            threading.Thread(target=self._find_name, args=(mint,), daemon=True).start()
        for item in list(self.todo):
            if now >= item[0].t + (0 if self.live else BUY_LAG_S):
                self.todo.remove(item)
                self._buy(*item)
        for token in [t for t in self.selling if t not in held]:
            del self.selling[token]
        for token in held:
            self._watch(token, now)

    def _picked(self, call: GradCall, clues: dict):
        if self.on:
            self.todo.append((call, clues))

    def _buy(self, call: GradCall, clues: dict):
        b = self.bot
        if not self.on or (self.live and not self.ready()):
            return                               # practice: the scorecard follows it anyway
        with b.trade_lock:
            price, late = self.price(call.mint), time.time() - call.t > TOO_LATE_S
            if late or not price or call.mint in b.pf.positions or call.mint in b.cfg.safety.blacklist \
                    or not b._can_open():
                log.info("graduation pick %s not bought (%s)", call.mint,
                         "too late" if late else "no price" if not price else
                         "paused, at a limit, out of cash or blacklisted")
                return
            why = (f"🎓 graduation pick: score {call.score * 100:.0f}/100 | {clues['first_wallets']} wallets "
                   f"bought in the first 2 s | biggest buyer {clues['top1']:.0%} | tiny trades "
                   f"{clues['dust']:.0%} | mcap {price * 1e9:,.0f} SOL")
            hold = lambda: {"max_hold_min": max(call.grad + SELL_BY_S - time.time(), 0) / 60}
            if not b._buy(call.mint, self.names.get(call.mint) or call.mint[:6], price, why,
                          exits={**NO_STOP, **hold()}, source=SOURCE):
                return
            pos = b.pf.positions[call.mint]
            # +30% counts from the market price; a live fill price also has the fees in it
            spot = self.price(call.mint) or price
            pos.exits = {**NO_STOP, **hold(),
                         "take_profit_pct": (spot * (1 + TAKE_PROFIT / 100) / pos.entry_price - 1) * 100}
        self._save()

    def _watch(self, token: str, now: float):
        """Sell at +30% or when time is up. Paper sells wait as long as a real one needs to land."""
        b, price = self.bot, self.price(token)
        pos = b.pf.positions.get(token)
        if pos is None:
            return
        if token not in self.selling:
            pos.peak_price = max(pos.peak_price, price or 0)
            d = exit_signal(pos.entry_price, pos.peak_price, price or pos.entry_price, pos.opened_at,
                            dataclasses.replace(b.cfg.risk, **pos.exits), now)
            if not d.sell:
                return
            self.selling[token] = (now + (0 if self.live else SELL_LAG_S), d.reason, 0)
        due, why, tries = self.selling[token]
        if now < due:
            return
        if price is None and not self.live:      # paper needs a price: let the main loop find one
            self.selling[token] = (now + 5, why, tries)
            b.wake.set()
            return
        with b.trade_lock:
            b.manage_positions({}, force_reason=why, only=token)
        if token in b.pf.positions:              # the sell failed: again soon, later less often
            self.selling[token] = (now + (5 if tries < 5 else 30), why, tries + 1)
        else:
            self.selling.pop(token, None)
            self._save()

    def _save(self):
        with self.bot.lock:
            self.bot.pf.save(self.bot.cfg.execution.state_file)

    def _find_name(self, mint: str):
        try:
            s = DexScreener().best_pairs([mint]).get(mint)
            self.names[mint] = s.symbol if s else ""
        except Exception:
            pass

    def price(self, token: str) -> float | None:
        """SOL per token right now, from the chain. None: the feed is down or never saw the coin."""
        f = self.feed
        if f is None or (f.down_since and time.time() - f.down_since > 10):
            return None
        with f.lock:
            return next((p.price / 1e9 for p in f.pools.values() if p.mint == token and p.canon), None)

    # ---------- real money only once it is proven ----------
    def proven(self) -> bool:
        """Checked again on every call: if later calls go badly, real trading locks again.

        In simulations a rule as good as the past test opens this lock after 100 calls about 93% of
        the time, a worthless one about 4% of the time."""
        r = self.card.results()
        return len(r) >= PROOF_CALLS and statistics.mean(r) > PROOF_SE * statistics.stdev(r) / len(r) ** 0.5

    def ready(self) -> bool:
        return bool(self.bot.cfg.grad.live_now) or self.proven()

    def _scored(self, call: GradCall):
        if call.pick and self.on and self.live and not self.ready():
            self.bot.notify(f"🎓 <b>Practice, no SOL used:</b> {self.names.get(call.mint) or call.mint[:6]} "
                            f"{call.result:+.0f}% after fees\n{self.card.stats_line()}")

    # ---------- texts ----------
    def lock_text(self) -> str:
        n = len(self.card.results())
        if not self.live:
            return "📝 Paper mode: simulated trades, no real SOL."
        if self.proven():
            return f"🔓 {n} finished practice calls average clearly above zero: it trades real SOL."
        if self.bot.cfg.grad.live_now:
            return ("⚠️ It trades <b>real SOL</b> although the rule isn't proven yet. "
                    "Back to practice: <code>/set gradlive 0</code>")
        return (f"🔒 Practice only, no real SOL yet: it needs {PROOF_CALLS} finished practice calls that "
                f"average clearly above zero ({n} so far). To skip that and risk real SOL now: "
                "<code>/set gradlive 1</code>")

    def status(self) -> str:
        from .rpcpool import host
        f = self.feed
        rpc = getattr(f, "rpc", None)
        state = "connecting" if f is None or not f.feed_ok else (
            f"watching graduations, {f.delay:.0f} s behind the chain"
            + (f" via {host(rpc.url)} (backup)" if rpc and rpc.on_fallback else ""))
        return f"🎓 {state} | {self.card.stats_line()}"

    def text(self) -> str:
        return (f"🎓 Graduation mode is <b>{'ON' if self.bot.settings.grad else 'OFF'}</b>.\n"
                "Buys coins 20 seconds after they move from pump.fun to PumpSwap if many different people "
                f"are buying, then {PLAN}.\n{self.lock_text()}\n\n{self.card.stats()}")
