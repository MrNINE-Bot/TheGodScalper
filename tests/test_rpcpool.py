import json
import threading
import types

from memebot import rpcpool
from memebot.rpcpool import PUBLIC_WS, WsFailover

HELIUS = "wss://mainnet.helius-rpc.com/?api-key=SECRET"


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def test_switches_on_429_and_goes_back_later(caplog):
    clk = Clock()
    rpc = WsFailover(HELIUS, clock=clk)
    assert rpc.url == HELIUS
    assert rpc.failed(Exception("Handshake status 429 Too Many Requests"))
    assert rpc.url == PUBLIC_WS and rpc.on_fallback
    assert not rpc.time_to_go_back()
    clk.t += rpcpool.RETRY_PRIMARY_SEC
    assert rpc.time_to_go_back() and rpc.url == HELIUS
    assert "SECRET" not in caplog.text            # key never logged


def test_single_drop_does_not_switch_but_repeated_drops_do():
    clk = Clock()
    rpc = WsFailover(HELIUS, clock=clk)
    assert not rpc.failed(Exception("Invalid close opcode 1006"))
    assert not rpc.failed(Exception("Invalid close opcode 1006"))
    assert rpc.failed(Exception("Invalid close opcode 1006"))      # 3 in 2 min
    assert rpc.url == PUBLIC_WS


def test_public_only_never_switches():
    rpc = WsFailover(PUBLIC_WS)
    assert not rpc.failed(Exception("429"))
    assert rpc.url == PUBLIC_WS


def test_dip_caller_falls_back_when_helius_rate_limits(monkeypatch):
    from memebot.dipcaller import DipCaller
    stop = threading.Event()
    used = []

    class FakeWs:
        def __init__(self):
            self.n = 0

        def send(self, m):
            pass

        def recv(self):
            self.n += 1
            if self.n == 1:
                return json.dumps({"jsonrpc": "2.0", "result": 1, "id": 1})
            stop.set()
            return json.dumps({"params": {"result": {"value": {"err": None, "logs": []}}}})

        def close(self):
            pass

    def connect(url, timeout=30):
        used.append(url)
        if "helius" in url:
            raise Exception("Handshake status 429 Too Many Requests")
        return FakeWs()

    monkeypatch.setitem(__import__("sys").modules, "websocket",
                        types.SimpleNamespace(create_connection=connect))
    dc = DipCaller(send=lambda m: None, calls_path=None)
    dc.stream(HELIUS, stop)
    assert used == [HELIUS, PUBLIC_WS]
    assert "api.mainnet-beta.solana.com" in dc.status()
    assert "backup" in dc.status()


def test_memebot_chain_feed_falls_back(monkeypatch, tmp_path):
    from memebot.chainfeed import ChainLaunches as ChainFeed
    used = []
    feed = ChainFeed("https://mainnet.helius-rpc.com/?api-key=SECRET", smart_path=str(tmp_path / "s.json"))

    class FakeWs:
        n = 0

        def send(self, m):
            pass

        def recv(self):
            FakeWs.n += 1
            if FakeWs.n == 1:
                return json.dumps({"jsonrpc": "2.0", "result": 1, "id": 1})
            feed._stop.set()
            return json.dumps({"params": {"result": {"value": {"err": None, "logs": []}}}})

        def close(self):
            pass

    def connect(url, timeout=30):
        used.append(url)
        if "helius" in url:
            raise Exception("Handshake status 429 Too Many Requests")
        return FakeWs()

    monkeypatch.setitem(__import__("sys").modules, "websocket",
                        types.SimpleNamespace(create_connection=connect,
                                              WebSocketTimeoutException=TimeoutError))
    feed._run()
    assert used == [HELIUS, PUBLIC_WS]
    assert "via api.mainnet-beta.solana.com (backup" in feed.stats()
