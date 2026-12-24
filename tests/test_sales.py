"""Token sales: real accounts are read correctly, calls follow the rule, and the practice money gets what a person got."""
import base64
import hashlib
import json
import struct
from pathlib import Path

import pytest
import requests

from memebot import dipcaller
from memebot import sales as S
from memebot.solkeys import b58decode, b58encode, find_program_address
from memebot.telegram import split_message

REAL = json.loads(Path(__file__).with_name("token_sale.json").read_text(encoding="utf-8"))
HOUR, START = 3600, 1_800_000_000
MARK = {b58encode(hashlib.sha256(f"account:{x}".encode()).digest()[:8]): x for x in ("Launch", "FundingRecord")}


def address(n: int) -> str:
    return b58encode(bytes([7] * 31 + [n]))


class Sale:
    """A sale as the program on the blockchain runs it: payments, the end, the shares by dollars and time."""

    def __init__(self, n=1, least=50_000, hours=24, money=S.USDC, name=("Mori Finance", "MORI"), late=0, team=2):
        self.key, self.mint, self.least, self.money, self.name = address(n), address(100 + n), least, money, name
        self.end, self.late, self.team, self.accept = START + hours * HOUR, late, team, least
        self.trading, self.paid, self.changed = self.end + 600, {}, None

    def pay(self, who, dollars, hours=0.0):
        self.paid.setdefault(who, []).append((START + hours * HOUR, dollars))

    def crowd(self, n, dollars, hours=0.0):
        for k in range(n):
            self.pay(f"{hours}-{k}", dollars, hours)

    def total(self, now):
        return sum(d for q in self.paid.values() for t, d in q if t <= now)

    def state(self, now):
        if self.changed is not None:
            return self.changed
        if now < START:
            return S.PREPARED
        if now < self.end:
            return S.LIVE
        if self.total(now) < self.least:
            return S.CANCELLED
        return S.COMPLETE if now >= self.trading else S.CLOSED

    def weight(self, q, until):
        return sum(d * max(0, until - max(t, START + self.late)) for t, d in q)

    def account(self, now) -> bytes:
        def maybe(form, x):
            return b"\0" if x is None else b"\1" + struct.pack("<" + form, x)
        state, key = self.state(now), bytes(range(32))
        done = state == S.COMPLETE
        b = hashlib.sha256(b"account:Launch").digest()[:8] + b"\xff"
        b += struct.pack("<QQI", int(self.least * 1e6), 2_000_000_000, self.team) + key * self.team + key + key + b"\xfe"
        b += key + key + b58decode(self.mint) + b58decode(self.money)
        b += maybe("q", START if state != S.PREPARED else None) + maybe("q", self.end if state >= S.CLOSED else None)
        b += struct.pack("<QBQI", int(self.total(now) * 1e6), state, 5, self.end - START)
        b += (b"\1" + key) * 2 if done else b"\0\0"
        b += key + struct.pack("<QB", 12_900_000_000_000, 18) + key
        b += struct.pack("<QQ", int(self.accept * 1e6) if done else 0, 0) + b"\0" + b"\0"
        b += maybe("q", self.trading if done else None) + b"\0" + struct.pack("<I", self.late) + b"\0" + bytes(8)
        return b.ljust(793, b"\0")

    def records(self, now) -> list:
        """Like the program: dollars x seconds are only counted up to a person's last payment."""
        all_, out = sum(self.weight(q, self.end) for q in self.paid.values()), []
        for q in self.paid.values():
            q = [x for x in q if x[0] <= now]
            if q:
                last, dollars = int(q[-1][0]), sum(d for _, d in q)
                got = self.accept * self.weight(q, self.end) / all_ if self.state(now) == S.COMPLETE else 0
                b = hashlib.sha256(b"account:FundingRecord").digest()[:8] + b"\xff" + bytes(32) + b58decode(self.key)
                b += struct.pack("<Q", int(dollars * 1e6)) + b"\0\0" + struct.pack("<Q", int(got * 1e6))
                out.append(b + int(self.weight(q, last) * 1e6).to_bytes(16, "little") + struct.pack("<q", last))
        return out


class Answer:
    def __init__(self, x=None, status=200, headers=None):
        self.x, self.status_code, self.headers = x, status, headers or {}

    def json(self):
        if self.x is None:
            raise ValueError
        return self.x


class Chain:
    """Solana's public node, up to one moment."""

    def __init__(self, *sales):
        self.sales, self.now, self.trouble, self.asked = list(sales), 0, [], []

    def post(self, url, json, timeout):
        self.asked.append(json["method"])
        if self.trouble:
            x = self.trouble.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        if json["method"] == "getAccountInfo":
            for s in self.sales:
                seeds = [b"metadata", b58decode(S.METADATA), b58decode(s.mint)]
                if s.name and b58encode(find_program_address(seeds, b58decode(S.METADATA))[0]) == json["params"][0]:
                    b = bytes(65) + b"".join(struct.pack("<I", 32) + x.encode().ljust(32, b"\0") for x in s.name)
                    return Answer({"result": {"value": {"data": [base64.b64encode(b).decode(), "base64"]}}})
            return Answer({"result": {"value": None}})
        program, q = json["params"]
        kind, out = MARK[q["filters"][0]["memcmp"]["bytes"]], []
        for s in self.sales if program == S.PROGRAMS[0] else []:
            if kind == "Launch":
                out.append((s.key, s.account(self.now)))
            elif q["filters"][1]["memcmp"] == {"offset": 41, "bytes": s.key}:
                out += [("x", b) for b in s.records(self.now)]
        return Answer({"result": [{"pubkey": k, "account": {"data": [base64.b64encode(b).decode(), "base64"]}}
                                  for k, b in out]})


class Offers:
    """Jupiter's offers for the coins, in dollars per coin."""
    def __init__(self):
        self.px, self.asked = 0.01, []

    def offer(self, give, get, amount, tries=2):
        self.asked.append((give, get, amount))
        return int(amount * self.px) if self.px else None


class World:
    def __init__(self, *sales, path=None):
        self.chain, self.sent, self.path, self.swaps = Chain(*sales), [], path, Offers()
        self.start()

    def start(self):
        self.bot = S.TokenSales(send=self.sent.append, path=self.path, node=S.Node(self.chain, pause=0),
                                swaps=self.swaps)

    def at(self, hours: float) -> list:
        """The new messages of a look at this moment."""
        self.chain.now = START + hours * HOUR
        n = len(self.sent)
        self.bot.check(self.chain.now)
        assert all(len(split_message(x)) == 1 for x in self.sent)
        return self.sent[n:]


def test_reads_a_real_sale():
    s = S.read_sale(base64.b64decode(REAL["account"]))
    assert s == dict(least=30_000, mint="SLikDLuE69BG8ybRLQ6fZDwptkJX8evKqJ7F7dFmeta", dollars=True, start=1797879625,
                     paid=396_374.63, state=S.COMPLETE, end=1798052461, counts=1797879625, accepted=30_000,
                     trading=1798052665)

    class Slik:
        def post(self, url, json, timeout):
            rows = [bytes(9) + bytes(32) + b58decode(REAL["key"]) + struct.pack("<QBBQ", p, 0, 0, a)
                    + int(w).to_bytes(16, "little") + struct.pack("<q", t) for p, a, w, t in REAL["people"]]
            return Answer({"result": [{"pubkey": "x", "account": {"data": [base64.b64encode(b).decode()]}}
                                      for b in rows]})
    people = S.Node(Slik()).people(REAL["key"], s | {"program": S.PROGRAMS[0]})
    assert len(people) == 90
    assert sum(p for p, _, _ in people) == pytest.approx(s["paid"])
    assert sum(a for _, a, _ in people) == pytest.approx(s["accepted"], abs=0.01)
    # the sale wanted 30,000 dollars; the money that was in for the whole time would have got more of it
    assert all(0 <= w <= p * (s["end"] - s["start"]) * 1.0001 for p, _, w in people)
    assert S.TokenSales.wanted(s, people)


@pytest.mark.parametrize("team,late", [(0, 0), (10, 3600)])
def test_reads_every_form_of_an_account(team, late):
    s = Sale(team=team, late=late)
    s.crowd(3, 1000)
    x = S.read_sale(s.account(START - 5))
    assert (x["state"], x["start"], x["end"], x["accepted"], x["trading"]) == (S.PREPARED, 0, 0, 0, 0)
    x = S.read_sale(s.account(START + 5))
    assert (x["state"], x["start"], x["end"], x["counts"], x["paid"]) == (S.LIVE, START, s.end, START + late, 3000)
    x = S.read_sale(s.account(s.end + 5))
    assert x["state"] == S.CANCELLED
    with pytest.raises((IndexError, struct.error)):
        S.read_sale(s.account(START)[:300])


def test_call_when_people_paid_in_three_times_the_least():
    s = Sale()
    s.crowd(29, 5000)                                    # 145,000 dollars = 2.9 times
    s.crowd(1, 5000, hours=5)
    w = World(s)
    assert w.at(1) == [] and w.at(4.5) == []
    text, = w.at(5)
    assert "TOKEN SALE: Mori Finance ($MORI)" in text and "3.0 times the $50,000" in text and "(30 people)" in text
    assert s.mint in text and "metadao.fi" in text and "backable.biz" in text and "$0.005000 each" in text
    assert "can't take it back before the end" in text and "some countries" in text and "practice first" in text
    assert w.at(6) == [] and w.at(23) == []              # one call per sale


def test_not_called():
    def sent(hours=5.0, n=40, dollars=5000, big=0, **q):
        s = Sale(**q)
        s.crowd(n, dollars)
        if big:
            s.crowd(3, big, hours=0.1)
        return World(s).at(hours)
    assert sent()
    assert not sent(n=19, dollars=20_000)                # 19 people
    assert not sent(n=30, dollars=1000, big=100_000)     # three big wallets paid in most of it
    assert sent(n=30, dollars=1700, big=100_000)
    assert not sent(hours=0.4) and sent(hours=0.5)       # the first 2% of the time
    assert sent(hours=23.4) and not sent(hours=23.6)     # too late to join
    assert not sent(least=9_000)                         # somebody's test
    assert not sent(money=address(99))                   # not for dollars
    assert not sent(hours=-1) and not sent(hours=25)


def test_pays_in_so_much_that_a_tenth_ends_up_in_the_coin():
    s = Sale(least=20_000)
    s.crowd(40, 2000)
    w = World(s)
    text, = w.at(12)
    sale, people = S.read_sale(s.account(w.chain.now)), S.Node(w.chain, pause=0).people(s.key, S.read_sale(
        s.account(w.chain.now)) | {"program": S.PROGRAMS[0]})
    most = w.bot.most(sale, people, 1000, w.chain.now)
    # 80,000 dollars were in for 24 hours: of 1,000 dollars for 12 hours 124 are accepted, and of 804 dollars 100
    assert most == pytest.approx(0.804, abs=0.001) and "at most 80%</b>" in text
    assert w.bot.lots[s.key]["paid"] == 804 and w.bot.cash == 196
    assert "About $10 of every $100 buys coins at $0.002000 each" in text      # 12.5 by dollars and time, times 0.8
    s.crowd(400, 2000)                                   # so many people that all of the money may be paid in
    w = World(s)
    assert "at most 100%</b>" in w.at(12)[0] and w.bot.lots[s.key]["paid"] == 1000


def test_whole_sale_with_restarts(tmp_path):
    """The practice money gets what a person gets who paid in the same money at the same time."""
    s = Sale(least=20_000)
    s.crowd(40, 2000)
    s.pay("twin", 804, hours=12)
    w = World(s, path=str(tmp_path / "sales.json"))
    assert len(w.at(12)) == 1
    s.crowd(20, 3000, hours=15)                          # more people join after the call
    w.start()
    assert w.at(13) == [] and w.at(24.1) == []           # over, but not trading yet
    text, = w.at(24.5)
    twin = s.accept * 804 * 12 / sum(s.weight(q, s.end) / HOUR for q in s.paid.values())
    lot = w.bot.lots[s.key]
    twin *= lot["paid"] / 804                            # it paid in 808 dollars, because the twin did, too
    assert lot["usd"] == pytest.approx(twin, rel=1e-3) and 70 < twin < 80
    assert w.bot.cash == pytest.approx(1000 - twin, rel=1e-3) and w.bot.worth() == pytest.approx(1000)
    assert "trading has started" in text and S.clock(s.trading + 24 * HOUR) in text and f"${lot['usd']:,.2f}" in text
    w.start()
    w.swaps.px = 0.003                                   # bought at 0.002
    assert w.at(48) == [] and "sell on" in w.bot.status()
    text, = w.at(48.2)
    assert w.swaps.asked == [(s.mint, S.USDC, lot["tokens"])] and lot["tokens"] == int(lot["usd"] / 0.002 * 1e6)
    assert "✅ <b>24 hours are over: sell $MORI now</b>" in text and "+50.0%" in text and s.mint in text
    assert w.bot.cash == pytest.approx(1000 + twin / 2, rel=1e-3) and not w.bot.lots
    w.start()
    assert w.at(49) == [] and "1 of 1 won" in w.bot.status() and "Mori Finance: +50.0%" in w.bot.status()


def test_sale_made_longer():
    s = Sale()
    s.crowd(40, 5000)
    w = World(s)
    w.at(5)
    s.end += 24 * HOUR
    s.trading += 24 * HOUR
    assert w.at(25) == [] and S.clock(s.end) in w.bot.status()
    assert "trading has started" in w.at(48.5)[0]


def test_nearly_everything_accepted():
    s = Sale(least=20_000)
    s.crowd(40, 2000)
    s.accept = 80_000
    w = World(s)
    w.at(12)
    w.at(24.5)
    lot = w.bot.lots[s.key]
    assert lot["price"] == 0.008 and lot["usd"] == pytest.approx(804)


def test_cancelled_sale_gives_the_money_back():
    s = Sale()
    s.crowd(40, 5000)
    w = World(s)
    w.at(5)
    s.changed = S.CANCELLED
    text, = w.at(25)
    assert "was cancelled" in text and w.bot.cash == 1000 and not w.bot.lots
    assert w.at(26) == [] and "cancelled, money back" in w.bot.status()


def test_bot_was_off(tmp_path):
    s = Sale()
    s.crowd(40, 5000)
    w = World(s, path=str(tmp_path / "sales.json"))
    w.at(5)
    w.start()
    text, = w.at(60)                                     # trading started a day and a half ago
    assert "It was time to sell $MORI" in text and not w.bot.lots
    w = World(s)
    assert w.at(60) == [] and not w.bot.last             # all of it happened while it was off


def test_jupiter_silent():
    s = Sale()
    s.crowd(40, 5000)
    w = World(s)
    w.at(5)
    w.at(24.5)
    w.swaps.px = None
    assert w.at(48.2) == [] and w.at(48.9) == [] and w.bot.lots       # tries again every minute
    text, = w.at(49.3)
    assert "-2.0%" in text and not w.bot.lots


def test_two_sales_share_the_money():
    a, b = Sale(1, name=("First", "ONE")), Sale(2, name=("Second", "TWO"))
    a.crowd(100, 10_000)
    b.crowd(100, 2_000)
    w = World(a, b)
    first, second = w.at(3)                              # the one that more people want comes first
    assert "First" in first and "Second" in second
    assert [x["name"] for x in w.bot.lots.values()] == ["First"] and w.bot.cash == 0 and w.bot.worth() == 1000
    assert "Second: called, but the practice account had no free money" in w.bot.status()
    a.crowd(40, 2_000)                                   # nobody is called twice, whatever comes in later
    assert w.at(4) == [] and set(w.bot.last) == {a.key, b.key}


def test_strange_names():
    s = Sale(name=("<b>x</b> & a very long name", "$&<i>"))
    s.crowd(40, 5000)
    w = World(s)
    text, = w.at(5)
    assert "&lt;b&gt;x&lt;/b&gt; &amp; a very long name ($$&amp;&lt;i&gt;)" in text
    s.name = None                                        # no name: the start of its address
    w = World(s)
    assert f"TOKEN SALE: {s.mint[:6]} (${s.mint[:6]})" in w.at(5)[0]


def test_status_and_commands():
    s = Sale()
    s.crowd(20, 5000)
    w = World(s)
    assert "Loading" in w.bot.status()
    w.at(3)
    text = w.bot.status()
    assert "Mori Finance: 2.0 times the $50,000 it needs" in text and "3 times = a call" in text
    s.crowd(20, 5000, hours=3)
    w.at(4)
    assert "(called)" in w.bot.status() and "paid in, the sale ends on" in w.bot.status()
    w.at(30)
    assert "No sale is running" in w.bot.status()
    assert "$500.00" in w.bot.command("reset 500") or "$500" in w.bot.command("reset 500")
    assert not w.bot.lots and w.bot.cash == 500 and s.key in w.bot.last
    assert "Start with /sales on" in w.bot.command("off") and not w.bot.on
    assert w.bot.command("on") and w.bot.on
    assert "Use /sales" in w.bot.command("what")


def test_looks_every_ten_minutes():
    w = World(Sale())
    w.at(1)
    n = len(w.chain.asked)
    assert not w.bot.check(w.chain.now + 60) and len(w.chain.asked) == n
    assert w.bot.check(w.chain.now + 600)


def test_node_in_trouble():
    chain = Chain(Sale())
    node = S.Node(chain, pause=0)
    chain.trouble = [Answer(status=429, headers={"retry-after": "10"}), requests.ConnectionError()]
    assert len(node.sales()) == 1
    chain.trouble = [Answer({"error": {"message": "too much"}})] * 3
    with pytest.raises(ConnectionError, match="too much"):
        node.sales()
    chain.trouble = [Answer(status=503)] * 3
    assert node.name(chain.sales[0].mint) is None        # a name isn't worth stopping for
    w = World(Sale())
    w.bot.problem = "ConnectionError: Solana: HTTP 503"
    assert "It keeps trying" in w.bot.status()


def test_broken_file(tmp_path):
    p = tmp_path / "sales.json"
    p.write_text("{", encoding="utf-8")
    w = World(Sale(), path=str(p))
    assert w.bot.cash == 1000 and (tmp_path / "sales.json.bad").exists()


def test_in_the_dip_caller():
    assert "/sales" in dipcaller.HELP and "sales" in [x for x, _ in dipcaller.MENU]
    assert len(dipcaller.HELP) < 4000
