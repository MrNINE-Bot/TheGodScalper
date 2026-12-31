"""Arbitrage finder: fake gaps are thrown out, real ones are worked out to the cent, and the practice money gets what a
person would have got."""
import json

import pytest

from memebot import arbitrage as A
from memebot import exchanges as E
from memebot.telegram import plain

T = 1_800_000_000.0
MINT = "0x00000000219ab540356cBB839Cbe05303d7705Fa"


class Market(E.Exchange):
    """An exchange with one offer on each side, or as many as a test wants."""
    fee = 0.001

    def __init__(self, name):
        super().__init__()
        self.name, self.px, self.bids, self.asks, self.move, self.broken = name, {}, {}, {}, {}, False
        self.reads = 0
        self.net("USDT", chain="sol", text="Es9vMFrzaCERmJfrF4H2FYD4KConKy", fee=0.5)

    def coin(self, coin, bid, ask, many=1e6, day=1e6, **net):
        self.px[coin] = E.Price(bid, ask, day)
        self.bids[coin], self.asks[coin] = [(bid, many)], [(ask, many)]
        self.net(coin, **net)

    def net(self, coin, chain="eth", text=MINT, out=True, into=True, fee=1.0, least=0.0, share=0.0):
        self.move[coin] = [E.net(chain, text, out, into, fee, least, share)]

    def prices(self):
        if self.broken:
            raise ConnectionError(f"{self.name}: HTTP 500")
        return dict(self.px)

    def coins(self):
        if self.broken:
            raise ConnectionError(f"{self.name}: HTTP 500")
        return dict(self.move)

    def book(self, coin):
        self.reads += 1
        if self.broken:
            raise ConnectionError(f"{self.name}: HTTP 500")
        return self.bids[coin], self.asks[coin]

    def link(self, coin):
        return f"https://example.com/{coin}"


@pytest.fixture
def world(tmp_path):
    a, b, sent = Market("Aa"), Market("Bb"), []
    a.coin("ABC", 0.99, 1.00)
    b.coin("ABC", 1.03, 1.04)
    f = A.Finder(send=sent.append, path=str(tmp_path / "arbitrage.json"), exchanges=[a, b])
    return a, b, f, sent


def why(f, coin="ABC"):
    return next(g.why for g in f.gaps if g.coin == coin)


# ---------- the sums ----------
def test_buy_and_sell_walk_through_the_offers():
    asks = [(1.0, 50), (1.1, 100)]
    assert A.buy(asks, 50, 0) == pytest.approx(50)
    assert A.buy(asks, 105, 0) == pytest.approx(100)             # 50 for $50 and 50 for $55
    assert A.buy(asks, 101, 0.01) == pytest.approx(50 + 50 / 1.1)     # $1 of it is the fee
    assert A.buy(asks, 161, 0) is None                           # only $160 for sale
    assert A.sell([(1.0, 50), (0.9, 100)], 100, 0.01) == (pytest.approx(95 * 0.99), 0.0)
    got, left = A.sell([(1.0, 50)], 80, 0)
    assert (got, left) == (50, 30)


def test_a_real_gap_to_the_cent(world):
    a, b, f, sent = world
    new = f.look(T)
    coins = 200 / 1.001 - 1                                      # fee of the purchase, fee for sending
    gain = coins * 1.03 * 0.999 - 200 - 0.5                      # fee of the sale, dollars back
    assert len(new) == 1 and new[0].gain == pytest.approx(gain) and new[0].usd == 200
    text = plain(sent[0])
    assert f"ABC: +${gain:.2f} with $200" in text and MINT in text and "network ETH" in text and "18 minutes" in text
    assert "1 ABC" in text and f"${200 + gain + 0.5:,.2f}" in text and "Pay at most $1.00" in text


def test_readable_numbers():
    assert [A.many(x) for x in (18250.4, 389.6, 30, 0.0305, 0.0, 1e-5)] == ["18,250", "390", "30", "0.0305", "0", "0.00001"]
    assert [A.amount(x) for x in ("$1,500", "0.5%", "x", "nan")] == [1500, 0.5, None, None]


def test_the_best_amount_not_the_biggest(world):
    a, b, f, _ = world
    a.asks["ABC"] = [(1.00, 100), (1.05, 1e6)]                   # after $100 it costs more than it brings
    f.usd = 5000
    g = f.look(T)[0]
    assert g.usd == 100 and g.pay == 1.00


def test_too_little_for_sale(world):
    a, b, f, sent = world
    a.asks["ABC"] = [(1.00, 20)]
    assert not f.look(T) and why(f) == "thin" and not sent


def test_never_more_than_buyers_want(world):
    a, b, f, _ = world
    f.least = 0.001
    b.bids["ABC"] = [(1.03, 197)]                                # nearly all the coins for $200, but not all
    assert f.look(T)[0].usd == 100


# ---------- gaps that aren't real ----------
@pytest.mark.parametrize("change, reason", [
    (lambda a, b: b.net("ABC", text="0x1234"), "other"),
    (lambda a, b: b.net("ABC", chain="bsc"), "other"),           # the same address on another network is another coin
    (lambda a, b: (a.net("ABC", text=""), b.net("ABC", text="")), "other"),     # a coin of Ethereum without an address
    (lambda a, b: a.net("ABC", out=False), "blocked"),
    (lambda a, b: b.net("ABC", into=False), "blocked"),
    (lambda a, b: b.move.pop("ABC"), "unknown"),
    (lambda a, b: b.coin("ABC", 1.03, 1.04, day=50), "dead"),
    (lambda a, b: b.coin("ABC", 1.50, 1.51), "silly"),
    (lambda a, b: a.net("ABC", fee=10), "thin"),                 # sending costs more than the gap
    (lambda a, b: a.net("ABC", share=0.05), "thin"),             # a coin that taxes every transfer
    (lambda a, b: a.net("ABC", least=5000), "thin"),             # nobody may send so few
])
def test_gaps_that_are_not_real(world, change, reason):
    a, b, f, sent = world
    change(a, b)
    assert not f.look(T) and why(f) == reason and not sent and not f.lots
    assert A.WHY[reason] in plain(f.now()) and A.WHY[reason] in plain(f.status())


def test_networks_and_addresses_have_many_names():
    assert {E.chain(x) for x in ("ERC20", "eth", "ETH")} == {"eth"}
    assert {E.chain(x) for x in ("ArbitrumOne", "ARBEVM", "arbitrum")} == {"arb"}
    assert E.chain("AVAXC-Chain") == E.chain("AVAX_C") == "avaxc" and E.chain("Some New One") == "somenewone"
    assert E.address("0x00AB") == E.address("ab") and E.address(None) == "" and E.address("0x2::sui::SUI") == ""
    names = [name for text in E.SAME.values() for name in text.split()]
    assert len(names) == len(set(names))                         # no name stands for two networks
    sol, eth = E.net("sol", "", True, True), E.net("eth", "", True, True)
    assert E.same_coin("SOL", sol, sol) and E.same_coin("ETH", eth, eth) and not E.same_coin("SOLX", sol, sol)


def test_a_fee_nobody_publishes(world):
    a, b, f, _ = world
    a.net("ABC", fee=None)
    b.net("ABC", fee=2.5)
    f.lists(T)
    assert f.route("ABC", "Aa", "Bb", 1.0)[2] == 2.5             # that of the other exchange
    b.net("ABC", fee=None)
    f.retry.clear()
    f.lists(T + 1)
    assert f.route("ABC", "Aa", "Bb", 2.0)[2] == A.FEES["eth"] / 2.0


# ---------- an exchange that doesn't answer ----------
def test_one_exchange_is_down(world):
    a, b, f, sent = world
    b.broken = True
    assert not f.look(T) and "No prices from Bb" in plain(f.status()) and not sent
    b.broken = False
    assert not f.look(T + 20)                                    # it hasn't said yet what can be moved
    assert f.look(T + 80) and "No prices" not in plain(f.status())


def test_old_answers_about_transfers_are_not_trusted(world):
    a, b, f, _ = world
    f.least = 0.2                                                # no calls, only looking
    f.look(T)
    b.coins = lambda: (_ for _ in ()).throw(ConnectionError("Bb: HTTP 500"))
    f.look(T + A.RULE.lists + 1)
    assert why(f) == ""
    f.look(T + A.RULE.old + 1)
    assert why(f) == "unknown"


# ---------- practice money ----------
def test_practice_money_waits_like_a_person(world):
    a, b, f, sent = world
    f.look(T)
    f.follow(T + 30)
    assert f.cash == 1000 and not f.lots[0]["bought"]
    f.follow(T + 60)
    assert f.cash == 800 and f.lots[0]["bought"] and f.lots[0]["due"] == T + 60 + 18 * 60
    b.bids["ABC"] = [(0.98, 1e6)]                                # it closes while the coins are on the way
    f.follow(T + 600)
    assert len(f.past) == 0 and "arrives" in f.status()
    f.follow(T + 60 + 18 * 60)
    gain = (200 / 1.001 - 1) * 0.98 * 0.999 - 200 - 0.5
    assert f.past[0]["gain"] == pytest.approx(gain) and f.cash == pytest.approx(1000 + gain) and not f.lots
    assert "❌" in sent[-1] and f"-${-gain:.2f}" in sent[-1] and "0 of 1 won" in sent[-1]


def test_too_late_to_buy(world):
    a, b, f, sent = world
    f.look(T)
    a.asks["ABC"] = [(1.03, 1e6)]
    f.follow(T + 61)
    assert "too late" in sent[-1] and f.past[0]["gone"] and f.cash == 1000 and "1 more closed" in f.status()


def test_no_late_purchase_after_a_break(world):
    a, b, f, sent = world
    f.look(T)
    f.follow(T + 7200)
    assert f.past[0]["missed"] and f.cash == 1000 and len(sent) == 1


def test_a_restart_before_the_purchase(world, tmp_path):
    a, b, f, sent = world
    f.look(T)
    g = A.Finder(send=sent.append, path=str(tmp_path / "arbitrage.json"), exchanges=[a, b])
    g.follow(T + 70)                                             # it doesn't know yet what can be moved
    assert not g.lots[0]["bought"] and len(sent) == 1
    g.look(T + 71)
    g.follow(T + 72)
    assert g.lots[0]["bought"] and g.cash == 800 and len(sent) == 1


def test_nobody_wants_all_of_it(world):
    a, b, f, sent = world
    f.look(T)
    f.follow(T + 60)
    b.bids["ABC"] = [(1.03, 100)]
    f.follow(T + 3000)
    assert f.past[0]["gain"] == pytest.approx(103 * 0.999 - 200.5) and "Not all" in sent[-1]


def test_no_prices_for_the_sale(world):
    a, b, f, sent = world
    f.look(T)
    f.follow(T + 60)
    b.broken = True
    f.follow(T + 1200)
    assert f.lots and len(sent) == 1                             # it tries again
    f.follow(T + 60 + 18 * 60 + A.RULE.patience)
    assert not f.lots and f.past[0]["missed"] and f.cash == 1000 and "don't count" in sent[-1]


def test_the_same_gap_is_called_once(world):
    a, b, f, sent = world
    assert f.look(T) and not f.look(T + 20)
    f.follow(T + 60)
    f.follow(T + 3000)
    n = len(sent)
    assert not f.look(T + 3020) and len(sent) == n
    assert f.look(T + A.RULE.again + 1)


def test_no_more_practice_money(world):
    a, b, f, sent = world
    f.cash = 150
    assert f.look(T) and not f.lots and "all in use" in sent[0]


def test_reset_while_coins_are_on_the_way(world):
    a, b, f, sent = world
    f.look(T)
    f.follow(T + 60)
    q = f.lots[0]
    assert "$500" in f.reset("500")
    assert f.sold(q, T + 3000) == "" and f.cash == f.usd0 == 500 and not f.past


# ---------- reading offers only when it's worth it ----------
def test_offers_rest_unless_the_gap_grows(world):
    a, b, f, _ = world
    a.net("ABC", fee=10)
    f.look(T)
    n = a.reads
    f.look(T + 20)
    assert a.reads == n and why(f) == "thin"
    b.coin("ABC", 1.035, 1.04)
    f.look(T + 40)
    assert a.reads == n + 1
    f.look(T + 40 + A.RULE.rest)
    assert a.reads == n + 2


def test_how_long_a_gap_is_open(world):
    a, b, f, _ = world
    for k in range(10):
        f.look(T + 60 * k)
    assert "open for 9 minutes" in f.now()
    a.px["ABC"] = E.Price(1.03, 1.04, 1e6)                       # gone for a while: a new gap
    f.look(T + 700)
    a.px["ABC"] = E.Price(0.99, 1.00, 1e6)
    f.look(T + 1400)
    assert "open for" not in f.now()


# ---------- the file, and the commands ----------
def test_the_file_keeps_everything(world, tmp_path):
    a, b, f, _ = world
    f.look(T)
    f.follow(T + 60)
    f.money("500")
    f.percent("0.4%")
    g = A.Finder(send=print, path=str(tmp_path / "arbitrage.json"), exchanges=[a, b])
    assert (g.usd, g.least, g.cash, g.lots, g.called) == (500, 0.004, 800, f.lots, f.called)


def test_a_damaged_file(tmp_path):
    p = tmp_path / "arbitrage.json"
    p.write_text(json.dumps({"on": True, "usd": 500}))
    f = A.Finder(send=print, path=str(p), exchanges=[Market("Aa"), Market("Bb")])
    assert f.usd == 200 and f.cash == 1000 and (tmp_path / "arbitrage.json.bad").exists()


def test_commands(world):
    a, b, f, _ = world
    do = f.commands()
    assert set(do) >= {name for name, _ in A.MENU} and all("/" + name in A.HELP for name, _ in A.MENU if name != "help")
    assert "$500" in do["money"]("$500") and f.usd == 500
    for wrong in ("", "abc", "5", "1e9", "nan", "-3"):
        do["money"](wrong), do["least"](wrong if wrong != "5" else "50")
        assert f.usd == 500 and f.least == 0.005
    assert "Aa and Bb" in do["use"]("all") and "I compare" in do["use"]("aa") and "I know" in do["use"]("aa bb cc")
    do["off"]("")
    assert not f.on and "off" in do["status"]("") and "loading" in do["now"]("")
    do["on"]("")
    assert f.on
    assert "/reset 1000" in do["reset"]("7") and f.usd0 == 1000


def test_only_some_exchanges(tmp_path):
    x = [Market(n) for n in ("Aa", "Bb", "Cc")]
    f = A.Finder(send=print, path=None, exchanges=x)
    f.exchanges("cc, aa")
    assert f.use == ["Aa", "Cc"]
    x[0].coin("ABC", 0.99, 1.00)
    x[1].coin("ABC", 1.03, 1.04)
    assert not f.look(T) and not f.gaps


# ---------- the answers of the real exchanges ----------
class Session:
    def __init__(self, answers):
        self.answers = answers

    def get(self, url, params=None, timeout=None):
        body = next(v for k, v in self.answers.items() if k in url)

        class R:
            status_code = 200

            @staticmethod
            def json():
                return body
        return R


KUCOIN = {
    "allTickers": {"code": "200000", "data": {"ticker": [
        {"symbol": "ABC-USDT", "buy": "1", "sell": "1.1", "volValue": "5", "takerFeeRate": "0.001",
         "takerCoefficient": "3"},
        {"symbol": "ABC-BTC", "buy": "1", "sell": "1.1"}, {"symbol": "OFF-USDT", "buy": None, "sell": None}]}},
    "orderbook": {"code": "200000", "data": {"bids": [["1", "2"]], "asks": [["1.1", "3"], ["1.2", "1"]]}},
    "currencies": {"code": "200000", "data": [{"currency": "ABC", "chains": [
        {"chainId": "eth", "contractAddress": MINT, "isWithdrawEnabled": True, "isDepositEnabled": False,
         "withdrawalMinFee": "4", "withdrawalMinSize": "8", "withdrawFeeRate": "0"}]},
        {"currency": "OLD", "chains": None}]}}
GATE = {
    "tickers": [{"currency_pair": "ABC_USDT", "highest_bid": "1", "lowest_ask": "1.1", "quote_volume": "5"},
                {"currency_pair": "OFF_USDT", "highest_bid": "", "lowest_ask": ""}],
    "order_book": {"bids": [["1", "2"]], "asks": [["1.1", "3"], ["1.2", "1"]]},
    "currencies": [{"currency": "ABC", "delisted": False, "trade_disabled": False, "chains": [
        {"name": "ETH", "addr": MINT, "withdraw_disabled": False, "withdraw_delayed": False,
         "deposit_disabled": True}]},
        {"currency": "OLD", "delisted": True, "chains": []}]}
BITGET = {
    "tickers": {"code": "00000", "data": [
        {"symbol": "ABCUSDT", "bidPr": "1", "askPr": "1.1", "usdtVolume": "5"}, {"symbol": "ABCUSDC"}]},
    "orderbook": {"code": "00000", "data": {"bids": [["1", "2"]], "asks": [["1.1", "3"], ["1.2", "1"]]}},
    "coins": {"code": "00000", "data": [{"coin": "ABC", "chains": [
        {"chain": "ERC20", "contractAddress": MINT, "withdrawable": "true", "rechargeable": "false",
         "withdrawFee": "4", "minWithdrawAmount": "8", "extraWithdrawFee": "0.1"}]}]}}
HTX = {
    "tickers": {"data": [{"symbol": "abcusdt", "bid": 1, "ask": 1.1, "vol": 5}, {"symbol": "abcbtc", "bid": 1}]},
    "depth": {"tick": {"bids": [[1, 2]], "asks": [[1.2, 1], [1.1, 3]]}},
    "currencies": {"data": [{"currency": "abc", "chains": [
        {"baseChain": "ETH", "displayName": "ERC20", "contractAddress": MINT.lower()[2:], "withdrawStatus": "allowed",
         "depositStatus": "prohibited", "transactFeeWithdraw": "4", "minWithdrawAmt": "8"}]}]}}


@pytest.mark.parametrize("kind, answers, fee, sending", [
    (E.KuCoin, KUCOIN, 0.003, 4), (E.Gate, GATE, 0.002, None), (E.Bitget, BITGET, 0.001, 4), (E.HTX, HTX, 0.002, 4)])
def test_the_real_answers(kind, answers, fee, sending):
    x = kind(Session(answers))
    assert x.prices() == {"ABC": E.Price(1.0, 1.1, 5.0)} and x.cost("ABC") == pytest.approx(fee)
    assert x.book("ABC") == ([(1.0, 2.0)], [(1.1, 3.0), (1.2, 1.0)])
    coins = x.coins()
    n, = coins["ABC"]
    assert (n.chain, n.address, n.out, n.into, n.fee) == ("eth", E.address(MINT), True, False, sending)
    assert n.share == (0.1 if kind is E.Bitget else 0) and not coins.get("OLD") and "ABC" in x.link("ABC").upper()


def test_an_error_page_is_no_price(monkeypatch):
    monkeypatch.setattr(E.time, "sleep", lambda s: None)
    x = E.KuCoin(Session({"allTickers": {"code": "429000", "msg": "too many requests"}}))
    with pytest.raises(ConnectionError, match="KuCoin"):
        x.prices()
