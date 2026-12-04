"""The pure-Python key code must give exactly the same results as solders."""
import os

import pytest

from memebot.executor import load_keypair
from memebot.pumpfun import curve_address
from memebot.solkeys import (Keypair, b58decode, b58encode, find_program_address,
                             sign_transaction)

solders = pytest.importorskip("solders")
from solders.hash import Hash                      # noqa: E402
from solders.instruction import AccountMeta, Instruction   # noqa: E402
from solders.keypair import Keypair as SKeypair    # noqa: E402
from solders.message import Message, MessageV0     # noqa: E402
from solders.pubkey import Pubkey                  # noqa: E402
from solders.transaction import Transaction, VersionedTransaction   # noqa: E402


def test_base58_roundtrip():
    for b in [b"", b"\0", b"\0\0\1", os.urandom(32), b"\0" + os.urandom(31)]:
        assert b58decode(b58encode(b)) == b
    pk = SKeypair().pubkey()
    assert b58encode(bytes(pk)) == str(pk) and b58decode(str(pk)) == bytes(pk)


def test_keys_and_signatures_match_solders():
    for _ in range(5):
        s = SKeypair()
        k = Keypair.from_secret(bytes(s))
        assert k.pubkey() == str(s.pubkey())
        msg = os.urandom(200)
        assert k.sign(msg) == bytes(s.sign_message(msg))
        assert load_keypair(str(s)).pubkey() == str(s.pubkey())          # Phantom base58
        assert load_keypair(str(list(bytes(s)))).pubkey() == str(s.pubkey())   # CLI array
        assert str(s) not in repr(k)


def test_bad_keys_rejected():
    with pytest.raises(SystemExit):
        load_keypair(str(SKeypair().pubkey()))      # an address, not a private key
    s = bytearray(bytes(SKeypair()))
    s[40] ^= 1
    with pytest.raises(SystemExit):
        load_keypair(b58encode(bytes(s)))


def test_program_address_matches_solders():
    prog = Pubkey.from_string("6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
    for _ in range(5):
        mint = SKeypair().pubkey()
        want, bump = Pubkey.find_program_address([b"bonding-curve", bytes(mint)], prog)
        got, b2 = find_program_address([b"bonding-curve", bytes(mint)], bytes(prog))
        assert got == bytes(want) and b2 == bump
        assert curve_address(str(mint)) == str(want)


@pytest.mark.parametrize("v0", [True, False])
def test_transaction_signing_matches_solders(v0):
    me, other = SKeypair(), SKeypair()
    ix = Instruction(Pubkey.from_string("11111111111111111111111111111111"), b"\2\0\0\0" + bytes(8),
                     [AccountMeta(me.pubkey(), True, True), AccountMeta(other.pubkey(), False, True)])
    bh = Hash.new_unique()
    if v0:
        msg = MessageV0.try_compile(me.pubkey(), [ix], [], bh)
        want = bytes(VersionedTransaction(msg, [me]))
        unsigned = bytes(VersionedTransaction.populate(msg, [solders.signature.Signature.default()]))
    else:
        msg = Message.new_with_blockhash([ix], me.pubkey(), bh)
        want = bytes(Transaction([me], msg, bh))
        unsigned = bytes(Transaction.new_unsigned(msg))
    got = sign_transaction(unsigned, Keypair.from_secret(bytes(me)))
    assert got == want
    with pytest.raises(ValueError):
        sign_transaction(unsigned, Keypair(os.urandom(32)))       # not a signer
