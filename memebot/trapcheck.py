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

It only reads public data (DexScreener, Solana's free public node, GeckoTerminal, RugCheck). It never trades, and "no
sign of a trap" doesn't mean that a coin is a good buy (README, "Trap check").

Runs inside the dip caller (/check ADDRESS, or just send it the address), or by itself:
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

FEW, WITHIN = 15, 15            # transactions and seconds from the creation to the move, if the maker bought alone
MANY = 300                      # so many good transactions before the move prove many buyers
PAGE, PAGES = 1000, 5           # transactions per question, and questions
HOURS, UP, FALL, GAIN = 12, 11, -0.01, 0.03         # the straight line
GONE = -90                      # % in 24 hours: the blow has already come
OLD = 10                        # days: a coin that its maker bought alone and that still lives is an exception

# 349 busy pump.fun coins worth 3,000 SOL and more, met at 100 random hours of July to December 2026 (README)
BOUGHT_OUT = "Of 248 coins that were bought out like this, 96% lost more than 90% within a week."
CLIMBING = "Of 68 coins that climbed like this, 96% lost more than 90% within a week."
OTHERS = ("That doesn't make it a good buy: 88 busy coins without these signs lost 23% within a week on average, and 1 "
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

    if alone:
        n = start["seconds"]
        when = f"{n} second{'s' if n > 1 else ''} after creating it" if n else "in the same second it was created"
        bad.append(f"Its maker bought the whole coin alone, {when}. " + (
            "Nobody else could get in." if start["days"] < OLD else f"That was {start['days']:.0f} days ago. Most such "
            "coins are gone within a week, so this one is an exception, but its maker may still own most of it."))
    elif start and start["alone"] is None:
        unclear.append("I can't see who bought it first" + (
            ": thousands of failed transactions hide its beginning." if "trades" in start else
            ". It didn't move from pump.fun to PumpSwap like the coins of today."))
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
    trap, end = (alone and start["days"] < OLD) or (line and linked), ""
    if trap:
        head = f"🚨 <b>TRAP: don't buy {name}</b>"
        end = ("Such a coin ends in one blow, when its maker sells everything. " + (BOUGHT_OUT if alone else CLIMBING) +
               f"\n\nDo you own some? Then sell now: {swap_link(x['mint'], SOL_MINT)}.")
    elif bad:
        head = f"⚠️ <b>Careful with {name}</b>"
    elif "start" not in x:
        head, end = f"❓ <b>I can't tell yet: {name}</b>", "Ask me again in a minute."
    else:
        head, end = f"✅ <b>No sign of a trap: {name}</b>", OTHERS
    lines = bad if trap else bad + good + unclear
    return "\n\n".join(y for y in (head + size, "\n".join(f"• {y}" for y in lines), end) if y)


class TrapCheck:
    def __init__(self, send=print, session=None, node: Node | None = None, clock=time.time):
        self.send, self.s, self.clock = send, session or requests.Session(), clock
        self.node = node or Node(self.s)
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
    def start(self, mint: str) -> dict | None:
        """How the coin was bought on pump.fun, before its move to PumpSwap. None: it doesn't come from pump.fun."""
        key = curve_address(mint)
        q = self.node.ask("getAccountInfo", key, {"encoding": "base64"})["value"]
        raw = base64.b64decode(q["data"][0]) if q and q["owner"] == PUMP_PROGRAM else b""
        curve = decode_curve(raw)
        if curve is None:
            return None
        if not curve.complete:
            return {"moved": False, "sold": curve.progress}
        found, whole = self.history(shares_address(mint, raw[83:115]))
        if not found or not whole:                                      # to Raydium, as all coins before March 2025
            return {"moved": True, "alone": None}
        move = found[-1]
        t = self.node.ask("getTransaction", move["signature"],
                          {"encoding": "json", "maxSupportedTransactionVersion": 1})
        more = t["meta"].get("loadedAddresses") or {}
        if key not in t["transaction"]["message"]["accountKeys"] + more.get("writable", []) + more.get("readonly", []):
            raise ConnectionError("Solana: this node has forgotten the coin's beginning")
        # Only what came before the move counts: big traps get hundreds of transactions in the seconds after it.
        good, whole = self.history(key, move["signature"], MANY)
        if not whole:                                                   # or thousands of failed ones hide the beginning
            return {"moved": True, "alone": False if len(good) > MANY else None, "trades": len(good)}
        born = good[-1]["blockTime"] if good else move["blockTime"]
        seconds = move["blockTime"] - born
        return {"moved": True, "alone": len(good) <= FEW and seconds <= WITHIN, "trades": len(good),
                "seconds": seconds, "days": (self.clock() - born) / 86400}

    def history(self, key: str, before: str = "", enough: int = 0) -> tuple[list[dict], bool]:
        """An address's good transactions, the newest first, and if those are all. enough: stop when there are more."""
        good = []
        for _ in range(PAGES):
            start = {"before": before} if before else {}
            page = self.node.ask("getSignaturesForAddress", key, {"limit": PAGE, **start})
            good += [x for x in page if not x["err"]]
            if len(page) < PAGE:
                return good, True
            if enough and len(good) > enough:
                break
            before = page[-1]["signature"]
        return good, False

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
            self.send("🔎 Checking it. This takes a few seconds.")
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


def main():
    any_window()
    found = addresses(" ".join(sys.argv[1:]))
    if not found:
        print("Usage: python -m memebot.trapcheck ADDRESS")
        return
    print(plain(TrapCheck().check(found[0])))


if __name__ == "__main__":
    main()
