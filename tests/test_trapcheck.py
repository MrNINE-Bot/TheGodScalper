"""Trap check: real answers about real coins are read correctly, and each combination of signs gets its verdict."""
import base64
import json
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from memebot import bot as botmod
from memebot import dipcaller, safety, sales
from memebot import trapcheck as T
from memebot.bot import Bot
from memebot.config import Config, SafetyConfig
from memebot.dexscreener import PairSnapshot
from memebot.pumpfun import PUMP_PROGRAM, curve_address
from memebot.safety import SafetyChecker
from memebot.sales import Node
from memebot.telegram import Telegram, plain

REAL = json.loads(Path(__file__).with_name("trap_coins.json").read_text(encoding="utf-8"))
NOW = REAL["now"]
COINS = ("trap", "normal", "bonk", "busy")
TRAP, NORMAL, BONK, BUSY = (REAL[k]["mint"] for k in COINS)
HOUR = 3600


class Answer:
    headers = {}

    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def json(self):
        return self.data


class Web:
    """DexScreener, GeckoTerminal and RugCheck, with the answers they gave about four coins."""

    def __init__(self, down=(), candles=None, risks=None, pairs=None):
        self.down, self.candles, self.risks, self.pairs = down, candles, risks, pairs
        self.asked = []

    def get(self, url, params=None, timeout=None):
        self.asked.append(url)
        if any(x in url for x in self.down):
            return Answer({}, 429)
        coins = [REAL[k] for k in COINS]
        last = url.split("?")[0].rstrip("/").split("/")
        if "/tokens/v1/solana/" in url:
            found = [c for c in coins if c["mint"].lower() == last[-1].lower()]
            return Answer(self.pairs if self.pairs is not None else found[0]["pairs"] if found else [])
        if "/latest/dex/pairs/" in url:
            found = [p for c in coins for p in c["pairs"] if p["pairAddress"].lower() == last[-1].lower()]
            return Answer({"pairs": found or None})
        if "/ohlcv/hour" in url:
            found = [c for c in coins if c["pairs"][0]["pairAddress"] == last[-3]]
            rows = self.candles if self.candles is not None else found[0]["candles"]
            return Answer({"data": {"attributes": {"ohlcv_list": rows}}})
        found = [c for c in coins if c["mint"] == last[-3]]
        return Answer({"risks": self.risks if self.risks is not None else found[0]["risks"] if found else None})


class Chain:
    """Solana's node: a coin's account on pump.fun, its transactions there, and those of the shares of its pool.

    signatures: other ones, newest first. The one called "move" is the move to PumpSwap.
    forgetful: it has forgotten the move, or ("start") only the coin's creation.
    """
    URL = "a free node"

    def __init__(self, account="real", signatures=None, shares=None, forgetful=""):
        self.account, self.signatures, self.shares, self.forgetful = account, signatures, shares, forgetful
        self.asked = []
        self.curves = {curve_address(REAL[k]["mint"]): REAL[k] for k in COINS}
        self.pools = {T.shares_address(REAL[k]["mint"]): REAL[k] for k in COINS}

    def ask(self, method, *params):
        self.asked.append(method)
        if method == "getAccountInfo":
            return {"value": self.curves[params[0]]["account"] if self.account == "real" else self.account}
        if method == "getSignaturesForAddress":
            if params[0] in self.pools:
                q = self.pools[params[0]]["shares"] if self.signatures is None else [
                    x for x in self.signatures if x[0] == "move"]
                q = q if self.shares is None else self.shares
            else:
                q = self.curves[params[0]]["signatures"] if self.signatures is None else self.signatures
            q = [{"signature": s, "blockTime": t, "err": {"x": 1} if bad else None} for s, t, bad in q]
            if "before" in params[1]:
                q = q[[x["signature"] for x in q].index(params[1]["before"]) + 1:]
            return q[:params[1]["limit"]]
        known = [c["move"] for c in self.curves.values() if "move" in c and c["shares"][-1][0] == params[0]]
        first = {(self.signatures or c.get("signatures") or [[""]])[-1][0] for c in self.curves.values()}
        keys, signed = {"accountKeys": list(self.curves), "writable": [], "readonly": []}, 1
        if known:
            keys = known[0]
        elif params[0] in first and params[0] != "move" and self.forgetful != "start":      # the coin signs its creation
            keys, signed = keys | {"accountKeys": ["maker"] + [REAL[k]["mint"] for k in COINS]}, 1 + len(COINS)
        if self.forgetful is True:
            keys = {"accountKeys": ["somebody"], "writable": [], "readonly": []}
        return {"transaction": {"message": {"accountKeys": keys["accountKeys"],
                                            "header": {"numRequiredSignatures": signed}}},
                "meta": {"loadedAddresses": {k: keys[k] for k in ("writable", "readonly")}}}


class Down:
    def ask(self, *a):
        raise ConnectionError("Solana: HTTP 429")


def check(mint=TRAP, web=None, chain=None):
    t = T.TrapCheck(session=web or Web(), node=chain or Chain(), clock=lambda: NOW)
    return plain(t.check(mint))


def curve(complete=True, left=0):
    raw = b"\0" * 8 + struct.pack("<5Q", 10**15, 3 * 10**10, left, 0, 10**15) + bytes([complete])
    return {"owner": PUMP_PROGRAM, "data": [base64.b64encode(raw).decode(), "base64"]}


def line(step=0.01, n=14):
    return [[(NOW // HOUR - k) * HOUR, 1, 1, 1, (1 + step) ** -k, 5] for k in range(n)]


def wild(n=14):
    return [[(NOW // HOUR - k) * HOUR, 1, 1, 1, 1 + 0.1 * (k % 2), 5] for k in range(n)]


# ---- what is read out of a message ----
def test_addresses_and_links():
    assert T.addresses(TRAP) == [TRAP]
    assert T.addresses(f"look at this!!! ({TRAP}), 100x") == [TRAP]
    assert T.addresses(f"https://pump.fun/coin/{TRAP}?tab=trades") == [TRAP]
    assert T.addresses(f"https://jup.ag/swap?sell={T.SOL_MINT}&buy={TRAP}") == [TRAP]
    assert T.addresses(f"https://gmgn.ai/sol/token/abc_{TRAP}") == [TRAP]
    pool = REAL["trap"]["pairs"][0]["pairAddress"]
    assert T.addresses(f"https://dexscreener.com/solana/{pool.lower()}") == [pool.lower()]
    assert T.addresses(f"{TRAP} or {NORMAL} or {TRAP}") == [TRAP, NORMAL]


def test_no_address():
    for x in ("", None, "gm", "what do you think about TROLL?", "https://example.com/a/b", "5" * 88, T.USDC):
        assert T.addresses(x) == []


def test_straight_line():
    up = [1.01 ** k for k in range(20)]
    assert T.straight(up) == {"up": 12, "line": True}
    assert T.straight(up[:12]) is None                                  # 11 steps only: too young
    assert T.straight([0.0] + up[:12]) is None
    one = up[:-1] + [up[-2] * 0.995]
    assert T.straight(one) == {"up": 11, "line": True}
    assert not T.straight(up[:-1] + [up[-2] * 0.98])["line"]            # an hour with -2%
    assert not T.straight(one[:-1] + [one[-2] * 0.995] * 2)["line"]
    assert not T.straight([1.001 ** k for k in range(20)])["line"]      # +1.2% together: that's nothing
    assert T.straight([1, 2] * 10) == {"up": 6, "line": False}


def test_short_numbers():
    assert [T.short(x) for x in (407339389, 1314828, 122565, 1500, 62.4, 2.5e9, 0)] == [
        "$407M", "$1.3M", "$123k", "$1.5k", "$62", "$2.5B", "$0"]


# ---- real coins ----
def test_real_trap():
    text = check()
    assert text.startswith("🚨 TRAP: don't buy United States Federal Fund ($USFF)")
    assert "bought the whole coin alone, in the same second it was created" in text
    assert "climbs in a straight line" in text and "19 of its biggest holders own nearly the same" in text
    assert "95% lost more than 90% within a week" in text and f"sell={TRAP}" in text
    assert "on paper, with $1.3M in its pool" in text


def test_real_normal_coin():
    text = check(NORMAL)
    assert text.startswith("✅ No sign of a trap: Pope Leo XIV Dog ($Max)")
    assert "(more than 300 transactions)" in text and "goes up and down like a normal one" in text
    assert "That doesn't make it a good buy" in text and "jup.ag" not in text


def test_real_coin_from_elsewhere():
    """Somebody once sent money to the address that BONK would have on pump.fun: that isn't a pump.fun coin."""
    assert REAL["bonk"]["account"]["owner"] != PUMP_PROGRAM
    chain = Chain()
    text = check(BONK, chain=chain)
    assert text.startswith("✅") and "doesn't come from pump.fun" in text
    assert chain.asked == ["getAccountInfo"]


def test_link_of_a_market():
    """DexScreener's links hold the address of the market, in small letters."""
    pool = REAL["trap"]["pairs"][0]["pairAddress"].lower()
    assert check(pool) == check(TRAP)


# ---- the start ----
def life(before, after=(), move=0.0, ago=7200):
    """Transactions of a made-up coin, newest first: seconds from its creation, or (seconds, failed)."""
    t0, out = NOW - ago, []
    for name, q in (("a", before), ("move", [move]), ("z", after)):
        for k, x in enumerate(q):
            t, bad = x if isinstance(x, tuple) else (x, False)
            out.append([name if name == "move" else f"{name}{k}", t0 + int(t), bad])
    return out[::-1]


def test_transactions_after_the_move_dont_count():
    """A real trap that was worth 20 million SOL. It got 790 good transactions within 22 seconds, all but one after its
    move, so it looked as if many had bought it on pump.fun."""
    c = REAL["busy"]
    born, move = c["signatures"][-1][1], c["shares"][-1]
    assert sum(not bad and t - born <= 15 for _, t, bad in c["signatures"]) > 100
    t = T.TrapCheck(session=Web(), node=Chain(), clock=lambda: move[1] + 14 * HOUR)
    x = t.start(BUSY)
    assert x == {"moved": True, "alone": True, "trades": 1, "seconds": 0, "days": x["days"]} and 0.5 < x["days"] < 0.6
    text = plain(t.check(BUSY))
    assert text.startswith("🚨 TRAP: don't buy UNITED GOLD RESERVE ($AU79)") and "in the same second" in text
    assert "The blow has already come" in text and "sell now" not in text                  # $1,258 are left in its pool


def test_address_of_the_shares():
    assert T.shares_address(TRAP) == "FYNJEHzUAus1dKi47GTHkAFfyh3ab147sJ8sVYPEUjF2"
    assert T.shares_address(TRAP, bytes(32)) == T.shares_address(TRAP)                      # zeros: it trades for SOL
    assert T.shares_address(TRAP, b"\1" * 32) != T.shares_address(TRAP)


def test_failed_purchases_dont_hide_it():
    """Snipers can send thousands of purchases that fail, before and after the move."""
    after = Chain(signatures=life([0], [(3, True)] * 9000))
    assert "bought the whole coin alone" in check(chain=after)
    assert after.asked.count("getSignaturesForAddress") == 2                                # they cost no question
    before = Chain(signatures=life([0] + [(1, True)] * 2500 + [2], move=3))
    assert "alone, 2 seconds after it was created" in check(chain=before)
    assert before.asked.count("getSignaturesForAddress") == 4
    hidden = Chain(signatures=life([0] + [(1, True)] * 9000, move=2))
    text = check(chain=hidden, web=Web(candles=wild(), risks=[]))
    assert text.startswith("✅") and "thousands of failed transactions hide its beginning" in text
    assert hidden.asked.count("getSignaturesForAddress") == 1 + T.PAGES


def test_many_purchases():
    chain = Chain(signatures=life([k // 5 for k in range(4000)], move=900))
    assert "(more than 300 transactions)" in check(NORMAL, chain=chain)
    assert chain.asked == ["getAccountInfo", "getSignaturesForAddress", "getTransaction", "getSignaturesForAddress"]


def test_few_purchases_but_not_at_once():
    """A coin that a few people bought slowly."""
    chain = Chain(signatures=life([600 * k for k in range(12)], move=7000, ago=90_000))
    text = check(chain=chain, web=Web(candles=wild(), risks=[]))
    assert text.startswith("✅") and "(12 transactions)" in text


def test_bundle_in_a_few_seconds():
    for before, move, words in (([k // 4 for k in range(12)], 2, "alone, 2 seconds after it was created"),
                                ([0, 1], 30, "alone, 1 second after it was created"),     # and a slow move
                                ([0], 0, "alone, in the same second it was created")):
        assert words in check(chain=Chain(signatures=life(before, move=move)))
    # nothing before the move, not even its creation: this node has forgotten it, or doesn't know the move yet
    text = check(chain=Chain(signatures=life([], move=0)), web=Web(candles=wild(), risks=[]))
    assert text.startswith("❓") and "node didn't answer" in text


def test_sold_out_faster_than_people_can_click():
    """Many transactions within seconds: that isn't a crowd, but it isn't proven that they are all its maker's."""
    chain = Chain(signatures=life([k // 30 for k in range(100)], move=4))
    text = check(chain=chain, web=Web(candles=wild(), risks=[]))
    assert text.startswith("⚠️ Careful") and "sold out 3 seconds after it was created, in 100 transactions" in text
    assert "traded by many" not in text and checker(chain).crowd(TRAP)[0]
    slow = Chain(signatures=life([k for k in range(100)], move=100))
    assert "traded by many on pump.fun before its move to PumpSwap (100 transactions)" in check(
        chain=slow, web=Web(candles=wild(), risks=[]))


def test_old_survivor_is_only_a_warning():
    chain = Chain(signatures=life([0], ago=40 * 86400))
    text = check(chain=chain, web=Web(candles=wild(), risks=[]))
    assert text.startswith("⚠️ Careful with") and "40 days ago" in text and "TRAP" not in text and "blow" not in text
    assert check(chain=chain).startswith("🚨")                           # but the line and the holders are enough
    dead = REAL["trap"]["pairs"][0] | {"marketCap": 1300, "liquidity": {"usd": 1250.0}}
    for pairs in ([dead], []):                                          # DexScreener forgets dead coins after a while
        text = check(chain=chain, web=Web(candles=wild(), risks=[], pairs=pairs))
        assert text.startswith("🚨 TRAP") and "The blow has already come" in text and "exception" not in text
    new = check(chain=Chain(signatures=life([0], ago=60)), web=Web(candles=[], risks=[], pairs=[]))
    assert new.startswith("🚨 TRAP") and "blow has" not in new             # DexScreener doesn't know it yet


def test_moved_elsewhere():
    """Before March 2025 the coins moved to Raydium, so there are no shares of a PumpSwap pool."""
    text = check(NORMAL, chain=Chain(shares=[]))
    assert text.startswith("✅") and "It didn't move from pump.fun to PumpSwap like the coins of today" in text


def test_a_node_that_forgets():
    """Some free nodes only know the last day: then the shares' first transaction isn't the move, or what they show
    before the move doesn't go back to the coin's creation."""
    for coin, forgetful in ((NORMAL, True), (TRAP, True), (TRAP, "start")):
        text = check(coin, chain=Chain(forgetful=forgetful), web=Web(candles=wild(), risks=[]))
        assert text.startswith("❓") and "couldn't see who bought it first" in text


def test_the_next_node_is_asked():
    class Broken(Chain):
        def ask(self, method, *params):
            self.asked.append(method)
            raise ConnectionError("Solana: HTTP 429")
    t = T.TrapCheck(clock=lambda: NOW)
    for bad in (Broken(), Chain(shares=[]), Chain(forgetful=True), Chain(forgetful="start")):
        good = Chain()
        t.nodes = [bad, good]
        assert t.start(TRAP)["alone"] is True and bad.asked and good.asked
        t.nodes = [good, bad]
        bad.asked.clear()
        assert t.start(TRAP)["alone"] is True and not bad.asked
    t.nodes = [Chain(shares=[]), Broken()]                              # nobody knows: that isn't "moved elsewhere"
    with pytest.raises(ConnectionError):
        t.start(TRAP)


def test_which_nodes(monkeypatch):
    urls = [n.URL for n in T.nodes("https://my.node/?api-key=SECRET")]
    assert urls == ["https://my.node/?api-key=SECRET", T.QUICK_NODE, Node.URL]
    assert [n.URL for n in T.nodes()] == [n.URL for n in T.nodes(Node.URL)] == [T.QUICK_NODE, Node.URL]
    asked, waited = [], []
    monkeypatch.setattr(sales.time, "sleep", waited.append)

    class Web429:
        def post(self, url, timeout, **kw):
            asked.append((url, timeout))
            return Answer({}, 429)
    for n in T.nodes("https://my.node/?api-key=SECRET", Web429())[:2]:
        with pytest.raises(ConnectionError) as e:
            n.ask("getHealth")
        assert "SECRET" not in str(e.value)
    assert asked == [("https://my.node/?api-key=SECRET", 8)] * 2 + [(T.QUICK_NODE, 8)] * 2
    assert waited == [1, 1]


def test_a_node_that_turns_us_away_gets_a_rest(monkeypatch):
    now, asked, status = [NOW], [], [403]

    class Web:
        def post(self, url, **kw):
            asked.append(url)
            return Answer({"result": 5}, status[0])
    monkeypatch.setattr(T, "time", SimpleNamespace(time=lambda: now[0], sleep=time.sleep))
    monkeypatch.setattr(sales.time, "sleep", lambda s: None)
    monkeypatch.setattr(T.QuickNode, "resting", {})
    for k in range(3):                                                  # also for the next look-up
        with pytest.raises(ConnectionError):
            T.QuickNode(T.QUICK_NODE, Web()).ask("getHealth")
    assert len(asked) == 2 and T.QuickNode("https://my.node", Web()).URL not in T.QuickNode.resting
    now[0] += T.QuickNode.REST
    status[0] = 200
    assert T.QuickNode(T.QUICK_NODE, Web()).ask("getHealth") == 5
    status[0] = 429                                                     # only busy: ask again
    for k in range(3):
        with pytest.raises(ConnectionError):
            T.QuickNode(T.QUICK_NODE, Web()).ask("getHealth")
    assert len(asked) == 2 + 1 + 6


def test_solanas_own_node_gets_fewer_questions():
    """It remembers everything, but takes 5 seconds or more for each look at an old coin."""
    for coin, alone, more in ((NORMAL, False, []), (TRAP, True, ["getTransaction"])):
        chain = Chain()
        chain.URL = Node.URL
        assert T.TrapCheck(node=chain, clock=lambda: NOW).start(coin)["alone"] is alone
        assert chain.asked == ["getAccountInfo"] + ["getSignaturesForAddress"] * (len(chain.asked) - 1 - len(more)) + more
        assert len(chain.asked) <= 4


def test_the_known_move_saves_questions():
    """The dip caller sees the move itself. Then one question is enough for a normal coin, two for a trap."""
    for coin, alone, n in ((NORMAL, False, 1), (TRAP, True, 2), (BUSY, True, 2)):
        chain = Chain()
        move = REAL[COINS[(TRAP, NORMAL, BONK, BUSY).index(coin)]]["shares"][-1][0]
        x = T.TrapCheck(node=chain, clock=lambda: NOW).start(coin, move, T.FEW)
        assert x["alone"] is alone and len(chain.asked) == n


def test_still_on_pumpfun():
    text = check(chain=Chain(account=curve(False, left=793_100_000 * 10**6 * 3 // 4)))
    assert text.startswith("🥚 United States Federal Fund ($USFF) is still on pump.fun (25% sold)")


# ---- the other signs without the first ----
@pytest.mark.parametrize("candles,risks,head", [
    (line(), [{"name": "High holder correlation", "value": "(12)", "level": "warn"}], "🚨 TRAP"),
    (line(), [], "⚠️ Careful"),
    (wild(), [{"name": "High holder correlation", "value": "(12)", "level": "warn"}], "⚠️ Careful"),
    (wild(), [{"name": "Freeze Authority still enabled", "value": "", "level": "danger"}], "⚠️ Careful"),
    (wild(), [{"name": "Copycat token", "value": "", "level": "warn"}], "✅ No sign"),
    (line(n=8), [], "✅ No sign")])
def test_verdicts(candles, risks, head):
    text = check(NORMAL, web=Web(candles=candles, risks=risks))
    assert text.startswith(head)
    assert ("12 of its biggest" in text) == any(x["value"] == "(12)" for x in risks)
    assert ("Freeze Authority" in text) == any(x["level"] == "danger" for x in risks)
    assert ("68 coins" in text) == (head == "🚨 TRAP") and ("younger than 12 hours" in text) == (len(candles) < 13)


def test_hours_without_trades_keep_the_price():
    now = NOW // HOUR
    rows = [[(now - k) * HOUR, 1, 1, 1, 2.0 if k > 5 else 3.0, 1] for k in (14, 9, 5, 0)]
    t = T.TrapCheck(session=Web(candles=rows), node=Chain(), clock=lambda: NOW)
    closes = t.closes(REAL["trap"]["pairs"][0]["pairAddress"])
    assert closes == [2.0] * 9 + [3.0] * 5                              # the hour that still runs doesn't count
    assert T.straight(closes) == {"up": 1, "line": False}


def test_collapsed_coin():
    pair = REAL["trap"]["pairs"][0] | {"priceChange": {"h24": -99.97}}
    assert "It has already lost 100% within 24 hours" in check(web=Web(pairs=[pair]))


def test_names_cant_break_the_message():
    pair = REAL["normal"]["pairs"][0]
    pair = pair | {"baseToken": pair["baseToken"] | {"name": "<b>&" * 30, "symbol": "<i>"}}
    text = T.TrapCheck(session=Web(pairs=[pair]), node=Chain(), clock=lambda: NOW).check(NORMAL)
    assert "&lt;b&gt;&amp;" in text and text.count("<b>") == 1 and len(text) < 1500


# ---- somebody doesn't answer ----
def test_node_down():
    text = check(chain=Down())
    assert text.startswith("🚨") and "bought" not in text.split("Of 68")[0]      # the other two signs are enough
    text = check(NORMAL, chain=Down())
    assert text.startswith("❓ I can't tell yet") and "Ask me again in a minute" in text and "good buy" not in text


def test_others_down():
    text = check(web=Web(down=("geckoterminal", "rugcheck")))
    assert text.startswith("🚨") and "straight" not in text
    text = check(NORMAL, web=Web(down=("geckoterminal", "rugcheck")))
    assert text.startswith("✅") and "couldn't read the chart" in text and "RugCheck doesn't answer" in text


def test_unknown_coin():
    nobody = "7" * 43
    assert T.is_address(nobody) and not T.is_address("0" * 43) and not T.is_address("l" * 40)
    text = check(nobody, web=Web(risks=[]), chain=Chain(account=None))
    assert nobody in text and "doesn't come from pump.fun" in text
    assert check("l" * 40) == T.NOT_FOUND


# ---- Telegram ----
class Chat:
    """Telegram, with a dip caller's trap check behind it."""

    def __init__(self, web=None):
        self.sent, self.tg = [], Telegram("TOKEN", "42", session=self)
        self.tg.send = self.sent.append
        self.trap = T.TrapCheck(self.sent.append, web or Web(), Chain(), lambda: NOW)
        self.tg.command("check")(self.trap.command)
        self.tg.on_message = self.trap.message

    def say(self, text, chat=42, **more):
        self.tg.handle_update({"update_id": 1, "message": {"chat": {"id": chat}, "text": text} | more})
        if self.trap.busy.acquire(timeout=10):          # wait for the answer
            self.trap.busy.release()
        out, self.sent[:] = [plain(x) for x in self.sent], []
        return out


def test_chat():
    c = Chat()
    for text in (f"/check {TRAP}", TRAP, f"is this good? https://pump.fun/coin/{TRAP}"):
        first, second = c.say(text)
        assert first.startswith("🔎") and second.startswith("🚨 TRAP")
    assert c.say("/check")[0].startswith("Send me a coin's address")
    assert c.say("gm") == [] and c.say(TRAP, chat=7) == []


def test_forwarded_posts():
    c = Chat()
    link = {"type": "text_link", "offset": 0, "length": 5, "url": f"https://pump.fun/coin/{TRAP}"}
    assert c.say("CHART", entities=[link])[1].startswith("🚨")
    assert c.say(None, caption=f"100x!!! {TRAP}")[1].startswith("🚨")
    assert c.say(None, caption="CHART", caption_entities=[link])[1].startswith("🚨")


def test_another_address_first():
    """A post may hold the address of a wallet, too: that isn't a coin DexScreener knows."""
    pair = REAL["trap"]["pairs"][0]["pairAddress"]
    assert c_ok(Chat().say(f"{'l' * 40} {pair}")) and c_ok(Chat().say(f"/check {'l' * 40} {TRAP}"))


def c_ok(sent):
    return len(sent) == 2 and sent[1].startswith("🚨 TRAP")


def test_one_at_a_time_and_errors():
    c = Chat()
    c.trap.busy.acquire()
    assert c.trap.command(TRAP).startswith("⏳")
    c.trap.busy.release()
    c = Chat(Web(down=("dexscreener",)))
    assert c.say(TRAP)[1].startswith("⚠️ I couldn't check it") and not c.trap.busy.locked()


def test_dip_caller_knows_it():
    assert "/check ADDRESS" in dipcaller.HELP and dipcaller.MENU[0][0] == "check"
    assert all(len(d) <= 256 for _, d in dipcaller.MENU)


def test_by_itself(monkeypatch, capsys):
    monkeypatch.setattr(T.sys, "argv", ["trapcheck"])
    T.main()
    assert "Usage" in capsys.readouterr().out
    monkeypatch.setattr(T.sys, "argv", ["trapcheck", TRAP])
    monkeypatch.setattr(T.TrapCheck, "check", lambda self, a: f"<b>{a}</b>")
    T.main()
    assert capsys.readouterr().out.strip() == TRAP


# ---- the memebot doesn't buy them ----
def checker(chain, **cfg):
    s = SafetyChecker(SafetyConfig(**cfg))
    s.trap = T.TrapCheck(node=chain, clock=lambda: NOW)
    return s


def test_memebot_skips_coins_of_their_maker():
    assert checker(Chain()).crowd(TRAP) == (False, "its maker bought the whole coin alone: a trap")
    assert checker(Chain()).crowd(BUSY)[0] is False
    assert checker(Chain()).crowd(NORMAL) == (True, "its maker wasn't the only buyer")
    few = Chain(signatures=life([10 * k for k in range(99)], move=1000))
    assert checker(few).crowd(NORMAL) == (True, "its maker wasn't the only buyer")
    assert checker(Chain()).crowd(BONK) == (True, "")                       # not from pump.fun
    assert checker(Chain(account=curve(False))).crowd(TRAP) == (True, "")   # still there: nothing to see yet
    assert checker(Down(), skip_maker_owned=False).crowd(TRAP) == (True, "")
    ok, why = checker(Down()).crowd(NORMAL)                                 # nobody answers: better not
    assert not ok and "couldn't see who bought it" in why


def test_memebot_doesnt_wait_long(monkeypatch):
    class Slow:
        def ask(self, *a):
            time.sleep(0.5)
    monkeypatch.setattr(safety, "WAIT", 0.05)
    t0 = time.time()
    assert not checker(Slow()).crowd(TRAP)[0] and time.time() - t0 < 0.3


def test_own_node_first():
    s = SafetyChecker(SafetyConfig(), rpc_url="https://my.node/?api-key=SECRET")
    assert [n.URL for n in s.trap.nodes] == ["https://my.node/?api-key=SECRET", T.QUICK_NODE, Node.URL]


@pytest.mark.parametrize("dex,alone,bought", [("pumpswap", True, False), ("pumpswap", False, True),
                                              ("pumpfun", True, True)])
def test_momentum_purchase(tmp_path, monkeypatch, dex, alone, bought):
    cfg = Config()
    cfg.execution.state_file = str(tmp_path / "s.json")
    bot, said = Bot(cfg), []
    monkeypatch.setattr(bot, "notify", said.append)
    monkeypatch.setattr(bot.safety, "is_safe", lambda t: (True, "score 1"))
    monkeypatch.setattr(bot.safety.trap, "start", lambda m, many: {"moved": True, "alone": alone, "trades": 25})
    monkeypatch.setattr(botmod, "entry_signal", lambda s, c: (True, "momentum"))
    coin = PairSnapshot(token="T1", symbol="PEPE", pair_address="P", dex=dex, quote_symbol="SOL", price_native=1e-6,
                        price_usd=1e-4, liquidity_usd=1e5, fdv=1e6, volume_m5=1, volume_h1=1, buys_m5=1, sells_m5=1,
                        change_m5=1, change_h1=1, created_at_ms=0)
    bot.look_for_entries(["T1"], {"T1": coin})
    assert ("T1" in bot.pf.positions) == bought
    assert bought or not said and bot.pf.last_exit["T1"] > 0        # no message, and not asked again for hours
    assert not bought or ("score 1, its maker wasn't the only buyer" in said[0]) == (dex == "pumpswap")


# ---- the look-up in the background, for the dip calls and the graduation picks ----
def wait_for(first, mint, seconds=5):
    end = time.monotonic() + seconds
    while first.found.get(mint) is None and time.monotonic() < end:
        time.sleep(0.01)
    return first(mint)


def buyers(chain, clock=lambda: NOW):
    return T.FirstBuyers(clock=clock, trap=lambda: T.TrapCheck(node=chain(), clock=clock))


def test_first_buyers_of_real_coins(monkeypatch):
    monkeypatch.setattr(T.FirstBuyers, "PAUSE", 0)
    first = buyers(Chain)
    for mint, who in ((TRAP, "maker"), (BUSY, "maker"), (NORMAL, "others"), (BONK, "?")):
        first(mint)
        assert wait_for(first, mint) == who
    first = buyers(Chain)
    first(TRAP, REAL["trap"]["shares"][-1][0])
    assert wait_for(first, TRAP) == "maker"


def test_first_buyers_without_an_answer(monkeypatch):
    monkeypatch.setattr(T.FirstBuyers, "PAUSE", 0)
    now, nodes, looks = [NOW], [Down()], []
    first = buyers(lambda: looks.append(1) or nodes[0], lambda: now[0])
    first(TRAP)
    assert wait_for(first, TRAP) == "?" and first(TRAP) == "?" and len(looks) == 1       # it doesn't ask all the time
    nodes[0] = Chain()
    now[0] += first.AGAIN
    first(TRAP)
    assert wait_for(first, TRAP) == "maker" and len(looks) == 2
    now[0] += 10 * first.AGAIN
    assert first(TRAP) == "maker" and len(looks) == 2                                    # that never changes


def test_first_buyers_dont_make_anybody_wait(monkeypatch):
    now, asked = [NOW], []
    monkeypatch.setattr(T.FirstBuyers, "look", lambda self, *a: asked.append(a))         # hangs: never an answer
    first = T.FirstBuyers(clock=lambda: now[0])
    assert first(TRAP, "sig") == "" and first(TRAP, "sig") == ""
    now[0] += first.PATIENCE
    assert first(TRAP, "sig") == "?" and asked == [(TRAP, "sig")]
    for k in range(first.KEEP + 5):                                                      # and it doesn't grow for ever
        first(f"coin {k}")
    assert len(first.asked) <= first.KEEP


def test_a_second_look_at_a_coin_that_just_moved(monkeypatch):
    """The move is there, but the node doesn't show anything before it yet: that isn't a maker who bought alone."""
    monkeypatch.setattr(T.FirstBuyers, "PAUSE", 0)
    chains = [Chain(signatures=life([], move=0)), Chain(signatures=life([10 * k for k in range(99)], move=1000))]
    looks = []

    class Late:
        def ask(self, method, *params):
            looks.append(method == "getSignaturesForAddress")
            return chains[min(sum(looks), 2) - 1].ask(method, *params)
    first = buyers(Late)
    first(NORMAL, "move")
    assert wait_for(first, NORMAL) == "others" and sum(looks) == 2
