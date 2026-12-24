"""Order execution: paper simulation or live swaps through Jupiter."""
from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass

import requests

from .config import ExecConfig

log = logging.getLogger(__name__)
SOL_MINT = "So11111111111111111111111111111111111111112"
LAMPORTS = 1_000_000_000
JUPITER = ("https://api.jup.ag/swap/v1", "https://lite-api.jup.ag/swap/v1")     # the second one is the old address


@dataclass
class Fill:
    ok: bool
    sol: float = 0.0          # SOL spent (buy) or received (sell)
    tokens: float = 0.0       # tokens received (buy) / sold (sell), UI units
    raw_tokens: int = 0
    price: float = 0.0        # SOL per token
    sig: str = ""
    error: str = ""


class PaperExecutor:
    def __init__(self, cfg: ExecConfig):
        self.fee = cfg.paper_fee_pct / 100

    def buy(self, mint: str, sol: float, price: float, fee: float | None = None) -> Fill:
        """fee: the real cost of this side if known (graduation mode), else paper_fee_pct."""
        tokens = sol * (1 - (self.fee if fee is None else fee)) / price
        return Fill(True, sol=sol, tokens=tokens, price=price, sig="paper")

    def sell(self, mint: str, tokens: float, raw: int, price: float, fee: float | None = None) -> Fill:
        sol = tokens * price * (1 - (self.fee if fee is None else fee))
        return Fill(True, sol=sol, tokens=tokens, price=price, sig="paper")


def load_keypair(secret: str):
    """Accept a Phantom-style base58 key or a Solana CLI / Solflare [1,2,...] array."""
    from .solkeys import load_keypair as _load
    try:
        return _load(secret)
    except Exception:
        # never echo the secret itself
        raise SystemExit("Wallet private key is not valid. Paste the PRIVATE key "
                         "(base58 from Phantom, or the [..] array), not the address.") from None


class JupiterExecutor:
    """Real swaps. Requires MEMEBOT_PRIVATE_KEY (base58). Pure Python signing (memebot.solkeys)."""

    def __init__(self, cfg: ExecConfig, private_key_b58: str):
        self.cfg = cfg
        self.kp = load_keypair(private_key_b58)
        self.pubkey = str(self.kp.pubkey())
        self.s = requests.Session()
        log.warning("LIVE trading enabled for wallet %s", self.pubkey)

    # ---- RPC helpers ----
    def _rpc(self, method: str, params: list):
        r = self.s.post(self.cfg.rpc_url, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=20)
        r.raise_for_status()
        j = r.json()
        if "error" in j:
            raise RuntimeError(j["error"])
        return j["result"]

    def sol_balance(self) -> float:
        return self._rpc("getBalance", [self.pubkey])["value"] / LAMPORTS

    def token_balance(self, mint: str) -> tuple[int, float, int]:
        """(raw amount, ui amount, decimals) summed over all accounts for mint."""
        res = self._rpc("getTokenAccountsByOwner", [
            self.pubkey, {"mint": mint}, {"encoding": "jsonParsed"}])
        raw, ui, dec = 0, 0.0, 0
        for acc in res["value"]:
            ta = acc["account"]["data"]["parsed"]["info"]["tokenAmount"]
            raw += int(ta["amount"])
            ui += float(ta.get("uiAmount") or 0)
            dec = ta["decimals"]
        return raw, ui, dec

    def empty_accounts(self, only=None, skip=()) -> list:
        """Token accounts of this wallet with nothing in them (each locks a small deposit)."""
        from .reclaim import empty_accounts
        return empty_accounts(self._rpc, self.pubkey, only, skip)

    def reclaim(self, accounts: list) -> tuple[int, float, list[str]]:
        """Close empty token accounts: (how many, SOL back, coins that cannot be closed)."""
        from .reclaim import reclaim
        return reclaim(self._rpc, lambda sig: self._confirm(sig, 30), self.kp, accounts)

    def _confirm(self, sig: str, timeout: float = 60) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            st = self._rpc("getSignatureStatuses", [[sig]])["value"][0]
            if st:
                if st.get("err"):
                    raise RuntimeError(f"tx failed: {st['err']}")
                if st.get("confirmationStatus") in ("confirmed", "finalized"):
                    return True
            time.sleep(2)
        return False

    def _jupiter(self, ask, path: str, **what) -> dict:
        """An answer of Jupiter. If one address doesn't work (any more), the other is asked. Nothing is sent here."""
        bases = list(dict.fromkeys((self.cfg.jupiter_base, *JUPITER)))
        for base in bases:
            try:
                r = ask(f"{base}/{path}", timeout=10, **what)
                r.raise_for_status()
                return r.json()
            except (requests.RequestException, ValueError):
                if base == bases[-1]:
                    raise

    def _swap(self, in_mint: str, out_mint: str, amount_raw: int) -> tuple[dict, str]:
        from .solkeys import sign_transaction
        quote = self._jupiter(self.s.get, "quote", params={
            "inputMint": in_mint, "outputMint": out_mint, "amount": str(amount_raw),
            "slippageBps": self.cfg.slippage_bps})
        sw = self._jupiter(self.s.post, "swap", json={
            "quoteResponse": quote,
            "userPublicKey": self.pubkey,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": True,
            "prioritizationFeeLamports": self.cfg.priority_fee_lamports,
        })
        signed = sign_transaction(base64.b64decode(sw["swapTransaction"]), self.kp)
        sig = self._rpc("sendTransaction", [
            base64.b64encode(signed).decode(),
            {"encoding": "base64", "skipPreflight": False, "maxRetries": 3}])
        if not self._confirm(sig):
            raise RuntimeError(f"tx {sig} not confirmed in time")
        return quote, sig

    def buy(self, mint: str, sol: float, price: float, fee: float | None = None) -> Fill:
        try:
            if self.sol_balance() < sol + 0.01:
                return Fill(False, error="insufficient SOL (keeping 0.01 for fees)")
            _, sig = self._swap(SOL_MINT, mint, int(sol * LAMPORTS))
            raw, ui, _ = self.token_balance(mint)   # actual received amount
            return Fill(True, sol=sol, tokens=ui, raw_tokens=raw,
                        price=sol / ui if ui else price, sig=sig)
        except Exception as e:
            return Fill(False, error=str(e))

    def sell(self, mint: str, tokens: float, raw: int, price: float, fee: float | None = None) -> Fill:
        try:
            raw_bal, ui_bal, _ = self.token_balance(mint)
            if raw_bal == 0:
                return Fill(False, error="no token balance")
            before = self.sol_balance()
            quote, sig = self._swap(mint, SOL_MINT, raw_bal)
            # Prefer the real balance delta (net of fees); fall back to the quote.
            got = self.sol_balance() - before
            if got <= 0:
                got = int(quote.get("outAmount", 0)) / LAMPORTS
            return Fill(True, sol=got, tokens=ui_bal, raw_tokens=raw_bal,
                        price=got / ui_bal if ui_bal else price, sig=sig)
        except Exception as e:
            return Fill(False, error=str(e))
