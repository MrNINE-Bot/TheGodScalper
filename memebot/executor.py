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

    def buy(self, mint: str, sol: float, price: float) -> Fill:
        tokens = sol * (1 - self.fee) / price
        return Fill(True, sol=sol, tokens=tokens, price=price, sig="paper")

    def sell(self, mint: str, tokens: float, raw: int, price: float) -> Fill:
        sol = tokens * price * (1 - self.fee)
        return Fill(True, sol=sol, tokens=tokens, price=price, sig="paper")


def load_keypair(secret: str):
    """Accept a Phantom-style base58 key or a Solana CLI / Solflare [1,2,...] array."""
    import json
    from solders.keypair import Keypair
    secret = secret.strip()
    try:
        if secret.startswith("["):
            return Keypair.from_bytes(bytes(json.loads(secret)))
        return Keypair.from_base58_string(secret)
    except Exception:
        # never echo the secret itself
        raise SystemExit("Wallet private key is not valid. Paste the PRIVATE key "
                         "(base58 from Phantom, or the [..] array), not the address.") from None


class JupiterExecutor:
    """Real swaps. Requires `solders` and MEMEBOT_PRIVATE_KEY (base58)."""

    def __init__(self, cfg: ExecConfig, private_key_b58: str):
        from solders.keypair import Keypair  # lazy: only needed for live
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

    def _swap(self, in_mint: str, out_mint: str, amount_raw: int) -> tuple[dict, str]:
        from solders.transaction import VersionedTransaction
        q = self.s.get(f"{self.cfg.jupiter_base}/quote", params={
            "inputMint": in_mint, "outputMint": out_mint, "amount": str(amount_raw),
            "slippageBps": self.cfg.slippage_bps}, timeout=15)
        q.raise_for_status()
        quote = q.json()
        sw = self.s.post(f"{self.cfg.jupiter_base}/swap", json={
            "quoteResponse": quote,
            "userPublicKey": self.pubkey,
            "wrapAndUnwrapSol": True,
            "dynamicComputeUnitLimit": True,
            "prioritizationFeeLamports": self.cfg.priority_fee_lamports,
        }, timeout=15)
        sw.raise_for_status()
        raw_tx = VersionedTransaction.from_bytes(base64.b64decode(sw.json()["swapTransaction"]))
        signed = VersionedTransaction(raw_tx.message, [self.kp])
        sig = self._rpc("sendTransaction", [
            base64.b64encode(bytes(signed)).decode(),
            {"encoding": "base64", "skipPreflight": False, "maxRetries": 3}])
        if not self._confirm(sig):
            raise RuntimeError(f"tx {sig} not confirmed in time")
        return quote, sig

    def buy(self, mint: str, sol: float, price: float) -> Fill:
        try:
            if self.sol_balance() < sol + 0.01:
                return Fill(False, error="insufficient SOL (keeping 0.01 for fees)")
            _, sig = self._swap(SOL_MINT, mint, int(sol * LAMPORTS))
            raw, ui, _ = self.token_balance(mint)   # actual received amount
            return Fill(True, sol=sol, tokens=ui, raw_tokens=raw,
                        price=sol / ui if ui else price, sig=sig)
        except Exception as e:
            return Fill(False, error=str(e))

    def sell(self, mint: str, tokens: float, raw: int, price: float) -> Fill:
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
