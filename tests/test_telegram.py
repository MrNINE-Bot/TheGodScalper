import time

from memebot.bot import Bot
from memebot.config import Config
from memebot.dexscreener import PairSnapshot
from memebot.portfolio import Position
from memebot.telegram import Telegram, plain, swap_link


class FakeResp:
    def __init__(self, data):
        self.data, self.status_code = data, 200

    def json(self):
        return self.data


class FakeSession:
    def __init__(self):
        self.sent = []

    def post(self, url, json=None, timeout=None):
        method = url.rsplit("/", 1)[1]
        if method == "sendMessage":
            self.sent.append(json)
            return FakeResp({"ok": True, "result": {}})
        return FakeResp({"ok": True, "result": []})


def snap(token="T1", price=2e-6):
    return PairSnapshot(token=token, symbol="PEPE<3", pair_address="P", dex="ray",
                        quote_symbol="SOL", price_native=price, price_usd=0, liquidity_usd=5e4,
                        fdv=1e6, volume_m5=0, volume_h1=0, buys_m5=0, sells_m5=0,
                        change_m5=0, change_h1=0, created_at_ms=0)


def make_bot(tmp_path):
    cfg = Config()
    cfg.execution.state_file = str(tmp_path / "s.json")
    cfg.telegram.token, cfg.telegram.chat_id = "TOKEN", "42"
    cfg.scan.use_geckoterminal = False
    bot = Bot(cfg)
    fake = FakeSession()
    bot.tg.s = fake
    bot.tg.send = bot.tg.send_now          # synchronous for tests
    return bot, fake


def update(chat_id, text):
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


def test_ignores_other_chats(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.tg.handle_update(update(999, "/closeall"))
    assert fake.sent == [] and not bot.close_all_requested


def test_status_and_pause(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.pf.open(Position("T1", "PEPE<3", 1e-6, 1e5, 0.1, time.time(), 1e-6))
    bot.last_snaps = {"T1": snap()}
    bot.tg.handle_update(update(42, "/status@MyBot"))
    txt = fake.sent[-1]["text"]
    assert "Equity" in txt and "+100.0%" in txt and "PEPE&lt;3" in txt  # html-escaped
    bot.tg.handle_update(update(42, "/pause"))
    assert bot.paused
    bot.tg.handle_update(update(42, "/nonsense"))
    assert "commands" in fake.sent[-1]["text"]


def test_closeall_sells_and_notifies(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.pf.open(Position("T1", "PEPE<3", 1e-6, 1e5, 0.1, time.time(), 1e-6))
    bot.tg.handle_update(update(42, "/closeall"))
    assert bot.close_all_requested and bot.paused
    bot.dex.discover_tokens = lambda: []
    bot.dex.best_pairs = lambda toks: {"T1": snap(price=1.5e-6)}
    bot.tick()
    assert not bot.pf.positions
    assert any("SELL" in m["text"] and "manual /closeall" in m["text"] for m in fake.sent)


def test_buy_notification(tmp_path):
    bot, fake = make_bot(tmp_path)
    bot.safety.is_safe = lambda t: (True, "score 1")
    bot.safety.crowd = lambda t: (True, "")
    import memebot.bot as botmod
    orig = botmod.entry_signal
    botmod.entry_signal = lambda s, c: (True, "momentum")
    try:
        bot.look_for_entries(["T1"], {"T1": snap()})
    finally:
        botmod.entry_signal = orig
    assert "T1" in bot.pf.positions
    assert "BUY" in fake.sent[-1]["text"] and fake.sent[-1]["chat_id"] == "42"


def test_first_start_claims_owner(tmp_path):
    cfg = Config()
    cfg.execution.state_file = str(tmp_path / "s.json")
    cfg.telegram.token = "TOKEN"
    bot = Bot(cfg)
    fake = FakeSession()
    bot.tg.s = fake
    bot.tg.send = lambda m: bot.tg.chat_id and bot.tg.send_now(m)
    bot.tg.handle_update(update(7, "/status"))      # no owner yet: ignored
    assert fake.sent == []
    bot.tg.handle_update(update(7, "/start"))
    assert bot.tg.chat_id == "7" and "Linked" in fake.sent[-1]["text"]
    bot.tg.handle_update(update(8, "/start"))       # second person can't take over
    assert bot.tg.chat_id == "7" and len(fake.sent) == 1
    bot2 = Bot(cfg)                                 # persisted across restarts
    assert bot2.tg.chat_id == "7"


def test_missing_tokens_dropped_once(tmp_path):
    from memebot.executor import Fill
    bot, fake = make_bot(tmp_path)
    bot.pf.open(Position("T1", "GHOST", 1e-6, 1e5, 0.1, time.time() - 9999, 1e-6))
    bot.exec.sell = lambda *a: Fill(False, error="no token balance")
    bot.manage_positions({"T1": snap(price=1e-6)})
    bot.manage_positions({"T1": snap(price=1e-6)})
    assert not bot.pf.positions
    assert sum("not in your wallet" in m["text"] for m in fake.sent) == 1


def test_swap_link():
    text = swap_link("GIVE", "GET")
    url = "https://jup.ag/swap?sell=GIVE&buy=GET"
    assert f'<a href="{url.replace("&", "&amp;")}">swap</a>' in text
    # Phantom's own format: https://docs.phantom.com/phantom-deeplinks/other-methods/browse
    assert ("https://phantom.com/ul/browse/https%3A%2F%2Fjup.ag%2Fswap%3Fsell%3DGIVE%26buy%3DGET"
            "?ref=https%3A%2F%2Fjup.ag") in text
    assert plain(f"<b>Buy</b> A&amp;B: {text}").startswith(f"Buy A&B: swap: {url} or in the Phantom app: https://")
