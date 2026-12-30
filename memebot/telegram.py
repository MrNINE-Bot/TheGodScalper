"""Telegram alerts + remote control via the Bot API (no extra dependencies).

Sending happens on a background thread so a slow Telegram API never delays
trading. Commands are accepted ONLY from the configured chat id.
"""
from __future__ import annotations

import html
import logging
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"

MENU = [  # shown in Telegram's "/" menu
    ("status", "Balance, PnL, open positions"),
    ("positions", "Open positions with live PnL"),
    ("trades", "Last 10 trades"),
    ("focus", "Choose which coins to trade"),
    ("degen", "🔥 Degen mode on/off"),
    ("runner", "🏃 Runner mode on/off"),
    ("grad", "🎓 Graduation mode on/off and its score"),
    ("learn", "📚 Runner learning"),
    ("kol", "👑 Copy KOL wallets"),
    ("xtrend", "🐦 What's hot on X"),
    ("filters", "Show coin filters"),
    ("settings", "Show TP, SL, size and filters"),
    ("set", "Change a setting, e.g. /set tp 80"),
    ("pause", "Stop opening new positions"),
    ("resume", "Allow new positions again"),
    ("closeall", "Sell everything now"),
    ("reclaim", "♻️ Get back SOL locked in empty accounts"),
    ("resetsettings", "Undo Telegram setting changes"),
    ("help", "All commands"),
]

HELP = (
    "<b>memebot commands</b>\n"
    "/status - balance, PnL, open positions\n"
    "/positions - open positions with live PnL\n"
    "/trades - last 10 trades\n"
    "/pause - stop opening new positions\n"
    "/resume - allow new positions again\n"
    "/closeall - sell every open position now\n"
    "/reclaim - ♻️ get back SOL deposits locked in empty token accounts\n"
    "/focus - choose which coins to trade (buttons)\n"
    "/degen on|off - 🔥 snipe new launches, quick flips\n"
    "/runner on|off - 🏃 buy launches that look like past runners\n"
    "/grad on|off - 🎓 buy coins right after they graduate, sell within 4 minutes\n"
    "/learn - 📚 what runner mode learned (now | trades | apply | auto on|off)\n"
    "/kol - 👑 copy wallets you follow (on | off | add ADDRESS NAME | remove NAME)\n"
    "/xtrend - 🐦 coins and words trending on X\n"
    "/filters - show coin filters\n"
    "/settings - show TP, SL, size and filters\n"
    "/set NAME VALUE - change one, e.g. /set tp 80\n"
    "/resetsettings - undo Telegram changes\n"
    "/help - this message"
)


def esc(s) -> str:
    return html.escape(str(s))


def plain(text: str) -> str:
    """A message for the console: without tags, links written out."""
    text = re.sub(r'<a href="([^"]*)">(.*?)</a>', r"\2: \1", text)
    return html.unescape(re.sub(r"</?(?:b|i|code|pre)>", "", text))


def any_window():
    """Printing never fails: a window or file that can't show an emoji gets a "?" instead."""
    for out in (sys.stdout, sys.stderr):
        if hasattr(out, "reconfigure"):
            out.reconfigure(errors="replace")


def swap_link(give: str, get: str) -> str:
    """Links that open the swap of one coin (its address) into another on jup.ag, in the browser or in the Phantom app.
    The address matters: by name, jup.ag also finds fake coins."""
    url = f"https://jup.ag/swap?sell={give}&buy={get}"
    app = f"https://phantom.com/ul/browse/{quote(url, safe='')}?ref={quote('https://jup.ag', safe='')}"
    return f'<a href="{esc(url)}">swap</a> or <a href="{esc(app)}">in the Phantom app</a>'


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split long messages at blank lines / line ends so no HTML tag is cut in half."""
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut <= 0:
            cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    return chunks


class Telegram:
    def __init__(self, token: str, chat_id: str | None, session: requests.Session | None = None,
                 claim_file: str | None = None):
        self.token = token
        self.claim_file = claim_file
        if not chat_id and claim_file and Path(claim_file).exists():
            chat_id = Path(claim_file).read_text().strip()
        # No chat id yet: the first chat that sends /start becomes the owner.
        self.chat_id = str(chat_id) if chat_id else None
        self.s = session or requests.Session()
        self.outbox: queue.Queue[tuple | None] = queue.Queue()
        self.handlers: dict[str, Callable[[str], str | None]] = {}
        self.offset = 0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.help = HELP           # other bots (dipcaller) swap in their own help + menu
        self.menu = MENU
        self.name = "memebot"
        self.on_message: Callable[[str], str | None] | None = None      # for messages that aren't commands

    # ---- low level ----
    def _call(self, method: str, http_timeout: float = 15, **params):
        try:
            r = self.s.post(API.format(token=self.token, method=method),
                            json=params, timeout=http_timeout)
        except Exception as e:  # never leak the token into logs
            raise RuntimeError(str(e).replace(self.token, "<token>")) from None
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("description", f"HTTP {r.status_code}"))
        return data["result"]

    def send_now(self, text: str, buttons: list | None = None):
        """buttons: rows of (label, command) shown under the message."""
        chunks = split_message(text)
        for n, chunk in enumerate(chunks):
            params = dict(chat_id=self.chat_id, text=chunk, parse_mode="HTML",
                          disable_web_page_preview=True)
            if buttons and n == len(chunks) - 1:
                params["reply_markup"] = {"inline_keyboard": [
                    [{"text": label, "callback_data": data[:64]} for label, data in row]
                    for row in buttons]}
            self._call("sendMessage", **params)

    # ---- public ----
    def send(self, text: str, buttons: list | None = None):
        """Queue a message (non-blocking). Dropped until an owner is linked."""
        if self.chat_id:
            self.outbox.put((text, buttons))

    def command(self, name: str):
        def deco(fn):
            self.handlers[name] = fn
            return fn
        return deco

    def start(self):
        try:
            me = self._call("getMe")
            try:
                self._call("setMyCommands",
                           commands=[{"command": c, "description": d} for c, d in self.menu])
            except Exception as e:
                log.debug("setMyCommands failed: %s", e)
            log.info("telegram connected as @%s", me.get("username"))
            # skip commands sent while offline (unless we still need a /start claim)
            pending = self._call("getUpdates", offset=-1, timeout=0) if self.chat_id else []
            if pending:
                self.offset = pending[-1]["update_id"] + 1
        except Exception as e:
            log.error("telegram disabled: %s", e)
            return False
        for target in (self._send_loop, self._poll_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return True

    def stop(self, flush_timeout: float = 5):
        self.outbox.put(None)
        self._stop.set()
        for t in self._threads[:1]:   # wait for the sender to flush
            t.join(flush_timeout)

    # ---- threads ----
    def _send_loop(self):
        while True:
            msg = self.outbox.get()
            if msg is None:
                return
            for attempt in range(3):
                try:
                    self.send_now(*msg)
                    break
                except Exception as e:
                    log.warning("telegram send failed (%s), retry %d", e, attempt + 1)
                    time.sleep(2 * (attempt + 1))

    def _poll_loop(self):
        while not self._stop.is_set():
            try:
                updates = self._call("getUpdates", http_timeout=35, timeout=25,
                                     offset=self.offset, allowed_updates=["message", "callback_query"])
            except Exception as e:
                log.debug("telegram poll error: %s", e)
                time.sleep(5)
                continue
            for u in updates:
                self.offset = u["update_id"] + 1
                self.handle_update(u)

    def handle_update(self, u: dict):
        cq = u.get("callback_query")
        if cq:   # a button was tapped
            chat = str(((cq.get("message") or {}).get("chat") or {}).get("id"))
            try:
                self._call("answerCallbackQuery", callback_query_id=cq.get("id"))
            except Exception:
                pass
            if self.chat_id and chat == self.chat_id and str(cq.get("data", "")).startswith("/"):
                self._dispatch(cq["data"])
            return
        msg = u.get("message") or {}
        sender = str((msg.get("chat") or {}).get("id"))
        if self.chat_id is None and (msg.get("text") or "").startswith("/start"):
            self.chat_id = sender
            if self.claim_file:
                Path(self.claim_file).write_text(sender)
            log.info("telegram owner linked: chat %s", sender)
            self.send("🔗 <b>Linked!</b> This chat now controls " + self.name + ". "
                      "Other chats are ignored.\n\n" + self.help)
            return
        if sender != self.chat_id:
            return  # ignore strangers
        text = (msg.get("text") or msg.get("caption") or "").strip()
        if text.startswith("/"):
            self._dispatch(text)
        elif self.on_message:
            links = [e["url"] for e in (msg.get("entities") or msg.get("caption_entities") or []) if e.get("url")]
            self._reply("message", self.on_message, "\n".join([text, *links]))

    def _dispatch(self, text: str):
        cmd, _, arg = text[1:].partition(" ")
        cmd = cmd.split("@")[0].lower()   # handle /status@MyBot
        self._reply("/" + cmd, self.handlers.get(cmd, lambda a: self.help), arg)

    def _reply(self, what: str, fn: Callable, arg: str):
        try:
            reply = fn(arg)
        except Exception as e:
            log.exception("%s failed", what)
            reply = f"⚠️ {esc(what)} failed: {esc(e)}"
        if isinstance(reply, tuple):     # (text, buttons)
            self.send(*reply)
        elif reply:
            self.send(reply)


def discover_chat_id(token: str) -> None:
    """Print chat ids of anyone who messaged the bot (setup helper)."""
    s = requests.Session()
    r = s.get(API.format(token=token, method="getUpdates"), timeout=15).json()
    if not r.get("ok"):
        print("Telegram error:", r.get("description"))
        return
    chats = {}
    for u in r["result"]:
        c = (u.get("message") or {}).get("chat")
        if c:
            chats[c["id"]] = c.get("username") or c.get("title") or c.get("first_name")
    if not chats:
        print("No messages yet. Open your bot in Telegram, send it /start, then rerun.")
    for cid, name in chats.items():
        print(f"chat id {cid}  ({name})  ->  export MEMEBOT_TELEGRAM_CHAT_ID={cid}")
