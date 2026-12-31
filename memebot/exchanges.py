"""Public prices of four crypto exchanges for the arbitrage finder (arbitrage.py): KuCoin, Gate, Bitget and HTX.

No account and no key: this can only read. These four were picked because they also publish what decides whether a price
gap is real: which coin hides behind a name (its address on the blockchain), whether it can be sent out and in at the
moment, and what that costs. Binance, OKX, MEXC and Kraken show parts of that only to customers.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger("exchanges")


@dataclass(frozen=True)
class Price:
    """The best offers for a coin right now, and how many dollars of it change hands in a day."""
    bid: float                      # what buyers pay
    ask: float                      # what sellers want
    day: float = 0.0


@dataclass(frozen=True)
class Net:
    """One network on which an exchange sends and receives a coin."""
    chain: str                      # "eth", "bsc", "sol" ...
    address: str                    # of the coin on it, "" for the network's own coin
    out: bool                       # it can be sent away
    into: bool                      # it can be received
    fee: float | None = None        # for sending, in coins. None: the exchange doesn't publish it
    least: float = 0.0              # the smallest amount that can be sent
    share: float = 0.0              # part of the coins that is lost on the way: a few coins tax every transfer
    shown: str = field(default="", compare=False)       # the address as the exchange writes it


# The exchanges use different names for the same network. One that isn't here keeps its own name, and fits only an
# exchange that uses the same one
SAME = {"eth": "eth ethereum erc20", "bsc": "bsc bep20 bnbsmartchain", "sol": "sol solana spl", "trx": "trx trc20 tron",
        "base": "base baseevm", "arb": "arb arbitrum arbitrumone arbevm", "op": "op optimism opeth",
        "matic": "matic polygon pol", "avaxc": "avaxc avaxcchain avalanche", "ton": "ton ton2 toncoin", "sui": "sui",
        "apt": "apt aptos", "near": "near nearprotocol", "ada": "ada cardano", "zksync": "zksync2 zksera zksyncera",
        "linea": "linea lineaeth", "sonic": "s sonic", "hbar": "hbar hedera", "egld": "egld elrond",
        "xlm": "xlm stellar", "ron": "ron ronin",
        "bera": "bera berachain", "robinhood": "robinhood robinhoodchain", "kaia": "kaia klay",
        "ont": "ont ontology", "ftm": "ftm fantom", "strk": "strk strketh starknet", "stx": "stx stacks",
        "luna": "luna terra", "neo3": "neo3 neon3", "brc20": "brc20 btcbrc", "runes": "btcrunes runes"}
CHAIN = {name: chain for chain, names in SAME.items() for name in names.split()}
# On these networks everybody can make coins. So a coin without an address is the network's own one, or unknown
OWN = {"eth": {"ETH"}, "base": {"ETH"}, "arb": {"ETH"}, "op": {"ETH"}, "zksync": {"ETH"}, "linea": {"ETH"},
       "bsc": {"BNB"}, "sol": {"SOL"}, "trx": {"TRX"}, "matic": {"POL", "MATIC"}, "avaxc": {"AVAX"}, "ton": {"TON"},
       "sui": {"SUI"}, "apt": {"APT"}, "near": {"NEAR"}, "ada": {"ADA"}, "hbar": {"HBAR"}, "xlm": {"XLM"},
       "sonic": {"S"}, "bera": {"BERA"}, "robinhood": {"ETH"}, "kaia": {"KAIA"}, "ftm": {"FTM"}, "ron": {"RON"},
       "brc20": set(), "runes": set()}
OWN_ADDRESS = {"2::sui::sui", "1::aptos_coin::aptoscoin", "so11111111111111111111111111111111111111112"}


def chain(name: str) -> str:
    x = re.sub(r"[^a-z0-9]", "", str(name or "").lower())
    return CHAIN.get(x, x)


def address(text: str) -> str:
    """The same coin gives the same text, however an exchange writes it."""
    x = re.sub(r"^(0x)?0*", "", str(text or "").strip().lower())
    return "" if x in OWN_ADDRESS else x


def net(name, text, out, into, fee=None, least=0.0, share=0.0) -> Net:
    return Net(chain(name), address(text), bool(out), bool(into), fee, number(least), number(share),
               str(text or "").strip())


def number(x) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def same_coin(coin: str, a: Net, b: Net) -> bool:
    """Is that the same coin on the same network? Only a sure yes counts."""
    if a.chain != b.chain or a.address != b.address:
        return False
    return bool(a.address) or a.chain not in OWN or coin in OWN[a.chain]


class Exchange:
    """What all four have in common. ask() raises ConnectionError when there is no good answer."""
    name, URL, fee = "", "", 0.001          # fee: for each trade of a new customer

    def __init__(self, session=None):
        self.s = session or requests.Session()
        self.fees: dict = {}                # coins that cost more than the others

    def ask(self, path: str, timeout: float = 10, **q):
        why = ""
        for k in range(2):
            try:
                r = self.s.get(self.URL + path, params=q, timeout=timeout)
                if r.status_code == 200:
                    x = self.data(r.json())
                    if x is not None:
                        return x
                why = f"HTTP {r.status_code}"
            except (requests.RequestException, ValueError, AttributeError) as e:
                why = type(e).__name__
            if not k:
                time.sleep(0.4)
        raise ConnectionError(f"{self.name}: {why}")

    def data(self, x):
        return x

    def cost(self, coin: str) -> float:
        return self.fees.get(coin, self.fee)

    def prices(self) -> dict:
        """{coin: Price} of everything that trades against the dollar coin USDT."""
        out = {}
        for coin, bid, ask, day in self.tickers():
            bid, ask = number(bid), number(ask)
            if 0 < bid < ask:
                out[coin] = Price(bid, ask, number(day))
        return out

    def book(self, coin: str) -> tuple[list, list]:
        """(what buyers pay, what sellers want): [(price, how many coins)], the best first."""
        x = self.depth(coin)
        bids, asks = ([(number(q[0]), number(q[1])) for q in x[side] or []] for side in ("bids", "asks"))
        return sorted(bids, reverse=True), sorted(asks)

    def tickers(self):
        raise NotImplementedError

    def depth(self, coin: str) -> dict:
        raise NotImplementedError

    def coins(self) -> dict:
        """{coin: [Net]}"""
        raise NotImplementedError

    def link(self, coin: str) -> str:
        raise NotImplementedError


class KuCoin(Exchange):
    name, URL = "KuCoin", "https://api.kucoin.com/api"

    def data(self, x):
        return x.get("data") if x.get("code") == "200000" else None

    def tickers(self):
        for x in self.ask("/v1/market/allTickers")["ticker"]:
            if x["symbol"].endswith("-USDT"):
                coin = x["symbol"][:-5]
                if cost := number(x.get("takerFeeRate")) * number(x.get("takerCoefficient")):
                    self.fees[coin] = cost          # 0.1%, 0.2% or 0.3%
                yield coin, x.get("buy"), x.get("sell"), x.get("volValue")

    def depth(self, coin):
        return self.ask("/v1/market/orderbook/level2_100", symbol=coin + "-USDT")

    def coins(self):
        return {c["currency"]: [net(n["chainId"], n.get("contractAddress"), n["isWithdrawEnabled"],
                                    n["isDepositEnabled"], number(n.get("withdrawalMinFee")),
                                    n.get("withdrawalMinSize"), n.get("withdrawFeeRate"))
                                for n in c.get("chains") or []]
                for c in self.ask("/v3/currencies", 30)}

    def link(self, coin):
        return f"https://www.kucoin.com/trade/{coin}-USDT"


class Gate(Exchange):
    name, URL, fee = "Gate", "https://api.gateio.ws/api/v4", 0.002   # its fee page says 0.1%, its prices service 0.2%

    def tickers(self):
        for x in self.ask("/spot/tickers"):
            if x["currency_pair"].endswith("_USDT"):
                yield x["currency_pair"][:-5], x.get("highest_bid"), x.get("lowest_ask"), x.get("quote_volume")

    def depth(self, coin):
        return self.ask("/spot/order_book", currency_pair=coin + "_USDT", limit=100)

    def coins(self):
        return {c["currency"]: [net(n["name"], n.get("addr"), not (n["withdraw_disabled"] or n["withdraw_delayed"]),
                                    not n["deposit_disabled"])
                                for n in c.get("chains") or []]
                for c in self.ask("/spot/currencies", 30) if not (c.get("delisted") or c.get("trade_disabled"))}

    def link(self, coin):
        return f"https://www.gate.com/trade/{coin}_USDT"


class Bitget(Exchange):
    name, URL = "Bitget", "https://api.bitget.com/api/v2/spot"

    def data(self, x):
        return x.get("data") if x.get("code") == "00000" else None

    def tickers(self):
        for x in self.ask("/market/tickers"):
            if x["symbol"].endswith("USDT"):
                yield x["symbol"][:-4], x.get("bidPr"), x.get("askPr"), x.get("usdtVolume")

    def depth(self, coin):
        return self.ask("/market/orderbook", symbol=coin + "USDT", limit=100)

    def coins(self):
        return {c["coin"]: [net(n["chain"], n.get("contractAddress"), n["withdrawable"] == "true",
                                n["rechargeable"] == "true", number(n.get("withdrawFee")),
                                n.get("minWithdrawAmount"), n.get("extraWithdrawFee"))
                            for n in c.get("chains") or []]
                for c in self.ask("/public/coins", 30)}

    def link(self, coin):
        return f"https://www.bitget.com/spot/{coin}USDT"


class HTX(Exchange):
    name, URL, fee = "HTX", "https://api.huobi.pro", 0.002

    def data(self, x):
        return x.get("data") or x.get("tick")

    def tickers(self):
        for x in self.ask("/market/tickers"):
            if x["symbol"].endswith("usdt"):
                yield x["symbol"][:-4].upper(), x.get("bid"), x.get("ask"), x.get("vol")

    def depth(self, coin):
        return self.ask("/market/depth", symbol=coin.lower() + "usdt", type="step0")

    def coins(self):
        def fee(n: dict) -> float | None:                # a fixed one, or a part of the coins, or not published
            return (number(n["transactFeeWithdraw"]) if n.get("transactFeeWithdraw") else
                    0.0 if n.get("transactFeeRateWithdraw") else None)
        return {c["currency"].upper(): [net(n.get("baseChain") or n.get("displayName"), n.get("contractAddress"),
                                            n["withdrawStatus"] == "allowed", n["depositStatus"] == "allowed", fee(n),
                                            n.get("minWithdrawAmt"), n.get("transactFeeRateWithdraw"))
                                        for n in c.get("chains") or []]
                for c in self.ask("/v2/reference/currencies", 30)}

    def link(self, coin):
        return f"https://www.htx.com/trade/{coin.lower()}_usdt"


ALL = (KuCoin, Gate, Bitget, HTX)
