"""Trap check: send the dip caller a coin's address or a link to it, and it tells you if the coin looks like a trap.

It knows the trap that most of pump.fun's biggest coins are. Somebody creates a coin and buys all of it in the same
second, so nobody else gets in. They push the price up, often to a market cap of many millions of dollars, and let their
own wallets make thousands of tiny purchases, so that the chart climbs in an almost straight line. After half a day to
some days they sell everything in one blow, and everybody who bought has lost nearly all of the money.

Three signs give it away:

1. The start. A normal coin gets hundreds of purchases on pump.fun before it moves to PumpSwap. A trap was bought by its
   maker alone: it was created, bought out and moved at once, with nothing or next to nothing in between.
2. The chart. At least 11 of the last 12 hours went up, none fell more than 1%, together at least +3%.
3. The holders. RugCheck finds that many of the biggest holders own nearly the same amount, as one person's wallets do.

It only reads public data (DexScreener, GeckoTerminal, RugCheck, and the blockchain through your own node or free public
ones). It never trades, and "no sign of a trap" doesn't mean that a coin is a good buy (README, "Trap check").

Runs inside the dip caller (/check ADDRESS, or just send it the address). The dip caller and the memebot also look up
the first sign by themselves (FirstBuyers), and leave out coins that their maker bought alone. Or run it by itself:
    python -m memebot.trapcheck ADDRESS
"""
from __future__ import annotations

import base64
import logging
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from .crash import SOL_MINT, USDC
from .pumpfun import PUMP_PROGRAM, curve_address, decode_curve
from .sales import Node
from .solkeys import b58decode, b58encode, find_program_address
from .telegram import any_window, esc, plain, swap_link

log = logging.getLogger("trapcheck")

DEX = "https://api.dexscreener.com"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens"
PUMPSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
MONEY = {SOL_MINT, USDC, "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}      # never the coin that is meant
HOUR = 3600

FEW, WITHIN = 15, 15            # transactions and seconds from the creation to the last purchase of a maker alone
MANY = 300                      # for the answer in words: "more than 300 transactions"
SMALL, PAGE, PAGES = 100, 1000, 5                   # transactions per question, and questions
FRESH = {"commitment": "confirmed"}                 # knows what happened a second ago, not only what is 13 seconds old
QUICK_NODE = "https://solana-rpc.publicnode.com"    # answers at once, but only remembers the last hours
FORGOTTEN = "Solana: this node has forgotten the coin's beginning"
HOURS, UP, FALL, GAIN = 12, 11, -0.01, 0.03         # the straight line
GONE = -90                      # % in 24 hours: the blow has already come
OLD = 10                        # days: a coin that its maker bought alone and that still lives is an exception
EMPTY = 5000                    # dollars in the pool: a coin starts with about 10,000, the blow leaves next to nothing

# 349 busy pump.fun coins worth 3,000 SOL and more, met at 100 random hours of July to December 2026 (README)
BOUGHT_OUT = "Of 258 coins that were bought out like this, 95% lost more than 90% within a week."
CLIMBING = "Of 68 coins that climbed like this, 96% lost more than 90% within a week."
OTHERS = ("That doesn't make it a good buy: 81 busy coins without these signs lost 23% within a week on average, and 1 "
          "of 4 lost more than 90%.")
HOW = ("Send me a coin's address, or a link to it from DexScreener, pump.fun or Jupiter, and I look for the signs of a "
       "trap. For example:\n/check <i>ADDRESS</i>")
NOT_FOUND = "🤷 I can't find a coin with that address on Solana."


def addresses(text: str) -> list[str]:
    """What could be a coin's address in a message, in order. In a swap link the dollars or SOL are the other side."""
    found = re.findall(r"(?<![0-9A-Za-z])[0-9A-Za-z]{32,44}(?![0-9A-Za-z])", text or "")
    return [x for x in dict.fromkeys(found) if x not in MONEY]


def is_address(x: str) -> bool:
    try:
        return len(b58decode(x)) == 32
    except KeyError:
        return False


def shares_address(mint: str, quote: bytes = b"") -> str:
    """The shares of the PumpSwap pool that a coin moves to. quote: what it is traded for (SOL if empty or zeros).

    They are a coin of their own that nearly nobody ever touches, so its first transaction, the move, is found at once.
    """
    coin, amm = b58decode(mint), b58decode(PUMPSWAP)
    mover, _ = find_program_address([b"pool-authority", coin], b58decode(PUMP_PROGRAM))
    other = quote if any(quote) else b58decode(SOL_MINT)
    pool, _ = find_program_address([b"pool", bytes(2), mover, coin, other], amm)
    return b58encode(find_program_address([b"pool_lp_mint", pool], amm)[0])


def straight(closes: list[float]) -> dict | None:
    """The chart of the last hours, from HOURS + 1 closing prices. None: too young."""
    if len(closes) < HOURS + 1 or min(closes) <= 0:
        return None
    c = closes[-HOURS - 1:]
    steps = [b / a - 1 for a, b in zip(c, c[1:])]
    up = sum(x > 0 for x in steps)
    return {"up": up, "line": up >= UP and min(steps) > FALL and c[-1] / c[0] - 1 >= GAIN}


def short(x: float) -> str:
    """$407M, $1.3M, $25k, $62"""
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if x >= size:
            return f"${x / size:.{0 if x >= 10 * size else 1}f}{unit}"
    return f"${x:.0f}"


def answer(x: dict) -> str:
    """The facts about a coin (TrapCheck.look) in plain words, the verdict first."""
    name = f"{esc(x['name'][:40])} (${esc(x['symbol'][:12])})" if x["name"] else f"<code>{esc(x['mint'])}</code>"
    start, chart, held = x.get("start"), x.get("chart"), x.get("holders")
    if start and not start["moved"]:
        return (f"🥚 <b>{name} is still on pump.fun</b> ({start['sold']:.0f}% sold)\n\nI can't check it yet, because my "
                "signs only work after a coin's move to PumpSwap. Only about 1 of 100 coins ever gets there.")
    alone, line = bool(start and start["alone"]), bool(chart and chart["line"])
    linked = held["linked"] if held else 0
    bad, good, unclear = [], [], []

    if start and "seconds" in start:
        n = start["seconds"]
        when = f"{n} second{'s' if n > 1 else ''} after " if n else "in the same second "
    if alone:
        gone = x["money"] < EMPTY and x["cap"] < 5 * EMPTY if "money" in x else start["days"] > 1    # no market at all
        bad.append(f"Its maker bought the whole coin alone, {when}it was created. " + (
            "Nobody else could get in." if start["days"] < OLD or gone else f"That was {start['days']:.0f} days ago. "
            "Most such coins are gone within a week, so this one is an exception, but its maker may still own most of "
            "it."))
        if gone:
            bad.append("The blow has already come: nearly all of the money is gone from its pool.")
    elif start and start["alone"] is None:
        unclear.append("I can't see who bought it first" + (
            ": thousands of failed transactions hide its beginning." if "trades" in start else
            ". It didn't move from pump.fun to PumpSwap like the coins of today."))
    elif start and start.get("seconds", WITHIN + 1) <= WITHIN:
        bad.append(f"It was sold out {when}it was created, in {start['trades']} transactions. People can't click that "
                   "fast: those were programs, and they may all belong to its maker.")
    elif start:
        n = start["trades"]
        good.append("It was traded by many on pump.fun before its move to PumpSwap "
                    f"({f'more than {MANY}' if n > MANY else n} transactions).")
    elif "start" in x:
        unclear.append("It doesn't come from pump.fun, so I can't see who bought it first.")
    else:
        unclear.append("Solana's node didn't answer, so I couldn't see who bought it first.")

    if line:
        bad.append(f"The chart climbs in a straight line: {chart['up']} of the last {HOURS} hours went up. A normal "
                   "coin does that in about 1 of 1,000 hours. In a trap, the maker's own wallets do it with tiny "
                   "purchases.")
    elif chart:
        good.append(f"The chart goes up and down like a normal one ({chart['up']} of the last {HOURS} hours went up).")
    else:
        unclear.append(f"It's younger than {HOURS} hours, so the chart says nothing yet." if "chart" in x else
                       "I couldn't read the chart just now.")

    if linked:
        bad.append(f"{linked} of its biggest holders own nearly the same amount, says RugCheck. That's typical of "
                   "wallets that all belong to one person.")
    elif held:
        good.append("RugCheck sees no group of big holders with nearly the same amounts.")
    else:
        unclear.append("RugCheck doesn't answer, or doesn't know the coin yet.")
    if held and held["danger"]:
        bad.append(f"RugCheck calls this dangerous: {esc(', '.join(held['danger']))}.")

    size = f"\nWorth {short(x['cap'])} on paper, with {short(x['money'])} in its pool." if x.get("cap") else ""
    if x.get("day", 0) <= GONE:
        size += f"\nIt has already lost {-x['day']:.0f}% within 24 hours."
    trap, end = (alone and (start["days"] < OLD or gone)) or (line and linked), ""
    if trap:
        head = f"🚨 <b>TRAP: don't buy {name}</b>"
        end = "Such a coin ends in one blow, when its maker sells everything. " + (BOUGHT_OUT if alone else CLIMBING)
        if not (alone and gone):
            end += f"\n\nDo you own some? Then sell now: {swap_link(x['mint'], SOL_MINT)}."
    elif bad:
        head = f"⚠️ <b>Careful with {name}</b>"
    elif "start" not in x:
        head, end = f"❓ <b>I can't tell yet: {name}</b>", "Ask me again in a minute."
    else:
        head, end = f"✅ <b>No sign of a trap: {name}</b>", OTHERS
    lines = bad if trap else bad + good + unclear
    return "\n\n".join(y for y in (head + size, "\n".join(f"• {y}" for y in lines), end) if y)


class QuickNode(Node):
    """A node that gets two quick tries (about a second apart if it's busy), because there is another one to ask."""
    TIMEOUT = 8
    REST = 600                          # seconds without a question for a node that turned us away
    resting: dict[str, float] = {}      # until when, for all look-ups

    def __init__(self, url: str, session=None):
        super().__init__(session, pause=0.1)
        self.URL = url

    def ask(self, method: str, *params, tries: int = 2):
        if time.time() < self.resting.get(self.URL, 0):
            raise ConnectionError("Solana: this node doesn't want to be asked now")
        try:
            return super().ask(method, *params, tries=tries)
        except ConnectionError as e:
            if "HTTP 403" in str(e):
                self.resting[self.URL] = time.time() + self.REST
            raise


def nodes(own: str = "", session=None) -> list[Node]:
    """Whom to ask, one after the other: your own node (rpc_url.txt), the quick one, and Solana's free one, which
    remembers everything, but takes 5 seconds for each look into its archive."""
    return [QuickNode(url, session) for url in (own, QUICK_NODE) if url and url != Node.URL] + [Node(session)]


class TrapCheck:
    def __init__(self, send=print, session=None, node: Node | None = None, clock=time.time, own: str = ""):
        self.send, self.s, self.clock = send, session or requests.Session(), clock
        self.nodes = [node] if node else nodes(own, self.s)
        self.busy = threading.Lock()

    # ---- what other services know ----
    def get(self, url: str, **params):
        r = self.s.get(url, params=params or None, timeout=15)
        if r.status_code != 200:
            raise ConnectionError(f"HTTP {r.status_code}")
        return r.json()

    def coin(self, address: str) -> dict | None:
        """The coin's biggest market. The address may be the coin's or a market's: DexScreener's links hold that one."""
        q = [p for p in self.get(f"{DEX}/tokens/v1/solana/{address}") or []
             if p["baseToken"]["address"].lower() == address.lower()]
        if not q:
            q = [p for p in self.get(f"{DEX}/latest/dex/pairs/solana/{address}").get("pairs") or []
                 if p["baseToken"]["address"] not in MONEY]
        if not q:
            return {"mint": address, "name": "", "symbol": ""} if is_address(address) else None

        def money(p):
            return float((p.get("liquidity") or {}).get("usd") or 0)
        p = max(q, key=money)
        c = p["baseToken"]
        return {"mint": c["address"], "name": c.get("name") or c.get("symbol") or "?", "symbol": c.get("symbol") or "?",
                "pool": p["pairAddress"], "cap": float(p.get("marketCap") or p.get("fdv") or 0), "money": money(p),
                "day": float((p.get("priceChange") or {}).get("h24") or 0)}

    def closes(self, pool: str) -> list[float]:
        """Closing prices of the last full hours, in SOL. An hour without a trade keeps the price."""
        q = self.get(f"{GECKO}/pools/{pool}/ohlcv/hour", limit=HOURS + 2, currency="token", token="base")
        price = {int(x[0]) // HOUR: float(x[4]) for x in q["data"]["attributes"]["ohlcv_list"]}
        now, last, out = int(self.clock()) // HOUR, None, []
        for h in range(min(price, default=now), now):
            last = price.get(h, last)
            out.append(last)
        return out

    def holders(self, mint: str) -> dict:
        """RugCheck's view: how many big holders own nearly the same amount, and what it calls dangerous."""
        risks = self.get(f"{RUGCHECK}/{mint}/report/summary").get("risks") or []
        linked = [re.search(r"\d+", str(x.get("value"))) for x in risks if x.get("name") == "High holder correlation"]
        return {"linked": int(linked[0][0]) if linked and linked[0] else len(linked),
                "danger": [str(x.get("name")) for x in risks if x.get("level") == "danger"]}

    # ---- what the blockchain knows ----
    def start(self, mint: str, move: str = "", many: int = MANY) -> dict | None:
        """How the coin was bought on pump.fun, before its move to PumpSwap. None: it doesn't come from pump.fun.

        move: the signature of the move, if you know it. many: stop counting the purchases when there are more.
        """
        key, shares, why = curve_address(mint), "", None
        if not move:
            q = self.ask("getAccountInfo", key, {"encoding": "base64", **FRESH})["value"]
            raw = base64.b64decode(q["data"][0]) if q and q["owner"] == PUMP_PROGRAM else b""
            curve = decode_curve(raw)
            if curve is None:
                return None
            if not curve.complete:
                return {"moved": False, "sold": curve.progress}
            shares = shares_address(mint, raw[83:115])
        for node in self.nodes:                                         # the first one that remembers it
            try:
                x = self.purchases(node, mint, key, shares, move, many)
                if x["alone"] is not None or node is self.nodes[-1]:
                    return x
            except ConnectionError as e:
                why = e
        raise why

    def ask(self, *question):
        """The first answer that any node gives."""
        for node in self.nodes[:-1]:
            try:
                return node.ask(*question)
            except ConnectionError:
                pass
        return self.nodes[-1].ask(*question)

    def purchases(self, node, mint: str, key: str, shares: str, move: str, many: int) -> dict:
        """What one node knows about a coin's purchases on pump.fun (key: its account there)."""
        if not move:
            found, whole = self.history(node, shares)
            if not found or not whole:                                  # to Raydium, as all coins before March 2025
                return {"moved": True, "alone": None}
            move = found[-1]["signature"]
            if node.URL != Node.URL and key not in self.transaction(node, move)[0]:
                raise ConnectionError(FORGOTTEN)                        # Solana's own node remembers everything
        # Only what came before the move counts: big traps get hundreds of transactions in the seconds after it.
        good, whole = self.history(node, key, move, many)
        if not whole:                                                   # or thousands of failed ones hide the beginning
            return {"moved": True, "alone": False if len(good) > many else None, "trades": len(good)}
        if not good:
            raise ConnectionError(FORGOTTEN)
        born = good[-1]["blockTime"]
        seconds = good[0]["blockTime"] - born
        if seconds <= WITHIN and mint not in self.transaction(node, good[-1]["signature"])[1]:
            raise ConnectionError(FORGOTTEN)                            # only its creation is signed by the coin itself
        return {"moved": True, "alone": len(good) <= FEW and seconds <= WITHIN, "trades": len(good),
                "seconds": seconds, "days": (self.clock() - born) / 86400}

    @staticmethod
    def history(node, key: str, before: str = "", enough: int = 0) -> tuple[list[dict], bool]:
        """An address's good transactions, the newest first, and if those are all. enough: stop when there are more."""
        good, size = [], SMALL if 0 < enough < SMALL else PAGE          # a full page is there at once
        for _ in range(PAGES):
            start = {"before": before} if before else {}
            page = node.ask("getSignaturesForAddress", key, {"limit": size, **FRESH, **start})
            good += [x for x in page if not x["err"]]
            if len(page) < size:
                return good, True
            if enough and len(good) > enough:
                break
            before, size = page[-1]["signature"], PAGE
        return good, False

    @staticmethod
    def transaction(node, signature: str) -> tuple[list[str], list[str]]:
        """The addresses in a transaction, and those that signed it."""
        t = node.ask("getTransaction", signature, {"encoding": "json", "maxSupportedTransactionVersion": 1, **FRESH})
        m, more = t["transaction"]["message"], t["meta"].get("loadedAddresses") or {}
        return (m["accountKeys"] + more.get("writable", []) + more.get("readonly", []),
                m["accountKeys"][:m["header"]["numRequiredSignatures"]])

    # ---- the answer ----
    def look(self, address: str) -> dict | None:
        """All facts about a coin. A part that nobody answered is missing."""
        coin = self.coin(address)
        if coin is None:
            return None
        jobs = {"start": (self.start, coin["mint"]), "holders": (self.holders, coin["mint"])}
        if "pool" in coin:
            jobs["chart"] = (lambda pool: straight(self.closes(pool)), coin["pool"])
        with ThreadPoolExecutor(len(jobs)) as pool:
            runs = {k: pool.submit(*job) for k, job in jobs.items()}
        for k, run in runs.items():
            try:
                coin[k] = run.result()
            except Exception as e:
                why = e if isinstance(e, ConnectionError) else type(e).__name__
                log.info("trap check: no answer about the %s (%s)", k, why)
        return coin

    def check(self, address: str) -> str:
        x = self.look(address)
        return answer(x) if x else NOT_FOUND

    # ---- Telegram ----
    def command(self, arg: str) -> str | None:
        """/check ADDRESS. A thread of its own looks and answers, so that the bot stays quick meanwhile."""
        found = addresses(arg)
        if not found:
            return HOW
        if not self.busy.acquire(blocking=False):
            return "⏳ One moment, I'm still checking another coin."
        threading.Thread(target=self._answer, args=(found,), daemon=True).start()
        return None

    def message(self, text: str) -> str | None:
        """Any message that isn't a command: only one that holds an address gets an answer."""
        return self.command(text) if addresses(text) else None

    def _answer(self, found: list[str]):
        try:
            self.send("🔎 Checking it. For an old coin this can take half a minute.")
            self.send(self.first(found))
        except Exception as e:
            log.warning("trap check failed (%s)", type(e).__name__)
            self.send("⚠️ I couldn't check it, because DexScreener doesn't answer. Try again in a minute.")
        finally:
            self.busy.release()

    def first(self, found: list[str]) -> str:
        """The answer about the first address that is a coin: a message may hold other addresses, too."""
        for address in found[:3]:
            text = self.check(address)
            if text != NOT_FOUND:
                return text
        return NOT_FOUND


class FirstBuyers:
    """Did its maker buy all of a coin? For programs that can't wait: the look-up runs in the background."""
    TRIES, PAUSE = 3, 2         # a coin that moved seconds ago may need a second look
    PATIENCE = 20               # seconds: then go on without an answer
    AGAIN = 300                 # seconds until it asks again about a coin that nobody knew
    KEEP = 5000                 # coins

    def __init__(self, own: str = "", clock=time.time, trap=None):
        self.trap, self.clock = trap or (lambda: TrapCheck(own=own)), clock       # a new one for each look-up
        self.asked: dict[str, float] = {}
        self.found: dict[str, str] = {}

    def __call__(self, mint: str, move: str = "") -> str:
        """"maker" (it bought all of it alone), "others", "?" (nobody knows), or "" while I'm still looking.

        move: the signature of its move to PumpSwap, if you know it. That saves most of the questions."""
        now = self.clock()
        if mint not in self.asked or (now - self.asked[mint] >= self.AGAIN and self.found.get(mint, "?") == "?"):
            if len(self.asked) >= self.KEEP:
                self.asked, self.found = {}, {}
            self.asked[mint] = now
            self.found.pop(mint, None)
            threading.Thread(target=self.look, args=(mint, move), daemon=True).start()
        return self.found.get(mint) or ("" if now - self.asked[mint] < self.PATIENCE else "?")

    def look(self, mint: str, move: str):
        trap, why = self.trap(), "the blockchain doesn't show it"
        for k in range(self.TRIES):
            time.sleep(k * self.PAUSE)
            try:
                x = trap.start(mint, move, FEW) or {}
                if x.get("alone") is not None:
                    self.found[mint] = "maker" if x["alone"] else "others"
                    return
            except Exception as e:
                why = str(e) if isinstance(e, ConnectionError) else type(e).__name__
        log.info("no answer about who bought %s first (%s)", mint, why)
        self.found[mint] = "?"


def main():
    any_window()
    found = addresses(" ".join(sys.argv[1:]))
    if not found:
        print("Usage: python -m memebot.trapcheck ADDRESS")
        return
    print(plain(TrapCheck().check(found[0])))


if __name__ == "__main__":
    main()
