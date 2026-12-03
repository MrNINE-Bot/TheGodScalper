"""What's viral on X, from the J7Tracker feed (https://docs.j7tracker.io).

J7Tracker streams posts from the X accounts it tracks (KOLs, influencers,
news, ...) over Socket.IO, with any contract addresses it detected. We turn
that into a "buzz" score per coin:

* direct mentions: a post that contains the coin's contract address
* narrative matches: a coin whose ticker/name is a word many big accounts are
  posting about right now (e.g. a coin launched about a viral tweet)

Auth: a 30-day refresh token (cookie `__Host-j7_rt` from a J7Tracker login),
exchanged for 12-hour JWTs. The refresh token ROTATES on every refresh, so the
newest one is always written back to `token_file`. Reusing an old one ends the
session (J7 treats it as stolen).
"""
from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import requests

log = logging.getLogger(__name__)

REFRESH_URL = "https://core.j7tracker.io/api/auth/refresh"
FEED_HOSTS = ["https://nyc.j7tracker.io", "https://dfw.j7tracker.io"]
JWT_LIFETIME = 12 * 3600
REFRESH_EVERY = 6 * 3600

SOL_ADDR = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
WORD = re.compile(r"\$?[A-Za-z][A-Za-z0-9]{2,19}")
STOP = set("""
the and for you your are was were this that with from have has had not but all any can
will just what when who how why out get got now new one two its it's they them their our
his her she him our we us me my mine our ours more most very much many some such than then
there here about into over under after before again also only even still back down off
today day days week year time good great best big lot lots really thing things make made
need want like love know think see look going gonna dont don't cant can't im i'm ive i've
http https www com amp via thread replies reply rt lol lmao wtf yes yeah okay ok
crypto coin coins token tokens memecoin memecoins solana sol eth btc bitcoin ethereum
pump pumpfun dex chart market price buy sell buying selling bought sold hold holding
launch launched live link ca contract address follow follower followers people world
""".split())


@dataclass
class Mention:
    at: float
    handle: str
    followers: int
    verified: bool
    url: str


@dataclass
class Buzz:
    score: float = 0.0
    mentions: list[Mention] = field(default_factory=list)
    narrative: str | None = None     # matched trending word

    def summary(self, n: int = 2) -> str:
        if self.mentions:
            top = sorted(self.mentions, key=lambda m: m.followers, reverse=True)
            names = ", ".join(f"@{m.handle} ({_k(m.followers)})" for m in top[:n])
            more = f" +{len(top) - n} more" if len(top) > n else ""
            return f"X: {names}{more}"
        if self.narrative:
            return f"X narrative: '{self.narrative}'"
        return ""


def _k(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def _weight(followers: int, verified: bool) -> float:
    # 10k followers = 1.0, 100k = 2.0, 1M = 3.0 ... (+0.5 if verified)
    return max(0.25, math.log10(max(followers, 1)) - 3) + (0.5 if verified else 0)


class XBuzz:
    """Thread-safe store of recent X mentions + trending words."""

    def __init__(self, window_min: float = 30, min_followers: int = 10_000):
        self.window = window_min * 60
        self.min_followers = min_followers
        self.lock = threading.Lock()
        self.by_mint: dict[str, list[Mention]] = defaultdict(list)
        self.words: dict[str, dict[str, float]] = defaultdict(dict)   # word -> handle -> time
        self.seen_ids: dict[str, float] = {}
        self.post_author: dict[str, Mention] = {}   # post id -> who posted it
        self.posts_total = 0

    # ---- ingest ----
    def add_post(self, post: dict, now: float | None = None):
        now = now or time.time()
        pid = str(post.get("id") or "")
        author = post.get("author") or {}
        handle = str(author.get("handle") or "?")
        followers = int(author.get("followersCount") or 0)
        verified = bool(author.get("verified"))
        url = str(post.get("tweetUrl") or "")
        texts = [str(post.get("text") or "")]
        for k in ("quotedTweet", "replyTo", "retweetedQuote"):
            q = post.get(k)
            if isinstance(q, dict) and q.get("text"):
                texts.append(str(q["text"]))
        mints = set()
        for k in ("contractAddress",):
            if post.get(k):
                mints.add(str(post[k]))
        for extra in post.get("extraContractAddresses") or []:
            mints.add(str(extra))
        for t in texts:
            mints.update(m for m in SOL_ADDR.findall(t) if not m.isdigit())
        with self.lock:
            new_post = pid not in self.seen_ids
            self.seen_ids[pid] = now
            self.post_author[pid] = Mention(now, handle, followers, verified, url)
            if new_post:
                self.posts_total += 1
            for m in mints:
                self._mention(m, Mention(now, handle, followers, verified, url))
            for lst in self.by_mint.values():   # upgrade token_meta placeholders
                lst[:] = [Mention(x.at, handle, followers, verified, url)
                          if x.handle == f"post:{pid}" else x for x in lst]
            if new_post and followers >= self.min_followers:
                for w in {w.lstrip("$").lower() for w in WORD.findall(texts[0])}:
                    if w not in STOP and not w.isdigit():
                        self.words[w][handle] = now

    def add_token_meta(self, ev: dict, now: float | None = None):
        mint = ((ev or {}).get("tokenMeta") or {}).get("mint") or (ev or {}).get("mint")
        if not mint:
            return
        now = now or time.time()
        with self.lock:
            parent = self.post_author.get(str(ev.get("id") or ""))
            if parent:
                self._mention(str(mint), Mention(now, parent.handle, parent.followers,
                                                 parent.verified, parent.url))
            else:   # token info arrived before its post: count it anonymously for now
                self._mention(str(mint), Mention(now, f"post:{ev.get('id')}", 0, False, ""))

    def _mention(self, mint: str, m: Mention):
        lst = self.by_mint[mint]
        if not any(x.handle == m.handle and x.url == m.url for x in lst):
            lst.append(m)

    def _prune(self, now: float):
        cutoff = now - self.window
        for mint in list(self.by_mint):
            self.by_mint[mint] = [m for m in self.by_mint[mint] if m.at >= cutoff]
            if not self.by_mint[mint]:
                del self.by_mint[mint]
        for w in list(self.words):
            self.words[w] = {h: t for h, t in self.words[w].items() if t >= cutoff}
            if not self.words[w]:
                del self.words[w]
        self.seen_ids = {k: t for k, t in self.seen_ids.items() if t >= cutoff}
        self.post_author = {k: m for k, m in self.post_author.items() if m.at >= cutoff}

    # ---- queries ----
    def mentioned_mints(self, now: float | None = None) -> list[str]:
        """Coins posted on X recently, most-buzzed first."""
        now = now or time.time()
        with self.lock:
            self._prune(now)
            return sorted(self.by_mint, key=lambda m: -self._score(self.by_mint[m]))

    def _score(self, mentions: list[Mention]) -> float:
        best: dict[str, float] = {}
        for m in mentions:               # one vote per account
            best[m.handle] = max(best.get(m.handle, 0), _weight(m.followers, m.verified))
        return sum(best.values())

    def buzz(self, mint: str, symbol: str = "", name: str = "",
             now: float | None = None) -> Buzz:
        now = now or time.time()
        with self.lock:
            self._prune(now)
            mentions = list(self.by_mint.get(mint, []))
            b = Buzz(self._score(mentions), mentions)
            # narrative: ticker or a name word is something big accounts post about
            cands = {symbol.lower().lstrip("$")} | {w.lower() for w in WORD.findall(name or "")}
            best_word, best_n = None, 0
            for w in cands:
                if len(w) >= 3 and w not in STOP and len(self.words.get(w, {})) > best_n:
                    best_word, best_n = w, len(self.words[w])
            if best_word:
                b.narrative = best_word
                b.score += 0.75 * best_n
            return b

    def trending_words(self, n: int = 10) -> list[tuple[str, int]]:
        with self.lock:
            self._prune(time.time())
            return sorted(((w, len(h)) for w, h in self.words.items() if len(h) >= 2),
                          key=lambda x: -x[1])[:n]


# ---------------------------------------------------------------------------
# Auth + Socket.IO connection
# ---------------------------------------------------------------------------
class J7Auth:
    def __init__(self, token_file: str | Path):
        self.file = Path(token_file)
        self.jwt: str | None = None
        self.jwt_at = 0.0
        self.s = requests.Session()
        if not self.file.exists() and os.getenv("MEMEBOT_J7_REFRESH_TOKEN"):
            # first run: copy the env value to the file, which then becomes the source
            self._save(os.environ["MEMEBOT_J7_REFRESH_TOKEN"].strip())

    @property
    def configured(self) -> bool:
        return self.file.exists() and bool(self.file.read_text().strip())

    def _save(self, token: str):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(token)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.file)

    def token(self, force: bool = False) -> str:
        if self.jwt and not force and time.time() - self.jwt_at < REFRESH_EVERY:
            return self.jwt
        rt = self.file.read_text().strip()
        r = self.s.post(REFRESH_URL, headers={"Origin": "https://j7tracker.io", "X-J7-Auth": "1"},
                        cookies={"__Host-j7_rt": rt}, timeout=15)
        new_rt = r.cookies.get("__Host-j7_rt")
        if new_rt:                       # rotate BEFORE anything else can fail
            self._save(new_rt)
        if r.status_code == 401:
            reason = (r.json() if r.headers.get("content-type", "").startswith("application/json")
                      else {}).get("reason", "unauthorized")
            raise PermissionError(f"J7Tracker login expired ({reason}). Get a new token.")
        r.raise_for_status()
        data = r.json()
        if not data.get("success") or not data.get("token"):
            raise RuntimeError(f"J7Tracker refresh failed: {data}")
        self.jwt, self.jwt_at = data["token"], time.time()
        log.info("j7tracker: logged in as %s", data.get("username", "?"))
        return self.jwt


class J7Feed:
    """Background Socket.IO client feeding XBuzz."""

    def __init__(self, buzz: XBuzz, token_file: str | Path):
        self.buzz = buzz
        self.auth = J7Auth(token_file)
        self.connected = False
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sio = None

    @property
    def configured(self) -> bool:
        return self.auth.configured

    def start(self):
        if not self.configured or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            self._sio and self._sio.disconnect()
        except Exception:
            pass

    def _handlers(self, sio, jwt_ref: dict):
        @sio.event
        def connect():
            self.connected, self.error = True, None
            sio.emit("user_connected", jwt_ref["jwt"])
            log.info("j7tracker: X feed connected")

        @sio.event
        def disconnect(*_):
            self.connected = False

        def _posts(items):
            for t in items or []:
                if isinstance(t, dict) and t.get("source") != "external" and not t.get("isWebhook"):
                    self.buzz.add_post(t)

        sio.on("initialTweets", _posts)
        sio.on("tweet", lambda t: _posts([t]))
        sio.on("tweet_update", lambda t: _posts([t]))
        sio.on("token_meta", lambda ev: self.buzz.add_token_meta(ev))

        @sio.on("auth_error")
        def auth_error(e):
            self.error = str((e or {}).get("error", e))
            log.warning("j7tracker auth error: %s", self.error)
            sio.disconnect()

    def _run(self):
        import socketio
        backoff, host_i = 5, 0
        while not self._stop.is_set():
            try:
                jwt = self.auth.token(force=bool(self.error))
                sio = socketio.Client(reconnection=False)
                self._sio = sio
                ref = {"jwt": jwt}
                self._handlers(sio, ref)
                host = FEED_HOSTS[host_i % len(FEED_HOSTS)]
                sio.connect(host, transports=["websocket"], auth={"token": jwt}, wait_timeout=15)
                backoff = 5
                started = time.time()
                # reconnect with a fresh JWT well before it expires
                while sio.connected and not self._stop.is_set() and time.time() - started < REFRESH_EVERY:
                    self._stop.wait(5)
                try:
                    sio.disconnect()
                except Exception:
                    pass
            except PermissionError as e:
                self.error = str(e)
                log.error("%s", e)
                self._stop.wait(600)          # don't hammer; user must fix the token
                continue
            except Exception as e:
                self.error = str(e)[:200]
                log.warning("j7tracker feed error: %s (retry in %ss)", self.error, backoff)
                host_i += 1
            self.connected = False
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 300)

    def status(self) -> str:
        if not self.configured:
            return "⚪ X feed: not set up"
        dot = "🟢" if self.connected else "🔴"
        extra = f" ({self.error})" if self.error and not self.connected else ""
        return f"{dot} X feed | {self.buzz.posts_total} posts | {len(self.buzz.by_mint)} coins mentioned{extra}"
