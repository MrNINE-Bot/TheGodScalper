"""Swaps for the crash trader (trader.py): Jupiter's prices and sending, and the wallet that signs.

Jupiter's swap service (https://developers.jup.ag/docs/swap/order-and-execute) answers a question for a price with a
ready swap (/order). It is signed here on the PC and handed back (/execute); Jupiter brings it to the blockchain and
answers when it is done. The private key never leaves the PC.

Offers of market makers (the "jupiterz" router) are left out: someone else signs those first. All others carry one
signature only, the wallet's own, and that signature is the name of the swap on the blockchain. So the name is known
BEFORE anything is sent, and what became of a swap can always be looked up, even after a power cut.
"""
from __future__ import annotations

import base64
import logging
import threading
import time

import requests

from .crash import USDC
from .gooddip import SOL_MINT
from .solkeys import Keypair, sign_transaction, signatures

log = logging.getLogger("jupiter")

__all__ = ["NODES", "NOT_SENT", "SOL_MINT", "USDC", "Jupiter", "SwapError", "Wallet"]
NODES = ("https://api.mainnet-beta.solana.com", "https://solana-rpc.publicnode.com")   # free public ones
# Answers of /execute that mean: this swap was never sent
NOT_SENT = {-1: "Jupiter forgot the order", -2: "Jupiter couldn't read the swap", -3: "Jupiter couldn't read the swap",
            -1002: "Jupiter called the swap invalid", -1003: "a signature was missing",
            -1004: "Jupiter called the swap invalid"}


class SwapError(Exception):
    """Why something can't be done right now, in words for the user."""


class Jupiter:
    """Prices, ready swaps, and sending them. No account needed; that allows about 20 questions a minute."""
    URL = "https://api.jup.ag/swap/v2"

    def __init__(self, session=None, most: int = 18):
        self.s, self.most = session or requests.Session(), most
        self.asked: list = []                            # times of the questions of the last minute
        self.lock = threading.Lock()

    def turn(self):
        """Wait until the next question is allowed."""
        while True:
            with self.lock:
                now = time.time()
                self.asked = [t for t in self.asked if now - t < 60]
                if len(self.asked) < self.most:
                    self.asked.append(now)
                    return
                wait = self.asked[0] + 60 - now
            time.sleep(min(5.0, wait + 0.05))

    def order(self, give: str, get: str, amount: int, wallet: str = "", slippage: int = 100,
              fee: int = 500_000) -> dict:
        """What Jupiter gives in coin `get` for this amount of coin `give` (addresses, amounts in the smallest unit):
        inAmount and outAmount. With a wallet (address) also the ready swap: transaction, requestId and
        lastValidBlockHeight. slippage: 100 = it fails if it would bring over 1% less. fee: the most the wallet pays
        to the network for being quick, in billionths of a SOL."""
        q = dict(inputMint=give, outputMint=get, amount=int(amount), excludeRouters="jupiterz")
        if wallet:
            q |= dict(taker=wallet, slippageBps=slippage, priorityFeeLamports=int(fee), broadcastFeeType="maxCap",
                      maxSupportedTransactionVersion=0)          # solkeys.py can't sign Solana's newer format (1)
        for last in (False, True):
            self.turn()
            try:
                r = self.s.get(self.URL + "/order", params=q, timeout=10)
                x = r.json()
            except (requests.RequestException, ValueError) as e:
                raise SwapError(f"Jupiter doesn't answer ({type(e).__name__})") from None
            if r.status_code != 429 or last:
                break
            wait = float(r.headers.get("x-ratelimit-reset") or 0) - time.time()
            time.sleep(min(10.0, max(1.0, wait)))
        if r.status_code != 200 or not isinstance(x, dict):
            raise SwapError(f"Jupiter says: {x.get('error') if isinstance(x, dict) else r.status_code}")
        try:
            right = (x["inputMint"], x["outputMint"], int(x["inAmount"])) == (give, get, int(amount))
            if not right or int(x["outAmount"]) <= 0:
                raise ValueError
            if wallet and not x.get("transaction"):
                raise SwapError({1: "there is not enough money in the wallet for this swap",
                                 2: "there is not enough SOL in the wallet for the network fees"}.get(
                                     x.get("errorCode"), f"Jupiter says: {x.get('errorMessage')}"))
            if wallet and x["signatureFeePayer"] != wallet:      # Jupiter pays, and charges for it
                raise SwapError("there is not enough SOL in the wallet for the network fees")
            if wallet:
                int(x["lastValidBlockHeight"]), x["requestId"]
        except (KeyError, TypeError, ValueError):
            raise SwapError("Jupiter's answer doesn't fit the question") from None
        return x

    def execute(self, signed: str, request: str) -> dict:
        """Hand a signed swap back and wait until it is done. An empty answer means: nobody knows, look it up."""
        try:
            x = self.s.post(self.URL + "/execute", json=dict(signedTransaction=signed, requestId=request),
                            timeout=60).json()
            return x if isinstance(x, dict) else {}
        except (requests.RequestException, ValueError) as e:
            log.warning("Jupiter: no answer about a swap (%s)", type(e).__name__)
            return {}


class Wallet:
    """A wallet: what is in it, signing with its key, and what became of its swaps."""

    def __init__(self, key: Keypair, nodes=NODES, session=None):
        self.key, self.address = key, key.pubkey()
        self.nodes, self.s = list(dict.fromkeys(nodes)), session or requests.Session()

    def one(self, url: str, method: str, *params):
        """Ask one node of the Solana network."""
        try:
            x = self.s.post(url, json=dict(jsonrpc="2.0", id=1, method=method, params=params), timeout=10).json()
            if "result" in x:
                return x["result"]
            why = str((x.get("error") or {}).get("message"))[:80]
        except (requests.RequestException, ValueError, AttributeError, TypeError) as e:
            why = type(e).__name__                       # not the text: it would show the key in the address
        log.debug("%s: %s", method, why)
        raise SwapError(f"the Solana network doesn't answer ({why})")

    def ask(self, method: str, *params):
        """The first answer of a node."""
        for k, url in enumerate(self.nodes):
            try:
                return self.one(url, method, *params)
            except SwapError:
                if k + 1 == len(self.nodes):
                    raise

    def sol(self) -> int:
        """SOL in the wallet, in billionths."""
        return int(self.ask("getBalance", self.address, {"commitment": "confirmed"})["value"])

    def coin(self, mint: str) -> int:
        """How much of a coin is in the wallet, in its smallest unit."""
        q = self.ask("getTokenAccountsByOwner", self.address, {"mint": mint},
                     {"encoding": "jsonParsed", "commitment": "confirmed"})
        return sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in q["value"])

    def sign(self, transaction: str) -> tuple[str, str]:
        """(the signed swap, its name on the blockchain)"""
        try:
            raw = sign_transaction(base64.b64decode(transaction), self.key)
            names = signatures(raw)
        except (ValueError, IndexError):
            raise SwapError("Jupiter sent a swap that I can't sign") from None
        if len(names) != 1:
            raise SwapError("someone else would have to sign this swap, too")
        return base64.b64encode(raw).decode(), names[0]

    def fate(self, name: str, last: int, old: bool = False) -> str:
        """What became of a swap that is valid until block `last`: "done", "failed", "gone" (it isn't there, and it's
        too late for it now), or "" (not known yet). A node can be behind, or forget old swaps, so "gone" needs all
        nodes that answer, and for an old swap at least two."""
        said, why = [], SwapError("only one server of the Solana network answered, and I need two to be sure")
        for url in self.nodes:
            try:
                height = int(self.one(url, "getBlockHeight", {"commitment": "confirmed"}))
                x = self.one(url, "getSignatureStatuses", [name], {"searchTransactionHistory": True})["value"][0]
            except (SwapError, TypeError, ValueError, KeyError, IndexError) as e:
                why = e if isinstance(e, SwapError) else SwapError("the Solana network gives strange answers")
                continue
            if x and x.get("confirmationStatus") in ("confirmed", "finalized"):
                return "failed" if x.get("err") else "done"
            said.append(not x and height > last + 20)
        if len(said) <= old:
            raise why
        return "gone" if all(said) else ""

    def change(self, name: str, mint: str) -> int:
        """How much of a coin a finished swap brought (or took: below zero), in its smallest unit."""
        t = None
        for url in self.nodes:
            try:
                t = t or self.one(url, "getTransaction", name, {"encoding": "json", "commitment": "confirmed",
                                                                "maxSupportedTransactionVersion": 1})
            except SwapError:
                continue
        if not t:
            raise SwapError("the network doesn't show the swap yet")
        meta = t["meta"]
        if mint == SOL_MINT:
            k = t["transaction"]["message"]["accountKeys"].index(self.address)
            return meta["postBalances"][k] - meta["preBalances"][k] + (meta["fee"] if k == 0 else 0)
        after, before = (sum(int(b["uiTokenAmount"]["amount"]) for b in meta[side] or []
                             if b["mint"] == mint and b.get("owner") == self.address)
                         for side in ("postTokenBalances", "preTokenBalances"))
        return after - before
