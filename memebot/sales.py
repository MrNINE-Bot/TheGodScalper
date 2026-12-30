"""Token sales: a new project sells its coins to everybody at one price, on metadao.fi or backable.biz. Calls and
practice money only: no keys, no orders, nothing is ever bought or sold for real.

Such a sale runs on Solana, by MetaDAO's launchpad program, and everything about it can be read from the blockchain:

- The project names the least it needs, in dollars (USDC). For 1 to 7 days everybody can pay in. Nobody can take the
  money back before the end.
- Less than the least came in: everybody gets everything back. More came in: only a part of the money is accepted,
  the more of yours the earlier you paid in, and the rest comes back.
- The accepted money buys 10 million coins, all at the same price, and trading starts at just that price. A fifth of
  the money goes into the trading pool, the rest into a treasury, from which the team gets a fixed sum a month.

A sale that many people want starts too cheap. That's the idea (README, "Token sales"), and the rule:

1. Call when people have paid in 3 times the least. It must be at least 20 people, and still the least without the
   three biggest of them, because a team could pay into its own sale.
2. Pay in so much that at most a tenth of the money ends up in the coin if nobody else pays in after that.
3. Sell 24 hours after trading started, whatever the price is then.

It's the youngest idea in the dip caller: only 16 sales could be tested this way. The practice account gets what a normal person
who paid in at the same time got, and sells at Jupiter's real offer.

Runs inside the dip caller (/sales), or by itself:  python -m memebot.sales
"""
from __future__ import annotations

import base64
import hashlib
import logging
import math
import statistics
import struct
import threading
import time
from dataclasses import dataclass

import requests

from .crash import USDC, Caller
from .gooddip import clock, usd
from .quick import Swaps
from .solkeys import b58decode, b58encode, find_program_address
from .telegram import esc, plain, swap_link
from .trend import pct

log = logging.getLogger("sales")

STATE_FILE = "token_sales.json"
PROGRAMS = ("moontUzsdepotRGe5xsfip7vLPTJnVuafqdUWexVnPM",       # all sales since January 2026
            "moonDJUoHteKkGATejA5bdJVwJ6V6Dg74gyqyJTx73n")       # its next version
METADATA = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"          # Metaplex: the names of coins
PREPARED, LIVE, CLOSED, COMPLETE, CANCELLED = range(5)
COINS = 10_000_000              # sold in every sale
SITES = '<a href="https://www.metadao.fi">metadao.fi</a> or <a href="https://www.backable.biz">backable.biz</a>'


@dataclass(frozen=True)
class Rule:
    """Frozen on 2026-12-24. Only sales that start after that day count as proof."""
    asked: float = 3.0              # times the least: so much money must be in
    people: int = 20                # so many different people
    rest: float = 1.0               # times the least, without the three biggest
    least: float = 10_000           # dollars; smaller sales are somebody's tests
    early: float = 0.02             # part of the sale's time in which it doesn't call yet
    left: int = 1800                # seconds that must be left to pay in
    most: float = 0.10              # of the money may end up in one coin, if nobody else pays in
    share: float = 0.8              # what a normal person got of a share by money and time alone
    hold: int = 24                  # hours from the start of trading to the sale
    cost: float = 0.02              # of selling, used when Jupiter doesn't answer
    every: int = 600                # seconds between two looks


RULE = Rule()
# paid in at the call, sold 24 hours after trading started, 1% cost and the own effect on the price (README)
TESTED = ("16 sales like this since March 2026: 12 won, +1.8% of all the money per sale on average, the worst lost 5%. "
          "Two of them made most of it")


class Node:
    """Solana's free public node: the sales, and who paid in how much."""
    URL = "https://api.mainnet-beta.solana.com"
    TIMEOUT = 40

    def __init__(self, session=None, pause: float = 1.0):
        self.s, self.pause = session or requests.Session(), pause

    def ask(self, method: str, *params, tries: int = 3):
        why = ""
        for k in range(tries):
            wait = self.pause * (k + 1)
            try:
                r = self.s.post(self.URL, timeout=self.TIMEOUT, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                                                      "params": list(params)})
                x = r.json() if r.status_code == 200 else {}
                if x.get("result") is not None:
                    return x["result"]
                why = f"HTTP {r.status_code}" if r.status_code != 200 else str((x.get("error") or {}).get("message"))
                if r.status_code == 429:
                    wait = max(wait, min(15.0, float(r.headers.get("retry-after") or 10) * self.pause))
            except (requests.RequestException, ValueError) as e:
                why = type(e).__name__
            if k + 1 < tries:
                time.sleep(wait)
        raise ConnectionError(f"Solana: {why[:100]}")

    def accounts(self, program: str, kind: str, *filters) -> list:
        """[(address, bytes)] of all accounts of this kind."""
        mark = b58encode(hashlib.sha256(f"account:{kind}".encode()).digest()[:8])
        q = self.ask("getProgramAccounts", program, {"encoding": "base64", "filters": [
            {"memcmp": {"offset": 0, "bytes": mark}}, *filters]})
        return [(x["pubkey"], base64.b64decode(x["account"]["data"][0])) for x in q]

    def sales(self) -> dict:
        """{address: sale} of all sales ever."""
        out = {}
        for program in PROGRAMS:
            for key, b in self.accounts(program, "Launch"):
                try:
                    out[key] = read_sale(b) | {"program": program}
                except (struct.error, IndexError):
                    log.debug("sale %s can't be read", key)
        return out

    def people(self, key: str, sale: dict) -> list:
        """[(dollars paid in, dollars accepted, dollars x seconds at the end of the sale)] of everybody in a sale."""
        out = []
        for _, b in self.accounts(sale["program"], "FundingRecord", {"memcmp": {"offset": 41, "bytes": key}}):
            if len(b) >= 115:
                paid, accepted = struct.unpack_from("<Q", b, 73)[0] / 1e6, struct.unpack_from("<Q", b, 83)[0] / 1e6
                before, last = int.from_bytes(b[91:107], "little") / 1e6, struct.unpack_from("<q", b, 107)[0]
                out.append((paid, accepted, before + paid * max(0, sale["end"] - max(last, sale["counts"]))))
        return out

    def name(self, mint: str) -> tuple | None:
        """(name, symbol) of a coin, as its makers wrote them. None: no answer."""
        key = find_program_address([b"metadata", b58decode(METADATA), b58decode(mint)], b58decode(METADATA))[0]
        try:
            q = self.ask("getAccountInfo", b58encode(key), {"encoding": "base64"})["value"]
            b, i, out = base64.b64decode(q["data"][0]), 65, []
            for _ in range(2):
                n, = struct.unpack_from("<I", b, i)
                out.append(" ".join(b[i + 4:i + 4 + n].decode("utf-8", "replace").replace("\0", " ").split())[:40])
                i += 4 + n
            return out[0] or mint[:6], out[1] or mint[:6]
        except (ConnectionError, struct.error, KeyError, TypeError, ValueError):
            return None


def read_sale(b: bytes) -> dict:
    """A sale's account in MetaDAO's launchpad program, versions 0.7 and 0.8."""
    at = 9

    def get(form: str):
        nonlocal at
        x, = struct.unpack_from("<" + form, b, at)
        at += struct.calcsize("<" + form)
        return x

    def key() -> str:
        nonlocal at
        at += 32
        if at > len(b):
            raise IndexError
        return b58encode(b[at - 32:at])

    def maybe(read):
        return read() if get("B") else None

    least, _ = get("Q") / 1e6, get("Q")
    for _ in range(get("I")):                            # the team's wallets
        key()
    key(), key(), get("B"), key(), key()
    mint, money = key(), key()
    start, end, paid, state = maybe(lambda: get("q")), maybe(lambda: get("q")), get("Q") / 1e6, get("B")
    get("Q")
    seconds = get("I")
    maybe(key), maybe(key), key(), get("Q"), get("B"), key()
    accepted = get("Q") / 1e6
    get("Q"), maybe(key), get("B")
    trading = maybe(lambda: get("q"))
    get("B")
    late = get("I")                                      # seconds at the start in which paying in early doesn't count
    return dict(least=least, mint=mint, dollars=money == USDC, start=start or 0, paid=paid, state=state,
                end=end or (start + seconds if start else 0), counts=(start or 0) + late, accepted=accepted,
                trading=trading or 0)


class TokenSales(Caller):
    """Looks at the running sales every 10 minutes, sends the calls, and follows them with practice money."""
    NAME, KEEP = "sales", ("on", "last", "usd0", "cash", "lots", "past")

    def __init__(self, send=print, path: str | None = STATE_FILE, node: Node | None = None,
                 swaps: Swaps | None = None):
        self.swaps = swaps or Swaps()
        self.running: dict = {}                          # {address: sale}: where paying in is possible now
        self.names: dict = {}                            # {coin: (name, symbol)}
        self.again = 0.0                                 # time of the next look
        super().__init__(send, path, node or Node(), RULE, (), 0)

    def new_account(self, usd_: float):
        self.on, self.minute = True, 0
        self.last: dict = {}                             # {sale: time of its call}
        self.usd0 = self.cash = usd_
        self.lots: dict = {}                             # {sale: the practice money in it}
        self.past: list = []

    def read(self, x: dict):
        self.on, self.last, self.usd0, self.cash, self.lots, self.past = (
            bool(x["on"]), {k: float(t) for k, t in x["last"].items()}, float(x["usd0"]), float(x["cash"]),
            {k: dict(lot) for k, lot in x["lots"].items()}, list(x["past"]))

    # ---------- looking at the sales ----------
    def check(self, now: float | None = None) -> bool:
        """A look at all sales. False: it isn't time yet."""
        now = now or time.time()
        if now < self.again and not any(x["sell"] and x["sell"] <= now for x in self.lots.values()):
            return False
        sales = self.api.sales()
        running = {k: s for k, s in sales.items()
                   if s["state"] == LIVE and s["dollars"] and s["least"] >= RULE.least and s["end"] > now}
        for s in running.values():
            if s["mint"] not in self.names and s["paid"] >= 0.01 * s["least"] and (name := self.api.name(s["mint"])):
                self.names[s["mint"]] = name
        # who paid in: of the sales that may be called now, and of those whose trading has just started
        people = {k: self.api.people(k, sales[k]) for k in
                  [k for k, s in running.items() if k not in self.last and self.ready(s, now)]
                  + [k for k, x in self.lots.items()
                     if not x["sell"] and k in sales and sales[k]["state"] == COMPLETE]}
        texts = []
        with self.lock:
            self.running = running
            for k, x in list(self.lots.items()):
                s, text = sales.get(k) or {}, ""
                x["end"] = s.get("end") or x["end"]      # a sale can be made longer
                if s.get("state") == CANCELLED and not x["sell"]:
                    text = self.cancelled(k, x)
                elif k in people and not x["sell"]:
                    text = self.started(x, s, people[k])
                if x["sell"] and now >= x["sell"]:       # after a day off only this message
                    text = self.sell(k, x, now)
                texts.append(text)
            for k, s in sorted(running.items(), key=lambda q: -q[1]["paid"] / q[1]["least"]):
                if k in people and k not in self.last and self.wanted(s, people[k]):
                    self.last[k] = now
                    texts.append(self.call(k, s, people[k], now))
            self.save()
        self.again, self.problem = now + RULE.every, ""
        for text in filter(None, texts):
            self.send(text)
        return True

    @staticmethod
    def ready(s: dict, now: float) -> bool:
        """Enough money is in, and it's neither too early nor too late to join."""
        return (s["paid"] >= RULE.asked * s["least"] and s["end"] - now >= RULE.left
                and now >= s["start"] + RULE.early * (s["end"] - s["start"]))

    @staticmethod
    def wanted(s: dict, people: list) -> bool:
        """Many people want it, not a few big wallets."""
        paid = sorted((p[0] for p in people if p[0] > 0), reverse=True)
        return len(paid) >= RULE.people and sum(paid[3:]) >= RULE.rest * s["least"]

    # ---------- calls ----------
    @staticmethod
    def part(s: dict, people: list, money: float, now: float) -> float:
        """The part of this money that would be accepted if nobody else paid in: by dollars and time."""
        left = max(1.0, s["end"] - max(now, s["counts"]))
        return min(1.0, s["least"] * left / (sum(p[2] for p in people) + money * left))

    def most(self, s: dict, people: list, money: float, now: float) -> float:
        """How much of the money to pay in, from 0 to 1, so that not more than a tenth of it can end up in the coin."""
        lo, hi = 0.0, 1.0
        for _ in range(40):                              # more money in: more of it accepted
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if mid * self.part(s, people, mid * money, now) <= RULE.most else (lo, mid)
        return 1.0 if lo > 0.995 else lo

    def called(self, mint: str) -> tuple:
        return self.names.get(mint) or (mint[:6], mint[:6])

    def call(self, k: str, s: dict, people: list, now: float) -> str:
        name, symbol = self.called(s["mint"])
        money = self.worth()
        most = self.most(s, people, money, now)
        paid = math.floor(min(self.cash, most * money))
        if paid >= 1:
            self.cash -= paid
            self.lots[k] = dict(name=name, symbol=symbol, mint=s["mint"], t=now, end=s["end"], of=money, paid=paid,
                                usd=0.0, tokens=0, price=0.0, sell=0.0)
        else:
            self.past.append(dict(t=now, name=name, symbol=symbol, missed="money"))
        of100 = 100 * RULE.share * self.part(s, people, 100, now)
        return (f"🪙 <b>TOKEN SALE: {esc(name)} (${esc(symbol)})</b>\n"
                f"People have paid in {s['paid'] / s['least']:.1f} times the ${s['least']:,.0f} it needs "
                f"({sum(p[0] > 0 for p in people)} people). You can join until <b>{clock(s['end'])}</b>.\n\n"
                f"• Where: {SITES}, with dollars (USDC) in a Solana wallet. Make sure it's this coin: "
                f"<code>{esc(s['mint'])}</code>\n"
                f"• Pay in <b>at most {most:.0%}</b> of the money you have for this. Then no more than about a tenth of "
                "it ends up in the coin.\n"
                f"• About ${of100:,.{0 if of100 >= 9.5 else 1 if of100 >= 1 else 2}f} of every $100 buys coins at "
                f"{usd(s['least'] / COINS)} each, less if more people join. The rest comes back after the end.\n"
                "• <b>You can't take it back before the end.</b> When trading starts, I tell you when to sell: "
                f"{RULE.hold} hours later.\n\n"
                f"Tests: only {TESTED}, so practice first.\n"
                "⚠️ Nobody checks these teams for you, and people from some countries may not be allowed to join: "
                "read the site's rules.")

    def started(self, x: dict, s: dict, people: list) -> str:
        """The sale is over and trading has started: what a normal person who paid in at the call got."""
        mine = x["paid"] * max(0.0, s["end"] - max(x["t"], s["counts"]))
        got = [a / w for p, a, w in people if w > 0 and 0 < a < 0.98 * p]
        part = [a / p for p, a, _ in people if a > 0]
        if got and s["accepted"] < 0.95 * s["paid"]:
            x["usd"] = min(x["paid"], statistics.median(got) * mine)
        else:                                            # nearly everything was accepted
            x["usd"] = x["paid"] * (statistics.median(part) if part else 1.0)
        x |= dict(price=s["accepted"] / COINS, sell=s["trading"] + RULE.hold * 3600)
        x["tokens"] = int(x["usd"] / x["price"] * 1e6)
        self.cash += x["paid"] - x["usd"]
        return (f"🔔 <b>{esc(x['name'])} (${esc(x['symbol'])}): trading has started</b>\n"
                f"Get your coins and the rest of your money on the site where you paid in. "
                f"<b>Sell the coins on {clock(x['sell'])}</b> ({RULE.hold} hours after the start). I'll tell you.\n"
                f"Practice account: ${x['usd']:,.2f} of ${x['paid']:,.0f} bought coins at {usd(x['price'])} each, "
                "the rest is back.")

    def cancelled(self, k: str, x: dict) -> str:
        self.cash += x["paid"]
        self.past.append(dict(t=x["t"], name=x["name"], symbol=x["symbol"], missed="cancelled"))
        del self.lots[k]
        return (f"↩️ <b>{esc(x['name'])} (${esc(x['symbol'])}): the sale was cancelled</b>\n"
                "Take all of your money back on the site where you paid in.")

    # ---------- practice money ----------
    def offer(self, x: dict) -> float:
        """Dollars for the coins of a finished sale at this moment, after costs."""
        if x["tokens"] <= 0:
            return 0.0
        got = self.swaps.offer(x["mint"], USDC, x["tokens"])
        return got / 1e6 if got else 0.0

    def sell(self, k: str, x: dict, now: float) -> str:
        back = self.offer(x)
        if not back and now - x["sell"] < 3600:          # Jupiter doesn't answer: try again for an hour
            return ""
        back = back or x["usd"] * (1 - RULE.cost)
        self.cash += back
        result, of_all = back / x["usd"] - 1 if x["usd"] else 0.0, (back - x["usd"]) / x["of"]
        self.past.append(dict(t=x["t"], name=x["name"], symbol=x["symbol"], usd=x["usd"], result=result, all=of_all))
        del self.lots[k]
        late = now - x["sell"] >= 7200
        title = f"It was time to sell ${esc(x['symbol'])}" if late else f"24 hours are over: sell ${esc(x['symbol'])} now"
        return (f"{'✅' if result > 0 else '❌'} <b>{title}</b>\n"
                f"Bought at {usd(x['price'])}, now {usd(back / x['tokens'] * 1e6) if x['tokens'] else '-'} after costs: "
                f"<b>{pct(result)}</b>, that's {pct(of_all)} of all the money.\n👉 {swap_link(x['mint'], USDC)}\n\n"
                + self.account())

    def worth(self) -> float:
        """The practice account. Coins count at the price they were bought at until they are sold."""
        return self.cash + sum(x["usd"] if x["sell"] else x["paid"] for x in self.lots.values())

    def account(self) -> str:
        r, v = [x for x in self.past if not x.get("missed")], self.worth()
        return (f"Practice account: ${v:,.2f} ({pct(v / self.usd0 - 1)}), started with ${self.usd0:,.0f}."
                + (f"\nFinished sales: {sum(x['result'] > 0 for x in r)} of {len(r)} won, the coins made "
                   f"{pct(sum(x['result'] for x in r) / len(r))} on average, that's "
                   f"{pct(sum(x['all'] for x in r) / len(r))} of all the money per sale." if r else ""))

    # ---------- Telegram ----------
    def status(self) -> str:
        out = [f"<b>🪙 Token sales</b> {'▶️ on' if self.on else '⏸ off'}"]
        with self.lock:
            if not self.on:
                out.append("Start with /sales on.")
            elif self.problem or not self.again:
                out.append(f"No fresh data ({esc(self.problem)}). It keeps trying." if self.problem else "Loading.")
            else:
                q = [(k, s) for k, s in self.running.items() if s["paid"] >= 0.01 * s["least"]]
                out += [f"• {esc(self.called(s['mint'])[0])}: {s['paid'] / s['least']:.1f} times the "
                        f"${s['least']:,.0f} it needs, until {clock(s['end'])}"
                        + (" (called)" if k in self.last else f" ({RULE.asked:.0f} times = a call)")
                        for k, s in sorted(q, key=lambda q: q[1]["end"])[:8]]
                if not q:
                    out.append("No sale is running right now. One or two a month are good enough for a call.")
            for x in self.lots.values():
                out.append(f"🪙 {esc(x['name'])}: "
                           + (f"${x['usd']:,.2f} in coins at {usd(x['price'])}, sell on {clock(x['sell'])}."
                              if x["sell"] else f"${x['paid']:,.0f} paid in, the sale ends on {clock(x['end'])}."))
            out.append("\n" + self.account())
            why = {"money": "called, but the practice account had no free money", "cancelled": "cancelled, money back"}
            out += [f"• {clock(x['t'])} {esc(x['name'])}: " + (why[x["missed"]] if x.get("missed") else pct(x["result"]))
                    for x in self.past[-6:]]
        return "\n".join(out) + "\n\n" + ABOUT


ABOUT = ("<b>How it works</b>: a new project sells its coins to everybody at one price. When people pay in much more than "
         f"it needs, that price was too low, and most of these coins went up on the first day. I call when "
         f"{RULE.asked:.0f} times the money is in, and tell you when to sell.\n"
         f"Tests: only {TESTED}. It's the youngest idea here, so practice first.\n"
         "Details: README, \"Token sales\". Stop: /sales off, start again: /sales reset 500")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    calls = TokenSales(send=lambda text: print("\n" + plain(text) + "\n", flush=True))
    stop = threading.Event()
    log.info("token sales (calls and practice money only). Ctrl+C to stop.")
    try:
        calls.run(stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
