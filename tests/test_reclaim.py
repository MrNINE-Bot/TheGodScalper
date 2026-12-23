"""Getting back the deposits of empty token accounts: exact transactions, and nothing else is touched."""
import base64
import os
import time

import pytest

from memebot import reclaim as rc
from memebot.portfolio import Trade
from memebot.solkeys import Keypair, b58decode, b58encode
from tests.test_degen import say
from tests.test_telegram import make_bot


def addr() -> str:
    return b58encode(os.urandom(32))


def account(mint, amount="0", program=rc.TOKEN_2022, lamports=767_350, **info):
    return {"pubkey": addr(), "program": program, "account": {"lamports": lamports, "data": {"parsed": {
        "info": {"mint": mint, "state": "initialized", "tokenAmount": {"amount": amount}, **info}}}}}


class Chain:
    """Just enough of an RPC node: a wallet's token accounts and transactions that close them."""
    def __init__(self, kp, accounts):
        self.kp, self.accounts, self.sent, self.stuck = kp, accounts, [], set()

    def rpc(self, method, params):
        if method == "getTokenAccountsByOwner":
            assert params[0] == self.kp.pubkey()
            return {"value": [a for a in self.accounts if a["program"] == params[1]["programId"]]}
        if method == "getLatestBlockhash":
            return {"value": {"blockhash": addr()}}
        assert method == "sendTransaction"
        raw = base64.b64decode(params[0])
        closed = decode(raw)
        for i, a in enumerate(closed):
            if a in self.stuck:
                raise RuntimeError({"code": -32002, "message": "Transaction simulation failed",
                                    "data": {"err": {"InstructionError": [i + 2, {"Custom": 11}]}}})
        self.accounts = [a for a in self.accounts if a["pubkey"] not in closed]
        self.sent.append(raw)
        return "sig"


def decode(raw: bytes) -> list[str]:
    """The accounts a transaction closes; checks everything else in it."""
    from memebot.solkeys import _shortvec
    msg = raw[65:]
    assert raw[0] == 1 and msg[0] == 1 and len(raw) <= 1232
    n, p = _shortvec(msg, 3)
    keys = [b58encode(msg[p + 32 * i:p + 32 * i + 32]) for i in range(n)]
    p += 32 * n + 32
    steps, p = _shortvec(msg, p)
    out = []
    for _ in range(steps):
        prog, na = keys[msg[p]], msg[p + 1]
        acc, nd = list(msg[p + 2:p + 2 + na]), msg[p + 2 + na]
        data = msg[p + 3 + na:p + 3 + na + nd]
        p += 3 + na + nd
        if prog == rc.COMPUTE_BUDGET:
            assert na == 0 and data[0] in (2, 3)
            continue
        assert prog in (rc.TOKEN, rc.TOKEN_2022) and data == bytes([9])      # CloseAccount only
        assert acc[1:] == [0, 0]                 # deposit to, and signed by, the wallet itself
        out.append(keys[acc[0]])
    assert p == len(msg)
    return out


def test_transaction_matches_solders():
    pytest.importorskip("solders")
    from solders.hash import Hash
    from solders.instruction import AccountMeta, Instruction
    from solders.keypair import Keypair as SKeypair
    from solders.pubkey import Pubkey
    from solders.transaction import Transaction
    me = SKeypair()
    acc = [rc.EmptyAccount(addr(), p, addr(), 767_350) for p in (rc.TOKEN_2022, rc.TOKEN, rc.TOKEN_2022)]
    bh = os.urandom(32)
    raw = rc.sign_transaction(rc.close_transaction(bytes(me.pubkey()), acc, bh), Keypair.from_secret(bytes(me)))
    tx = Transaction.from_bytes(raw)
    tx.verify()                                                # a valid signature
    assert tx.message.recent_blockhash == Hash(bh) and bytes(tx) == raw
    cb = Pubkey.from_string(rc.COMPUTE_BUDGET)
    want = [Instruction(cb, b"\x02" + (25_000).to_bytes(4, "little"), []),
            Instruction(cb, b"\x03" + rc.UNIT_PRICE.to_bytes(8, "little"), [])]
    want += [Instruction(Pubkey.from_string(a.program), bytes([9]),
                         [AccountMeta(Pubkey.from_string(a.address), False, True),
                          AccountMeta(me.pubkey(), False, True), AccountMeta(me.pubkey(), True, False)])
             for a in acc]
    keys = tx.message.account_keys
    for got, exp in zip(tx.message.instructions, want, strict=True):
        assert keys[got.program_id_index] == exp.program_id and bytes(got.data) == bytes(exp.data)
        assert [keys[i] for i in got.accounts] == [a.pubkey for a in exp.accounts]
    assert tx.message.header.num_required_signatures == 1
    assert tx.message.header.num_readonly_unsigned_accounts == 3            # only the programs


def test_only_empty_accounts_are_listed():
    kp = Keypair(os.urandom(32))
    empty, old, held = addr(), addr(), addr()
    chain = Chain(kp, [account(empty), account(old, program=rc.TOKEN, lamports=2_039_280),
                       account(held, amount="5"), account(addr(), state="frozen"),
                       account(addr(), closeAuthority=addr()), account(addr(), isNative=True)])
    got = rc.empty_accounts(chain.rpc, kp.pubkey())
    assert {a.mint for a in got} == {empty, old}
    assert {a.lamports for a in got} == {767_350, 2_039_280}
    assert [a.mint for a in rc.empty_accounts(chain.rpc, kp.pubkey(), only={old, held})] == [old]
    assert [a.mint for a in rc.empty_accounts(chain.rpc, kp.pubkey(), skip={old})] == [empty]


def test_many_accounts_and_one_that_refuses():
    kp = Keypair(os.urandom(32))
    chain = Chain(kp, [account(addr()) for _ in range(45)])
    stuck = chain.accounts[7]
    chain.stuck = {stuck["pubkey"]}
    n, sol, bad = rc.reclaim(chain.rpc, lambda sig: True, kp, rc.empty_accounts(chain.rpc, kp.pubkey()))
    assert n == 44 and sol == pytest.approx(44 * 767_350 / 1e9)
    assert bad == [stuck["account"]["data"]["parsed"]["info"]["mint"]]
    assert chain.accounts == [stuck] and len(chain.sent) == 3
    # any other error stops the run instead of looping
    def broken(method, params):
        if method == "sendTransaction":
            raise RuntimeError({"code": -32005, "message": "rate limited"})
        return chain.rpc(method, params)
    with pytest.raises(RuntimeError):
        rc.reclaim(broken, lambda sig: True, kp, rc.empty_accounts(chain.rpc, kp.pubkey()))
    with pytest.raises(RuntimeError, match="not confirmed"):
        chain.stuck = set()
        rc.reclaim(chain.rpc, lambda sig: False, kp, rc.empty_accounts(chain.rpc, kp.pubkey()))


def live_bot(tmp_path, chain):
    """A bot whose executor talks to the fake chain."""
    from memebot.executor import JupiterExecutor
    bot, fake = make_bot(tmp_path)
    ex = JupiterExecutor.__new__(JupiterExecutor)
    ex.cfg, ex.kp, ex.pubkey = bot.cfg.execution, chain.kp, chain.kp.pubkey()
    ex._rpc, ex._confirm = chain.rpc, lambda sig, timeout=60: True
    bot.exec, bot.cfg.execution.mode = ex, "live"
    return bot, fake


def sold(bot, *mints):
    bot.pf.trades += [Trade(m, "X", "sell", 0.05, 1.0, time.time()) for m in mints]


def test_bot_closes_only_accounts_of_coins_it_sold(tmp_path):
    kp = Keypair(os.urandom(32))
    mine, held, other = [addr() for _ in range(6)], addr(), addr()
    chain = Chain(kp, [account(m) for m in mine] + [account(held), account(other)])
    bot, fake = live_bot(tmp_path, chain)
    sold(bot, *mine, held)
    bot.pf.positions[held] = object()                         # bought again: hands off
    bot.reclaim_at = time.time()
    bot._reclaim_deposits()
    assert not chain.sent                                      # holding a coin: exits come first
    del bot.pf.positions[held]
    bot.reclaim_at, cash = 0, bot.pf.cash_sol
    bot._reclaim_deposits()
    left = {a["account"]["data"]["parsed"]["info"]["mint"] for a in chain.accounts}
    assert left == {other}                                     # not the bot's: waits for /reclaim
    assert bot.pf.cash_sol == pytest.approx(cash + 7 * 0.00076735)
    assert "Closed 7 empty token account(s)" in fake.sent[-1]["text"]
    bot.reclaim_at = 0
    bot._reclaim_deposits()
    assert len(chain.sent) == 1                                # nothing sold since: no more work
    assert "1 empty token account(s)" in say(bot, fake, "/reclaim")
    assert len(chain.sent) == 1                                # only asks
    say(bot, fake, "/reclaim yes")
    bot._reclaim_deposits()
    assert not chain.accounts and len(chain.sent) == 2
    assert "Nothing to get back" in say(bot, fake, "/reclaim")


def test_paper_mode_and_off_switch(tmp_path):
    kp = Keypair(os.urandom(32))
    coin = addr()
    chain = Chain(kp, [account(coin)])
    bot, fake = live_bot(tmp_path, chain)
    sold(bot, coin)
    bot.cfg.execution.reclaim_deposits = False
    bot._reclaim_deposits()
    bot.cfg.execution.reclaim_deposits = True
    bot.cfg.execution.mode = "paper"
    bot._reclaim_deposits()
    assert not chain.sent
    assert "Only for live mode" in say(bot, fake, "/reclaim")
