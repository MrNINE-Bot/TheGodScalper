"""Real swaps of the memebot: if one address of Jupiter doesn't work (any more), it uses the other one."""
import base64

import pytest
import requests

from memebot.config import ExecConfig
from memebot.executor import JUPITER, SOL_MINT, JupiterExecutor
from memebot.solkeys import Keypair, b58encode

PAIR = Keypair(b"\1" * 32)
MESSAGE = bytes([1, 0, 0, 1]) + PAIR.public + b"\3" * 32 + b"\0"
SWAP = base64.b64encode(b"\1" + bytes(64) + MESSAGE).decode()


class Answer:
    def __init__(self, x, code=200):
        self.x, self.code = x, code

    def raise_for_status(self):
        if self.code != 200:
            raise requests.HTTPError(str(self.code))

    def json(self):
        if self.x is None:
            raise ValueError("not JSON")
        return self.x


class Jupiter:
    """broken: {host: what it does instead of answering}"""
    def __init__(self, broken):
        self.broken, self.asked = broken, []

    def ask(self, url, timeout, **what):
        host = url.split("/")[2]
        self.asked.append((host, url.rsplit("/", 1)[1]))
        bad = self.broken.get(host)
        if isinstance(bad, Exception):
            raise bad
        if bad:
            return bad
        return Answer({"outAmount": "5"} if "params" in what else {"swapTransaction": SWAP})
    get = post = ask


def executor(broken=(), **cfg):
    ex = JupiterExecutor(ExecConfig(**cfg), b58encode(b"\1" * 32 + PAIR.public))
    ex.s, ex.sent = Jupiter(dict(broken)), []
    ex._rpc = lambda method, params: ex.sent.append((method, base64.b64decode(params[0]))) or "name"
    ex._confirm = lambda sig, timeout=60: True
    return ex


def test_the_new_address_first():
    ex = executor()
    assert ex._swap(SOL_MINT, "coin", 1000) == ({"outAmount": "5"}, "name")
    assert ex.s.asked == [("api.jup.ag", "quote"), ("api.jup.ag", "swap")]
    assert ex.sent == [("sendTransaction", b"\1" + PAIR.sign(MESSAGE) + MESSAGE)]


@pytest.mark.parametrize("bad", [requests.ConnectionError("gone"), requests.Timeout("slow"), Answer({}, 404),
                                 Answer({}, 429), Answer(None)])
def test_the_other_address_as_a_backup(bad):
    ex = executor({"api.jup.ag": bad})
    assert ex._swap(SOL_MINT, "coin", 1000)[1] == "name" and len(ex.sent) == 1
    assert [host for host, _ in ex.s.asked] == ["api.jup.ag", "lite-api.jup.ag"] * 2
    ex = executor({"api.jup.ag": bad, "lite-api.jup.ag": bad})
    with pytest.raises((requests.RequestException, ValueError)):
        ex._swap(SOL_MINT, "coin", 1000)
    assert ex.sent == []


def test_an_address_of_ones_own_comes_first():
    ex = executor({"my.address": requests.ConnectionError("gone")}, jupiter_base="https://my.address/swap/v1")
    ex._swap(SOL_MINT, "coin", 1000)
    assert [host for host, _ in ex.s.asked] == ["my.address", "api.jup.ag"] * 2
    ex = executor(jupiter_base=JUPITER[1])               # the old default in someone's config
    ex._swap(SOL_MINT, "coin", 1000)
    assert {host for host, _ in ex.s.asked} == {"lite-api.jup.ag"}
