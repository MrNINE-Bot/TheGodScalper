"""Main loop: scan -> filter -> safety -> buy; monitor -> exit. Reports to Telegram."""
from __future__ import annotations

import json
import logging
import signal
import threading
import time
from datetime import date
from pathlib import Path

from .config import Config
from .dexscreener import DexScreener, PairSnapshot
from .executor import JupiterExecutor, PaperExecutor
from .portfolio import Portfolio, Position
from .safety import SafetyChecker
from .strategy import entry_signal, exit_signal
import dataclasses

from . import gradcalls, gradmode
from .chainfeed import ChainLaunches
from .journal import TradeJournal
from .solkeys import b58decode
from .learner import (EXIT_KEYS, FEATS, RULE_KEYS, RunnerLearner, describe_exits, describe_rule,
                      rule_from_cfg)
from .pumpfun import PumpLaunches, read_curves
from .pumpcalls import PumpCallouts, load_api_key
from .xfeed import J7Feed, XBuzz
from .sources import GeckoTerminal
from .settings import (MODE_TITLE, PRESETS, RUNNER, SETTINGS, SettingsStore, focus_buttons,
                       momentum_exits, preset_scan, tested)
from .telegram import HELP, Telegram, esc

log = logging.getLogger("memebot")


def _dex_link(token: str, symbol: str) -> str:
    return f'<a href="https://dexscreener.com/solana/{esc(token)}">{esc(symbol)}</a>'


class Bot:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.dex = DexScreener(cfg.scan.chain)
        self.gecko = (GeckoTerminal() if cfg.scan.use_geckoterminal
                      and cfg.scan.chain == "solana" else None)
        self.launches = PumpLaunches()
        self.chain = ChainLaunches(
            cfg.execution.rpc_url,
            Path(cfg.execution.state_file).resolve().with_name("smart_wallets.json"))
        self.xbuzz = XBuzz(cfg.scan.x_window_min, cfg.scan.x_min_followers)
        self.safety = SafetyChecker(cfg.safety, rpc_url=cfg.execution.rpc_url)
        ex = cfg.execution
        if ex.mode == "live":
            if not cfg.private_key:
                raise SystemExit("live mode needs MEMEBOT_PRIVATE_KEY in the environment")
            self.exec = JupiterExecutor(ex, cfg.private_key)
            start = self.exec.sol_balance()
        else:
            self.exec = PaperExecutor(ex)
            start = ex.paper_starting_sol
        if ex.mode == "live":
            # never mix simulated positions with real ones
            sf = Path(ex.state_file)
            ex.state_file = str(sf.with_name(sf.stem + "_live" + sf.suffix))
        self.pf = Portfolio.load(ex.state_file, start)
        if ex.mode == "live":
            self.pf.cash_sol = start  # wallet is the source of truth
        self.start_value = self.pf.cash_sol + sum(p.cost_sol for p in self.pf.positions.values())
        self.running = True
        self.paused = False
        self.close_all_requested = False
        self.last_snaps: dict[str, PairSnapshot] = {}
        self.wake = threading.Event()
        self.last_summary = time.time()
        self.loss_limit_notified: date | None = None
        self.lock = threading.Lock()   # guards portfolio reads from the telegram thread
        self.settings = SettingsStore(
            cfg, Path(ex.state_file).with_name("settings_override.json"))
        self.xfeed = J7Feed(self.xbuzz, Path(ex.state_file).with_name("j7_refresh_token.txt"))
        self.calls = PumpCallouts(load_api_key(Path(ex.state_file).resolve().parent),
                                  cfg.scan.x_window_min)
        self.learner = RunnerLearner(self.chain, Path(ex.state_file).resolve().parent)
        self.learner.rule_source = self._current_rule
        self.learner.progress_source = lambda: self.cfg.scan.max_bonding_progress_pct
        self.learner.on_suggestion = self._on_suggestion
        self.journal = TradeJournal(Path(ex.state_file).resolve().parent)
        self.learner.cost_source = self.journal.cost_pct
        # KOL copy mode
        self.kol_file = Path(ex.state_file).with_name("kol_wallets.json")
        self.chain.kols = self._load_kols()
        self.kol_wake = threading.Event()
        self.chain.on_kol = self.kol_wake.set
        self.exit_wake = threading.Event()   # a held coin traded on-chain: check its exits now
        self.chain.on_held = self.exit_wake.set
        self.chain.on_held = self.exit_wake.set
        self.trade_lock = threading.RLock()   # main loop and KOL thread never trade at once
        self.reclaim_all = False              # /reclaim yes: close every empty token account
        self.reclaim_due = True               # sold something since the last automatic clean-up
        self.reclaim_at = 0.0                 # last clean-up try
        self.reclaim_skip: set[str] = set()   # coins whose account cannot be closed
        self.grad = gradmode.GradMode(self)   # 🎓 /grad on
        self.tg = self._setup_telegram()

    # ------------------------------------------------------------------
    # Telegram
    # ------------------------------------------------------------------
    def _setup_telegram(self) -> Telegram | None:
        t = self.cfg.telegram
        if not t.enabled:
            return None
        if not t.token:
            log.info("telegram off (set MEMEBOT_TELEGRAM_TOKEN)")
            return None
        claim = str(Path(self.cfg.execution.state_file).with_name("telegram_owner.txt"))
        tg = Telegram(t.token, t.chat_id, claim_file=claim)
        if not tg.chat_id:
            log.warning("telegram: no owner yet - open your bot in Telegram and send /start")
        tg.command("start")(lambda _: HELP)
        tg.command("help")(lambda _: HELP)
        tg.command("status")(lambda _: self.status_text())
        tg.command("positions")(lambda _: self.positions_text())
        tg.command("trades")(lambda _: self.trades_text())
        tg.command("pause")(self._cmd_pause)
        tg.command("resume")(self._cmd_resume)
        tg.command("closeall")(self._cmd_closeall)
        tg.command("reclaim")(self._cmd_reclaim)
        tg.command("settings")(lambda _: self.settings.show())
        tg.command("focus")(self._cmd_focus)
        tg.command("degen")(self._cmd_degen)
        tg.command("runner")(self._cmd_runner)
        tg.command("grad")(self._cmd_grad)
        tg.command("learn")(self._cmd_learn)
        tg.command("kol")(self._cmd_kol)
        tg.command("xtrend")(lambda _: self.xtrend_text())
        tg.command("filters")(lambda _: (self.settings.show_filters(), focus_buttons()))
        tg.command("set")(self._cmd_set)
        tg.command("resetsettings")(self._cmd_resetsettings)
        return tg

    def notify(self, text: str):
        if self.tg:
            self.tg.send(text)

    def _cmd_pause(self, _):
        self.paused = True
        return "⏸ Paused: no new positions. Open positions are still managed. /resume to continue."

    def _cmd_resume(self, _):
        self.paused = False
        return "▶️ Resumed: looking for entries."

    def _cmd_set(self, arg: str):
        parts = arg.replace("=", " ").split()
        if len(parts) != 2:
            return ("Usage: <code>/set NAME VALUE</code>\n"
                    "Examples: <code>/set tp 80</code>  <code>/set sl 15</code>  "
                    "<code>/set size 0.05</code>\nSee all names: /settings")
        key, raw = parts[0].lower(), parts[1].rstrip("%").replace("$", "").replace(",", "")
        if key not in SETTINGS and key not in ("dex", "xmode"):
            return f"Unknown setting <code>{esc(key)}</code>. Names: " + ", ".join(
                f"<code>{k}</code>" for k in [*SETTINGS, "dex", "xmode"])
        if key in ("dex", "xmode"):
            value = parts[1]
        else:
            try:
                value = float(raw)
            except ValueError:
                return f"<code>{esc(parts[1])}</code> is not a number."
        try:
            with self.lock:
                msg = self.settings.set(key, value)
        except ValueError as e:
            return f"❌ {esc(e)}"
        log.info("setting changed via telegram: %s = %s", key, value)
        return "✅ " + msg + "\nApplies now, also to open positions."

    def _cmd_focus(self, arg: str):
        name = arg.strip().lower()
        if not name:
            lines = [f"<b>🎯 What should the bot trade?</b>  now: "
                     f"<b>{self.settings.focus_title()}</b>\n"]
            for k, p in PRESETS.items():
                lines.append(f"<b>{p['title']}</b>\n{p['desc']}\n{tested(k)}\n")
            lines += [f"<b>{MODE_TITLE[k]}</b> mode\n{tested(k)}\n" for k in MODE_TITLE]
            lines.append("Tap one. TP, SL and buy size stay as they are (modes bring their own).")
            return "\n".join(lines), focus_buttons()
        if name not in PRESETS:
            return "Unknown focus. Options: " + ", ".join(PRESETS), focus_buttons()
        with self.lock:
            msg = self.settings.apply_preset(name)
        log.info("focus changed via telegram: %s", name)
        return msg, focus_buttons()

    def xtrend_text(self) -> str:
        sc = self.cfg.scan
        lines = [f"<b>🐦 Social buzz</b> (X + pump.fun, last {sc.x_window_min:g} min)",
                 self.xfeed.status(), self.calls.status(),
                 f"Mode: <b>{esc(sc.x_mode)}</b>  (change: <code>/set xmode boost</code>)"]
        if not (self.xfeed.configured or self.calls.configured):
            lines.append("\nSet up J7Tracker (<code>j7_refresh_token.txt</code>) and/or a "
                         "pump.fun API key (<code>pumpfun_api_key.txt</code>), see README.")
            return "\n".join(lines)
        mints = list(dict.fromkeys(self.xbuzz.mentioned_mints() + self.calls.called_mints()))
        scored = []
        for m in mints:
            snap = self.last_snaps.get(m)
            sym = snap.symbol if snap else m[:6] + "…"
            b = self.xbuzz.buzz(m, sym, snap.name if snap else "")
            cs, ctxt = self.calls.score(m)
            scored.append((b.score + cs, m, sym, snap, [t for t in (b.summary(), ctxt) if t]))
        scored.sort(key=lambda x: -x[0])
        lines.append("\n<b>Most talked-about coins</b>")
        if not scored:
            lines.append("none yet")
        for score, m, sym, snap, why in scored[:8]:
            mc = f" | mcap ${snap.fdv:,.0f}" if snap and snap.fdv else ""
            lines.append(f"• {_dex_link(m, sym)} buzz {score:.1f}{mc}\n  {esc(' | '.join(why))}")
        words = self.xbuzz.trending_words()
        if words:
            lines.append("\n<b>Trending words</b> (accounts posting it)")
            lines.append(", ".join(f"{esc(w)} ({n})" for w, n in words))
        return "\n".join(lines)

    def _cmd_degen(self, arg: str):
        a = arg.strip().lower()
        if a in ("on", "1", "yes"):
            with self.lock:
                msg = self.settings.degen_on()
            log.warning("DEGEN mode enabled via telegram")
            self.wake.set()
            return msg
        if a in ("off", "0", "no"):
            with self.lock:
                return self.settings.degen_off()
        state = "ON 🔥" if self.settings.degen else "OFF"
        return (f"Degen mode is <b>{state}</b>.\n"
                "Snipes fresh pump.fun launches with volume at tiny market caps, quick flips, "
                "sells before graduation.", [[("🔥 Turn ON", "/degen on"), ("🧊 Turn OFF", "/degen off")]])

    def _cmd_runner(self, arg: str):
        a = arg.strip().lower()
        if a in ("on", "1", "yes"):
            with self.lock:
                msg = self.settings.mode_on("runner")
            log.warning("RUNNER mode enabled via telegram")
            self.wake.set()
            return msg
        if a in ("off", "0", "no"):
            with self.lock:
                return self.settings.mode_off("runner")
        state = "ON 🏃" if self.settings.runner else "OFF"
        extra = f"\n{self.chain.stats()}" if self.settings.runner else ""
        return (f"Runner mode is <b>{state}</b>.{extra}\n"
                "Watches every pump.fun launch on-chain and buys the ones that look like past "
                "runners in their first minutes (many real buyers, small dev buy, dev not "
                "dumping, no snipers).",
                [[("🏃 Turn ON", "/runner on"), ("🧊 Turn OFF", "/runner off")]])

    def _cmd_grad(self, arg: str):
        a = arg.strip().lower()
        if a in ("on", "1", "yes"):
            with self.lock:
                msg = self.settings.mode_on("grad")
            log.warning("GRADUATION mode enabled via telegram")
            self.wake.set()
            return f"{msg}\n\n{self.grad.lock_text()}"
        if a in ("off", "0", "no"):
            with self.lock:
                return self.settings.mode_off("grad")
        return self.grad.text(), [[("🎓 Turn ON", "/grad on"), ("🧊 Turn OFF", "/grad off")]]

    # ---- KOL copy mode ----
    def _load_kols(self) -> dict[str, str]:
        try:
            d = json.loads(self.kol_file.read_text())
            return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_kols(self):
        self.kol_file.write_text(json.dumps(self.chain.kols, indent=1))

    def _cmd_kol(self, arg: str):
        parts = arg.split()
        a = parts[0].lower() if parts else ""
        if a in ("on", "off"):
            with self.lock:
                msg = self.settings.set("kol", 1 if a == "on" else 0)
            self.wake.set()
            if a == "on":                   # tested: copying wallets that had made money before
                msg += "\n" + tested("kol")
            if a == "on" and not self.chain.kols:
                msg += "\nNo wallets yet: /kol add ADDRESS NAME"
            return msg
        if a == "add":
            if len(parts) < 2:
                return "Usage: /kol add WALLET_ADDRESS [name]"
            addr = parts[1]
            try:
                ok = len(b58decode(addr)) == 32
            except Exception:
                ok = False
            if not ok:
                return "That is not a Solana wallet address."
            name = " ".join(parts[2:])[:24] or addr[:6]
            self.chain.kols[addr] = name
            self._save_kols()
            return f"👑 Following <b>{esc(name)}</b> ({len(self.chain.kols)} wallet(s))."
        if a in ("remove", "rm", "del"):
            key = " ".join(parts[1:])
            hit = [w for w, n in self.chain.kols.items() if key in (w, n)]
            for w in hit:
                del self.chain.kols[w]
            self._save_kols()
            return f"Removed {len(hit)} wallet(s)." if hit else "No such wallet. /kol"
        k = self.cfg.kol
        res = self.journal.kol_results()
        lines = [f"👑 <b>KOL copy mode is {'ON' if k.enabled else 'OFF'}</b>",
                 f"Buys within {k.fresh_sec:g}s after {k.min_kols}+ followed wallet(s) buy "
                 f"≥ {k.min_buy_sol:g} SOL; skips if price already rose {k.max_chase_pct:g}%+ "
                 f"or curve > {k.max_progress_pct:g}%; "
                 + ("sells when they sell." if k.sell_with_kol else "uses your normal exits."),
                 "", f"<b>Following {len(self.chain.kols)} wallet(s)</b>"]
        for w, n in self.chain.kols.items():
            r = res.get(w, [])
            stat = (f"{len(r)} copies, avg {sum(r) / len(r):+.0f}%, "
                    f"{sum(x > 0 for x in r) / len(r):.0%} won") if r else "no copies yet"
            lines.append(f"• {esc(n)} <code>{esc(w[:4])}…{esc(w[-4:])}</code>: {stat}")
        lines += ["", "/kol add ADDRESS NAME | /kol remove NAME | /set kolmin 2"]
        btn = [[("👑 Turn ON", "/kol on") if not k.enabled else ("🧊 Turn OFF", "/kol off")]]
        return "\n".join(lines), btn

    def _fast_exit_loop(self):
        """Stop-losses on every on-chain trade of a held coin, not just every scan."""
        while self.running:
            if not self.exit_wake.wait(5):
                continue
            self.exit_wake.clear()
            try:
                self.chain.held = set(self.pf.positions)
                curves = self.chain.fresh_curves()
                if curves:
                    with self.trade_lock:
                        for token in curves:
                            if token in self.pf.positions:
                                self.manage_positions({}, curves=curves, only=token)
            except Exception:
                log.exception("fast exit check failed")
            time.sleep(0.3)                    # busy coins trade many times a second

    def _kol_loop(self):
        while self.running:
            self.kol_wake.wait(5)
            self.kol_wake.clear()
            if not self.cfg.kol.enabled or not self.chain.kols:
                continue
            try:
                with self.trade_lock:
                    self.look_for_kols()
            except Exception as e:
                log.exception("KOL copy failed")
                self.notify(f"⚠️ KOL copy error: {esc(e)}")

    def look_for_kols(self):
        """Copy fresh buys of followed wallets; sell when the copied wallet sells."""
        k, r = self.cfg.kol, self.cfg.risk
        if k.sell_with_kol:
            for token in list(self.pf.positions):
                rec = self.journal.open.get(token) or {}
                if rec.get("kols"):
                    who = self.chain.kol_sold(token, rec["kols"], rec["t_in"])
                    if who:
                        self._sell_now(token, f"KOL {who} sold")
        if self.paused:
            return
        for sig in self.chain.kol_signals(k):
            if not self._can_open():
                return
            token = sig["mint"]
            if token in self.pf.positions or \
                    time.time() - self.pf.last_exit.get(token, 0) < r.cooldown_min * 60:
                continue
            self.pf.last_exit[token] = time.time()      # one look per coin (cooldown)
            who = ", ".join(sig["names"])
            curve = read_curves(self.cfg.execution.rpc_url, [token]).get(token)
            if not curve or curve.complete or curve.price_sol <= 0:
                log.info("skip KOL buy %s: not on the bonding curve", token)
                continue
            if curve.progress > k.max_progress_pct:
                log.info("skip KOL buy %s: curve %.0f%%", token, curve.progress)
                continue
            rise = (curve.price_sol / sig["price"] - 1) * 100 if sig["price"] else 0.0
            if rise > k.max_chase_pct:
                log.info("skip KOL buy %s: price already +%.0f%% since %s bought", token, rise, who)
                continue
            c = self.chain.coins.get(token)
            feats = None
            if c:
                with self.chain.lock:
                    feats = self.learner._feats(c)
            symbol = c.symbol if c else token[:6]
            why = (f"👑 KOL {who} bought {sig['sol']:.2f} SOL | price {rise:+.0f}% since "
                   f"| curve {curve.progress:.0f}%")
            self._buy(token, symbol, curve.price_sol, why, feats=feats, kols=sig["wallets"])

    def _sell_now(self, token: str, reason: str):
        curves = read_curves(self.cfg.execution.rpc_url, [token])
        self.manage_positions(self.last_snaps, force_reason=reason, curves=curves, only=token)

    # ---- learning ----
    def _current_rule(self) -> tuple:
        r = self.cfg.risk
        ex = self.settings.runner_exits or {}
        pick = lambda k, cur: ex.get(k, RUNNER[k] if not self.settings.runner else cur)
        exits = (pick("tp", r.take_profit_pct), pick("sl", r.stop_loss_pct),
                 pick("trail", r.trailing_stop_pct), pick("trailstart", r.trailing_activate_pct),
                 pick("maxhold", r.max_hold_min))
        return rule_from_cfg(self.cfg.runner), exits

    def _apply_learned(self) -> str:
        vals = self.learner.apply_values()
        if not vals:
            return "No suggestion to apply. /learn"
        with self.lock:
            changed = self.settings.apply_learned(vals)
        self.learner.suggestion = None
        log.warning("applied learned runner rule: %s", vals)
        return ("✅ <b>Applied the learned rule.</b>\n"
                f"Buy: {esc(describe_rule(tuple(vals[k] for k in RULE_KEYS if k in vals)))}\n"
                f"Sell: {esc(describe_exits(tuple(vals[k] for k in EXIT_KEYS)))}\n"
                f"Changed: {', '.join(changed) or 'nothing'}")

    def _on_suggestion(self, s: dict):
        if self.cfg.runner.learn_auto:
            self.notify(self.learner.last_report + "\n\n🤖 Auto mode: " + self._apply_learned())
        elif self.tg:
            self.tg.send(self.learner.last_report,
                         [[("✅ Apply", "/learn apply"), ("Keep current", "/learn skip")]])

    def _cmd_learn(self, arg: str):
        a = arg.strip().lower()
        if a == "apply":
            return self._apply_learned()
        if a == "trades":
            return self.journal.report()
        if a == "skip":
            self.learner.suggestion = None
            return "OK, keeping the current runner rule."
        if a in ("auto on", "auto off", "always on", "always off"):
            key = "learnauto" if a.startswith("auto") else "learnalways"
            with self.lock:
                msg = self.settings.set(key, 1 if a.endswith("on") else 0)
            self.wake.set()
            return msg
        if a == "now":
            if self.learner.learning:
                return "Already learning, results soon."
            def job():
                self.learner.learning = True
                try:
                    rule0, ex0 = self._current_rule()
                    self.learner.learn(rule0, ex0)
                    if self.learner.suggestion:
                        self._on_suggestion(self.learner.suggestion)
                    else:
                        self.notify(self.learner.last_report)
                except Exception as e:
                    self.notify(f"⚠️ learning failed: {esc(e)}")
                finally:
                    self.learner.learning = False
            threading.Thread(target=job, daemon=True).start()
            return "📚 Learning from the recorded coins... (can take a minute)"
        rn = self.cfg.runner
        feed_on = self.settings.runner or rn.learn_always
        lines = ["📚 <b>Runner learning</b>",
                 self.learner.status() if feed_on else
                 "⏸ Not recording: turn on /runner (or <code>/learn always on</code>).",
                 f"Auto-apply: <b>{'ON' if rn.learn_auto else 'OFF (asks you)'}</b>",
                 f"Current rule: {esc(describe_rule(rule_from_cfg(rn)))}",
                 self.journal.summary()]
        if self.learner.last_report:
            lines += ["", self.learner.last_report]
        lines += ["", "The bot records every launch with traction and its outcome, then every 6h "
                  "re-tests rules on the newest data it did not learn from. "
                  "Uses ~5 Mbps of internet while the feed is on."]
        buttons = [[("🔁 Learn now", "/learn now"), ("📒 My trades", "/learn trades")],
                   [("🤖 Auto ON" if not rn.learn_auto else "🙋 Ask me first",
                     "/learn auto on" if not rn.learn_auto else "/learn auto off")]]
        if self.learner.suggestion:
            buttons.insert(0, [("✅ Apply suggestion", "/learn apply")])
        return "\n".join(lines), buttons

    def _cmd_resetsettings(self, _):
        with self.lock:
            n = self.settings.reset()
        return f"↩️ Reset {n} setting(s) to the values in config.toml.\n\n" + self.settings.show()

    def _cmd_closeall(self, _):
        if not self.pf.positions:
            return "No open positions."
        self.close_all_requested = True
        self.paused = True
        self.wake.set()
        return f"🧯 Closing {len(self.pf.positions)} position(s) now. Bot paused; /resume to continue."

    # ---- deposits locked in empty token accounts (live mode) ----
    def _cmd_reclaim(self, arg: str):
        if self.cfg.execution.mode != "live":
            return "Only for live mode: paper trades lock no SOL."
        if arg.strip().lower() in ("yes", "now", "on"):
            self.reclaim_all = True
            self.wake.set()
            return "♻️ Closing the empty token accounts. I'll tell you what came back."
        try:
            acc = self.exec.empty_accounts(skip=set(self.pf.positions) | self.reclaim_skip)
        except Exception as e:
            return f"Could not read your wallet's token accounts: {esc(e)}"
        if not acc:
            return "Nothing to get back: your wallet has no empty token accounts."
        return (f"♻️ Your wallet has <b>{len(acc)} empty token account(s)</b> locking "
                f"<b>{sum(a.lamports for a in acc) / 1e9:.4f} SOL</b>.\n"
                "Solana keeps a small deposit for every coin you ever held. Closing the empty "
                "accounts sends it back to your wallet. Coins you still hold are not touched, "
                "nothing is sold.", [[("♻️ Get it back", "/reclaim yes")]])

    def _reclaim_deposits(self):
        """Close emptied token accounts. On its own only coins this bot sold; /reclaim yes = all."""
        ex, now = self.cfg.execution, time.time()
        if ex.mode != "live":
            return
        everything, self.reclaim_all = self.reclaim_all, False
        if not everything:
            if not ex.reclaim_deposits or not self.reclaim_due or now - self.reclaim_at < 600:
                return
            if self.pf.positions and now - self.reclaim_at < 6 * 3600:
                return                          # holding coins: exits come first
        self.reclaim_at = now
        skip = set(self.pf.positions) | self.reclaim_skip
        only = None if everything else {t.token for t in self.pf.trades if t.side == "sell"}
        try:
            acc = self.exec.empty_accounts(only, skip) if everything or only else []
            n, sol, bad = self.exec.reclaim(acc) if acc else (0, 0.0, [])
        except Exception as e:
            log.warning("could not close empty token accounts (will retry): %s", e)
            if everything:
                self.notify(f"⚠️ Could not close the empty accounts: {esc(e)}\nTry /reclaim again later.")
            return
        self.reclaim_due = False
        self.reclaim_skip.update(bad)
        if n:
            with self.lock:
                self.pf.cash_sol += sol
            log.info("closed %d empty token account(s), %.4f SOL of deposits back", n, sol)
        if n >= 5 or everything:
            self.notify(f"♻️ Closed {n} empty token account(s): <b>{sol:.4f} SOL</b> of deposits is "
                        "back in your wallet." if n else "♻️ No empty token accounts to close.")

    def _pos_pnl(self, pos: Position) -> tuple[float, float] | None:
        snap = self.last_snaps.get(pos.token)
        price = (pos.source == gradmode.SOURCE and self.grad.price(pos.token)) or (
            snap.price_native if snap else 0)
        if price <= 0:
            return None
        return pos.amount * price, (price / pos.entry_price - 1) * 100

    def status_text(self) -> str:
        with self.lock:
            s = self.pf.stats()
            positions = list(self.pf.positions.values())
            open_value = 0.0
            for p in positions:
                v = self._pos_pnl(p)
                open_value += v[0] if v else p.cost_sol
            equity = self.pf.cash_sol + open_value
            total = equity - self.start_value
            mode = self.cfg.execution.mode.upper()
            state = "⏸ paused" if self.paused else "▶️ running"
            lines = [
                f"<b>📊 memebot</b> [{mode}] {state}",
                f"Equity: <b>{equity:.4f} SOL</b> ({total:+.4f} since start)",
                f"Cash: {self.pf.cash_sol:.4f} SOL",
                f"Realized: {s['realized_sol']:+.4f} SOL | today {self.pf.realized_today():+.4f}",
                f"Trades closed: {s['closed']} | win rate {s['win_rate']:.0f}%",
                f"Open: {s['open']}/{self.cfg.risk.max_open_positions}",
                *([self.launches.stats()] if self.cfg.scan.use_pumpportal else []),
                *([self.chain.stats(), self.learner.status()]
                  if self.settings.runner or self.cfg.runner.learn_always else []),
                *([self.xfeed.status(), self.calls.status()]
                  if self.cfg.scan.x_mode != "off" else []),
                *([self.grad.status()] if self.settings.grad else []),
                f"Focus: {self.settings.focus_title()} | "
                + (gradmode.PLAN if self.settings.grad else
                   f"TP +{self.cfg.risk.take_profit_pct:g}% SL -{self.cfg.risk.stop_loss_pct:g}%")
                + f" | size {self.cfg.risk.position_size_sol:g} SOL",
            ]
        if positions:
            lines += ["", self.positions_text()]
        return "\n".join(lines)

    def positions_text(self) -> str:
        with self.lock:
            positions = list(self.pf.positions.values())
            if not positions:
                return "No open positions."
            lines = ["<b>Open positions</b>"]
            for p in positions:
                v = self._pos_pnl(p)
                held = (time.time() - p.opened_at) / 60
                if v:
                    icon = "🟢" if v[1] >= 0 else "🔴"
                    lines.append(f"{icon} {_dex_link(p.token, p.symbol)} {v[1]:+.1f}% "
                                 f"({v[0] - p.cost_sol:+.4f} SOL) | peak "
                                 f"{(p.peak_price / p.entry_price - 1) * 100:+.1f}% | {held:.0f}m")
                else:
                    lines.append(f"⚪ {_dex_link(p.token, p.symbol)} no price yet | {held:.0f}m")
            return "\n".join(lines)

    def trades_text(self, n: int = 10) -> str:
        with self.lock:
            trades = self.pf.trades[-n:]
        if not trades:
            return "No trades yet."
        lines = [f"<b>Last {len(trades)} trades</b>"]
        for t in reversed(trades):
            ts = time.strftime("%m-%d %H:%M", time.localtime(t.ts))
            if t.side == "buy":
                lines.append(f"🛒 {ts} BUY {esc(t.symbol)} {t.sol:.3f} SOL")
            else:
                icon = "✅" if t.pnl_sol > 0 else "❌"
                lines.append(f"{icon} {ts} SELL {esc(t.symbol)} {t.pnl_sol:+.4f} SOL "
                             f"<i>{esc(t.reason)}</i>")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self, once: bool = False):
        signal.signal(signal.SIGINT, self._stop)
        signal.signal(signal.SIGTERM, self._stop)
        log.info("mode=%s cash=%.4f SOL open=%d", self.cfg.execution.mode,
                 self.pf.cash_sol, len(self.pf.positions))
        if self.tg and self.tg.start():
            wallet = getattr(self.exec, "pubkey", None)
            wline = (f"\nWallet: <code>{esc(wallet)}</code>\n⚠️ <b>Real money is on.</b> "
                     f"{self.settings.focus_title()}: {self.settings.tested()}" if wallet else "")
            self.notify(f"🚀 <b>memebot started</b> [{self.cfg.execution.mode.upper()}]\n"
                        f"Cash {self.pf.cash_sol:.4f} SOL, {len(self.pf.positions)} open."
                        f"{wline}\n/help")
        threading.Thread(target=self._kol_loop, daemon=True).start()
        threading.Thread(target=self._fast_exit_loop, daemon=True).start()
        while self.running:
            t0 = time.time()
            try:
                self.tick()
            except Exception as e:
                log.exception("tick failed")
                self.notify(f"⚠️ tick error: {esc(e)}")
            with self.lock:
                self.pf.save(self.cfg.execution.state_file)
            if once:
                break
            self.wake.wait(max(1, self.cfg.scan.interval_sec - (time.time() - t0)))
            self.wake.clear()
        with self.lock:
            self.pf.save(self.cfg.execution.state_file)
        log.info("stopped. %s", self.pf.stats())
        if self.tg:
            self.notify("🛑 <b>memebot stopped</b>\n" + self.status_text())
            self.tg.stop()
        self.xfeed.stop()
        self.calls.stop()
        self.chain.stop()
        self.learner.stop()
        self.grad.stop()

    def _stop(self, *_):
        log.info("shutdown requested (open positions are kept and resumed next run)")
        self.running = False
        self.wake.set()
        self.kol_wake.set()
        self.exit_wake.set()

    def tick(self):
        self.chain.held = set(self.pf.positions)
        candidates, launch_mints, x_mints = [], [], []
        sc = self.cfg.scan
        self.xbuzz.window, self.xbuzz.min_followers = sc.x_window_min * 60, sc.x_min_followers
        self.calls.window = sc.x_window_min * 60
        if sc.x_mode != "off":
            self.xfeed.start()
            self.calls.start()
            x_mints = list(dict.fromkeys(self.xbuzz.mentioned_mints()[:50]
                                         + self.calls.called_mints()[:40]
                                         + self.calls.trending_mints()[:30]))
        if self.cfg.scan.use_pumpportal:
            self.launches.start()
        else:
            self.launches.stop()
        runner, grad = self.settings.runner, self.settings.grad
        self.grad.run(grad)
        if runner or self.cfg.runner.learn_always or self.cfg.kol.enabled:
            self.chain.start()
            self.learner.start()
        else:
            self.chain.stop()
            self.learner.stop()
        momentum = runner and self.cfg.runner.momentum
        if not self.close_all_requested and (momentum or not (runner or grad)):
            if self.cfg.scan.use_pumpportal and not runner:
                launch_mints = self.launches.to_check()
            candidates = self.dex.discover_tokens()
            if self.gecko:
                candidates += self.gecko.tokens()
            candidates = list(dict.fromkeys(x_mints + launch_mints + candidates))  # X, launches first
        watch = list(dict.fromkeys(list(self.pf.positions) + candidates))
        snaps = self.dex.best_pairs(watch)
        if launch_mints:
            self.launches.update(launch_mints, snaps)
        self.last_snaps = snaps
        curves = self._position_curves(snaps)
        force = self.close_all_requested
        self.close_all_requested = False
        with self.trade_lock:
            self.manage_positions(snaps, force_reason="manual /closeall" if force else None,
                                  curves=curves)
            if not force:
                if runner:
                    self.look_for_runners()
                    if momentum and candidates:
                        self.look_for_entries(candidates, snaps, scan=preset_scan(self.cfg, "momentum"),
                                              exits=momentum_exits(self.cfg), source="momentum")
                elif not grad:                     # graduation mode buys from its own thread
                    self.look_for_entries(candidates, snaps)
            self._reclaim_deposits()
        s = self.pf.stats()
        log.info("cash %.4f SOL | open %d | closed %d | win %.0f%% | realized %+.4f SOL",
                 self.pf.cash_sol, s["open"], s["closed"], s["win_rate"], s["realized_sol"])
        every = self.cfg.telegram.summary_min
        if self.tg and every > 0 and time.time() - self.last_summary >= every * 60:
            self.last_summary = time.time()
            self.notify(self.status_text())

    def _position_curves(self, snaps: dict[str, PairSnapshot]) -> dict:
        """Live bonding-curve state for held coins that are still on pump.fun's curve."""
        keys = {**self.launches.curve_keys(), **self.chain.curve_keys()}
        held = [t for t in self.pf.positions
                if (snaps.get(t) and snaps[t].dex == "pumpfun") or t in keys]
        if not held:
            return {}
        return read_curves(self.cfg.execution.rpc_url, held, keys)

    def manage_positions(self, snaps: dict[str, PairSnapshot], force_reason: str | None = None,
                         curves: dict | None = None, only: str | None = None):
        curves = curves or {}
        for token, pos in list(self.pf.positions.items()):
            if only and token != only:
                continue
            snap = snaps.get(token)
            curve = curves.get(token)
            graduated = pos.source == gradmode.SOURCE
            chain_price = self.grad.price(token) if graduated else None
            if chain_price and not force_reason:
                continue                            # graduation mode watches it twice a second
            if chain_price:
                price = chain_price
            elif curve and not curve.complete and curve.price_sol > 0:
                price = curve.price_sol             # exact, real-time on-chain price
            elif snap and snap.price_native > 0:
                price = snap.price_native
            else:
                log.warning("%s: no price this tick", pos.symbol)
                if not force_reason:
                    continue
                price = pos.entry_price
            pos.peak_price = max(pos.peak_price, price)
            exit_at = self.cfg.risk.exit_bonding_progress_pct
            if force_reason:
                sell, reason = True, force_reason
            else:
                risk = (dataclasses.replace(self.cfg.risk, **pos.exits)
                        if pos.exits else self.cfg.risk)
                d = exit_signal(pos.entry_price, pos.peak_price, price, pos.opened_at, risk)
                sell, reason = d.sell, d.reason
                if not sell and curve and exit_at < 100 and curve.progress >= exit_at:
                    pnl = (price / pos.entry_price - 1) * 100
                    sell, reason = True, (f"bonding curve {curve.progress:.0f}%: out before "
                                          f"graduation ({pnl:+.1f}%)")
            if not sell:
                continue
            fill = self.exec.sell(token, pos.amount, pos.raw_amount, price,
                                  *([self._grad_fee(price)] if graduated else []))
            if not fill.ok and fill.error == "no token balance":
                with self.lock:
                    self.pf.positions.pop(token, None)
                self.journal.forget(token)
                log.warning("%s not in wallet - removed from tracking", pos.symbol)
                self.notify(f"🗑 {_dex_link(token, pos.symbol)} is not in your wallet, so the bot "
                            "stopped tracking it. If you do hold it, sell it in Phantom.")
                continue
            if not fill.ok:
                log.error("SELL %s failed: %s", pos.symbol, fill.error)
                self.notify(f"⚠️ SELL {_dex_link(token, pos.symbol)} failed: {esc(fill.error)}")
                continue
            with self.lock:
                pnl_sol = self.pf.close(token, fill.sol, fill.price, reason, fill.sig)
                self.reclaim_due = True
            try:
                self.journal.closed(token, price, fill.price, fill.sol, reason)
            except Exception as e:
                log.warning("trade journal: %s", e)
            pct = pnl_sol / pos.cost_sol * 100 if pos.cost_sol else 0
            held = (time.time() - pos.opened_at) / 60
            log.info("SELL %-10s %s -> %.4f SOL (%+.4f) %s",
                     pos.symbol, reason, fill.sol, pnl_sol, fill.sig)
            icon = "✅" if pnl_sol > 0 else "❌"
            self.notify(
                f"{icon} <b>SELL {_dex_link(token, pos.symbol)}</b>  {pct:+.1f}%\n"
                f"{pos.cost_sol:.4f} → {fill.sol:.4f} SOL (<b>{pnl_sol:+.4f}</b>) in {held:.0f}m\n"
                f"Reason: {esc(reason)}\n"
                f"Realized today: {self.pf.realized_today():+.4f} SOL" + self._sig_line(fill.sig))

    def look_for_entries(self, candidates: list[str], snaps: dict[str, PairSnapshot],
                         scan=None, exits: dict | None = None, source: str = ""):
        """scan / exits / source: used by runner mode's momentum add-on (own filters + exits)."""
        r = self.cfg.risk
        if self.paused:
            return
        if self.pf.realized_today() <= -r.daily_loss_limit_sol:
            log.warning("daily loss limit hit (%.4f SOL) - no new entries",
                        self.pf.realized_today())
            if self.loss_limit_notified != date.today():
                self.loss_limit_notified = date.today()
                self.notify(f"🧊 Daily loss limit hit ({self.pf.realized_today():+.4f} SOL). "
                            "No new entries until tomorrow.")
            return
        for token in candidates:
            if len(self.pf.positions) >= r.max_open_positions:
                return
            if self.pf.cash_sol < r.position_size_sol:
                log.info("not enough cash for a new position")
                return
            if token in self.pf.positions:
                continue
            if time.time() - self.pf.last_exit.get(token, 0) < r.cooldown_min * 60:
                continue
            snap = snaps.get(token)
            if not snap:
                continue
            xmode = self.cfg.scan.x_mode
            base = scan or self.cfg.scan
            relaxed = dataclasses.replace(   # for coins buzzing in boost mode
                base, min_buys_m5=base.min_buys_m5 // 2,
                min_volume_h1_usd=base.min_volume_h1_usd / 2,
                min_volume_m5_usd=base.min_volume_m5_usd / 2,
                min_buy_sell_ratio_m5=min(base.min_buy_sell_ratio_m5, 1.0),
                min_price_change_m5=min(base.min_price_change_m5, 0.0))
            buzz, call_score, call_txt, smart_txt = None, 0.0, "", ""
            if xmode != "off":
                buzz = self.xbuzz.buzz(token, snap.symbol, snap.name)
                call_score, call_txt = self.calls.score(token)
            social = (buzz.score if buzz else 0.0) + call_score
            hot = social >= base.x_min_buzz
            ok, why = entry_signal(snap, relaxed if (xmode == "boost" and hot) else base)
            # pump.fun smart money: only asked for coins that pass (or nearly pass)
            if xmode != "off" and self.calls.configured and (
                    ok or (xmode == "boost" and entry_signal(snap, relaxed)[0])):
                s_score, smart_txt, dumping = self.calls.smart_money(token)
                if dumping:
                    log.info("skip %s: pump.fun top traders are selling", snap.symbol)
                    self.pf.last_exit[token] = time.time()
                    continue
                if s_score:
                    social += s_score
                    hot = social >= base.x_min_buzz
                    ok, why = entry_signal(snap, relaxed if (xmode == "boost" and hot) else base)
            if xmode == "only" and not hot:
                log.debug("skip %s: no social buzz", snap.symbol)
                continue
            if ok and hot:
                parts = [p for p in ((buzz.summary() if buzz else ""), call_txt, smart_txt) if p]
                why += f" | 🐦 {' | '.join(parts)} (buzz {social:.1f})"
            if not ok:
                log.debug("skip %s: %s", snap.symbol, why)
                continue
            sc = base
            price = snap.price_native
            if snap.dex == "pumpfun" and (sc.max_bonding_progress_pct < 100
                                          or sc.min_bonding_progress_pct > 0
                                          or sc.use_pumpportal):
                c = read_curves(self.cfg.execution.rpc_url, [token],
                                self.launches.curve_keys()).get(token)
                if not c or c.complete or c.price_sol <= 0:
                    log.debug("skip %s: no live bonding curve", snap.symbol)
                    continue
                if not (sc.min_bonding_progress_pct <= c.progress <= sc.max_bonding_progress_pct):
                    log.debug("skip %s: bonding curve %.0f%%", snap.symbol, c.progress)
                    continue
                # chart data lags; if it shows a much higher price than the chain,
                # the pump already dumped
                if snap.price_native > c.price_sol * 1.25:
                    log.info("skip %s: already dumped (chart %.2e vs chain %.2e SOL)",
                             snap.symbol, snap.price_native, c.price_sol)
                    self.pf.last_exit[token] = time.time()      # cooldown: don't re-check
                    continue
                price = c.price_sol
                why += f" | curve {c.progress:.0f}%"
            if source == "momentum":
                why = "📈 momentum: " + why
            self._buy(token, snap.symbol, price, why, exits=exits, source=source, moved=snap.dex != "pumpfun")

    def _can_open(self) -> bool:
        r = self.cfg.risk
        if self.paused or len(self.pf.positions) >= r.max_open_positions:
            return False
        if self.pf.realized_today() <= -r.daily_loss_limit_sol:
            if self.loss_limit_notified != date.today():
                self.loss_limit_notified = date.today()
                self.notify(f"🧊 Daily loss limit hit ({self.pf.realized_today():+.4f} SOL). "
                            "No new entries until tomorrow.")
            return False
        return self.pf.cash_sol >= r.position_size_sol

    def look_for_runners(self):
        """Runner mode: buy fresh launches whose on-chain stats match the runner pattern."""
        r, sc = self.cfg.risk, self.cfg.scan
        if self.chain.warming_up():
            return
        for c, why in self.chain.matches(self.cfg.runner):
            if not self._can_open():
                return
            token = c.mint
            if token in self.pf.positions or \
                    time.time() - self.pf.last_exit.get(token, 0) < r.cooldown_min * 60:
                continue
            curve = read_curves(self.cfg.execution.rpc_url, [token], {token: c.curve}).get(token)
            self.pf.last_exit[token] = time.time()     # one look per coin (cooldown)
            if not curve or curve.complete or curve.price_sol <= 0:
                continue
            if curve.progress > sc.max_bonding_progress_pct:
                log.info("skip runner %s: curve already %.0f%%", c.symbol, curve.progress)
                continue
            with self.chain.lock:
                feats = self.learner._feats(c)          # the coin's stats now, for the journal
            self._buy(token, c.symbol, curve.price_sol, f"{why} | curve {curve.progress:.0f}%",
                      feats=feats)

    def _buy(self, token: str, symbol: str, price: float, why: str,
             feats: list | None = None, kols: list | None = None,
             exits: dict | None = None, source: str = "", moved: bool = False) -> bool:
        r = dataclasses.replace(self.cfg.risk, **exits) if exits else self.cfg.risk
        grad = source == gradmode.SOURCE      # no time for RugCheck, and pump.fun made the pool itself
        safe, sreason = (True, gradmode.SAFE) if grad else self.safety.is_safe(token)
        if safe and moved:                    # it trades on an exchange pool: who bought it before?
            safe, who = self.safety.crowd(token)
            sreason = who if not safe else f"{sreason}, {who}" if who else sreason
        if not safe:
            log.info("unsafe %s: %s", symbol, sreason)
            self.pf.last_exit[token] = time.time()          # cooldown: don't re-check
            if self.cfg.telegram.notify_rejections:
                self.notify(f"🚫 Skipped {_dex_link(token, symbol)}: {esc(sreason)}")
            return False
        fill = self.exec.buy(token, r.position_size_sol, price, *([self._grad_fee(price)] if grad else []))
        if not fill.ok:
            log.error("BUY %s failed: %s", symbol, fill.error)
            self.notify(f"⚠️ BUY {_dex_link(token, symbol)} failed: {esc(fill.error)}")
            return False
        with self.lock:
            self.pf.open(Position(
                token=token, symbol=symbol, entry_price=fill.price,
                amount=fill.tokens, cost_sol=fill.sol, opened_at=time.time(),
                peak_price=fill.price, raw_amount=fill.raw_tokens,
                exits=dict(exits or {}),
                source=source or ("kol" if kols else "runner" if feats is not None else "")),
                sig=fill.sig, reason=why)
        self.chain.held = set(self.pf.positions)            # fast stop-loss from live trades
        if feats is not None or kols or source:             # runner / KOL / momentum: learn from it
            try:
                self.journal.opened(token, symbol, price, fill.price, fill.sol,
                                    self.cfg.execution.mode == "live", feats, FEATS, why, kols,
                                    source=source)
            except Exception as e:
                log.warning("trade journal: %s", e)
        log.info("BUY  %-10s %.4f SOL @ %.3e | %s | %s | %s",
                 symbol, fill.sol, fill.price, why, sreason, token)
        text = (f"🛒 <b>BUY {_dex_link(token, symbol)}</b>  {fill.sol:.4f} SOL\n"
                f"{esc(why)}\n{'Safety' if grad else 'RugCheck'}: {esc(sreason)}\n"
                + (gradmode.PLAN.capitalize() if grad else
                   f"TP +{r.take_profit_pct:.0f}% | SL -{r.stop_loss_pct:.0f}%")
                + f" | cash left {self.pf.cash_sol:.4f} SOL" + self._sig_line(fill.sig))
        try:                                                  # thesis + copy-ready post, same message
            from .thesis import build
            private, post = build(symbol, token, why, sreason, r,
                                  source or ("kol" if kols else "runner" if feats is not None else ""),
                                  self.cfg.execution.mode)
            text += "\n\n" + private
            if post:
                text += f"\n\n📋 <b>Copy to post yourself</b> (tap to copy):\n<code>{esc(post)}</code>"
        except Exception as e:
            log.warning("thesis: %s", e)
        self.notify(text)
        return True

    @staticmethod
    def _grad_fee(price: float) -> float:
        """What one side of a swap on a graduated coin costs (PumpSwap's fee + slippage); paper trades."""
        return gradcalls.fee(price * 1e9) + gradcalls.EXTRA

    @staticmethod
    def _sig_line(sig: str) -> str:
        if not sig or sig == "paper":
            return ""
        return f'\n<a href="https://solscan.io/tx/{esc(sig)}">tx</a>'
