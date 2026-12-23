"""Get back the SOL deposits that empty token accounts keep locked (live mode).

Solana locks a small deposit in every token account (0.00077 SOL for a pump.fun coin in
December 2026). Selling a coin empties its account but does not close it, and Jupiter's
swaps do not close it either, so every coin the bot ever traded still holds its deposit.
That is 1.5% of a 0.05 SOL trade. Closing the empty accounts sends the deposits back.

Safe by design: only accounts with a balance of exactly 0 are closed (the chain itself
refuses any other), nothing is sold or burned, and the SOL can only go to your own wallet.
It is a transaction of its own, never part of a sell, so it can never make a sell fail.
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass

from .solkeys import Keypair, b58decode, sign_transaction

log = logging.getLogger(__name__)

TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
CLOSE_ACCOUNT = 9
BATCH = 20                 # accounts per transaction (1232 bytes hold about 25)
UNITS_PER_CLOSE = 8_000
UNIT_PRICE = 20_000        # micro-lamports: a full batch costs ~0.000008 SOL in fees
BUDGET_STEPS = 2           # instructions in front of the CloseAccount ones
MAX_TRIES = 30             # transactions per run


@dataclass(frozen=True)
class EmptyAccount:
    address: str
    program: str
    mint: str
    lamports: int


def empty_accounts(rpc, owner: str, only=None, skip=()) -> list[EmptyAccount]:
    """The wallet's token accounts with nothing in them. only / skip: coin addresses."""
    out = []
    for program in (TOKEN, TOKEN_2022):
        res = rpc("getTokenAccountsByOwner",
                  [owner, {"programId": program}, {"encoding": "jsonParsed"}])
        for acc in res["value"]:
            info = acc["account"]["data"]["parsed"]["info"]
            mint = info["mint"]
            if int(info["tokenAmount"]["amount"]) != 0 or info.get("isNative"):
                continue
            if info.get("state", "initialized") != "initialized" or info.get("owner", owner) != owner:
                continue
            if info.get("closeAuthority", owner) != owner:
                continue
            if mint in skip or (only is not None and mint not in only):
                continue
            out.append(EmptyAccount(acc["pubkey"], program, mint, acc["account"]["lamports"]))
    return out


def _shortvec(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def close_transaction(owner: bytes, accounts: list[EmptyAccount], blockhash: bytes) -> bytes:
    """Unsigned transaction that closes these accounts; the deposits go to `owner`."""
    programs = [COMPUTE_BUDGET, *dict.fromkeys(a.program for a in accounts)]
    keys = [owner, *(b58decode(a.address) for a in accounts), *(b58decode(p) for p in programs)]
    at = {p: 1 + len(accounts) + i for i, p in enumerate(programs)}
    budget = at[COMPUTE_BUDGET]
    limit = b"\x02" + (UNITS_PER_CLOSE * len(accounts) + 1_000).to_bytes(4, "little")
    price = b"\x03" + UNIT_PRICE.to_bytes(8, "little")
    steps = [bytes([budget, 0, len(d)]) + d for d in (limit, price)]
    # CloseAccount: the account, where the SOL goes (the owner), who may close it (the owner)
    steps += [bytes([at[a.program], 3, 1 + i, 0, 0, 1, CLOSE_ACCOUNT])
              for i, a in enumerate(accounts)]
    message = (bytes([1, 0, len(programs)]) + _shortvec(len(keys)) + b"".join(keys) + blockhash
               + _shortvec(len(steps)) + b"".join(steps))
    return _shortvec(1) + bytes(64) + message


def failed_account(err: Exception, n: int) -> int | None:
    """Which account made the transaction fail in the pre-check, if the error says so."""
    e = err.args[0] if err.args else None
    try:
        i = e["data"]["err"]["InstructionError"][0] - BUDGET_STEPS
    except (KeyError, TypeError, IndexError):
        return None
    return i if 0 <= i < n else None


def reclaim(rpc, confirm, kp: Keypair, accounts: list[EmptyAccount]) -> tuple[int, float, list[str]]:
    """Close the accounts. Returns (how many, SOL back, coins whose account cannot be closed)."""
    todo, closed, lamports, bad = list(accounts), 0, 0, []
    for _ in range(MAX_TRIES):
        if not todo:
            break
        batch = todo[:BATCH]
        blockhash = b58decode(rpc("getLatestBlockhash", [])["value"]["blockhash"])
        tx = sign_transaction(close_transaction(kp.public, batch, blockhash), kp)
        try:
            sig = rpc("sendTransaction", [base64.b64encode(tx).decode(),
                                          {"encoding": "base64", "maxRetries": 5}])
        except RuntimeError as e:
            i = failed_account(e, len(batch))
            if i is None:
                raise
            log.info("token account of %s cannot be closed, skipping it", batch[i].mint)
            bad.append(batch[i].mint)
            todo.remove(batch[i])
            continue
        if not confirm(sig):
            raise RuntimeError(f"tx {sig} not confirmed in time")
        closed += len(batch)
        lamports += sum(a.lamports for a in batch)
        todo = todo[len(batch):]
    return closed, lamports / 1e9, bad
