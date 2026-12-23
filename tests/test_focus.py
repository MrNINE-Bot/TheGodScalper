from memebot.config import ScanConfig
from memebot.strategy import entry_signal
from tests.test_strategy import snap as tsnap
from tests.test_telegram import make_bot


def say(bot, fake, text):
    bot.tg.handle_update({"update_id": 1, "message": {"chat": {"id": 42}, "text": text}})
    return fake.sent[-1]


def tap(bot, chat, data):
    bot.tg.handle_update({"update_id": 2, "callback_query": {
        "id": "q", "data": data, "message": {"chat": {"id": chat}}}})


def test_focus_menu_has_buttons(tmp_path):
    bot, fake = make_bot(tmp_path)
    m = say(bot, fake, "/focus")
    labels = [b["text"] for row in m["reply_markup"]["inline_keyboard"] for b in row]
    assert "🚀 New launches" in labels and "🛡 Safer" in labels


def test_button_tap_applies_preset_and_persists(tmp_path):
    bot, fake = make_bot(tmp_path)
    tap(bot, 42, "/focus launch")
    assert bot.cfg.scan.allowed_dexes == ["pumpfun"]
    assert bot.cfg.scan.min_liquidity_usd == 0 and bot.cfg.scan.max_fdv_usd == 70_000
    assert "New launches" in fake.sent[-1]["text"]
    bot2, _ = make_bot(tmp_path)
    assert bot2.cfg.scan.allowed_dexes == ["pumpfun"]
    assert bot2.settings.focus == "launch"


def test_stranger_button_tap_ignored(tmp_path):
    bot, fake = make_bot(tmp_path)
    tap(bot, 999, "/focus safer")
    assert fake.sent == [] and bot.settings.focus is None


def test_manual_filter_makes_focus_custom(tmp_path):
    bot, fake = make_bot(tmp_path)
    tap(bot, 42, "/focus graduated")
    say(bot, fake, "/set minfdv 50000")
    assert bot.settings.focus is None and bot.cfg.scan.min_fdv_usd == 50000
    assert "Custom" in say(bot, fake, "/filters")["text"]
    say(bot, fake, "/set tp 90")          # exits don't change focus label
    assert "Custom" in say(bot, fake, "/status")["text"]


def test_set_dex(tmp_path):
    bot, fake = make_bot(tmp_path)
    assert "graduated" in say(bot, fake, "/set dex pumpswap")["text"].lower()
    assert bot.cfg.scan.allowed_dexes == ["pumpswap"]
    say(bot, fake, "/set dex all")
    assert bot.cfg.scan.allowed_dexes == []
    assert "dex must be" in say(bot, fake, "/set dex <bad>")["text"]


def test_reset_restores_dex_and_filters(tmp_path):
    bot, fake = make_bot(tmp_path)
    before = (list(bot.cfg.scan.allowed_dexes), bot.cfg.scan.min_liquidity_usd)
    tap(bot, 42, "/focus safer")
    say(bot, fake, "/resetsettings")
    assert (bot.cfg.scan.allowed_dexes, bot.cfg.scan.min_liquidity_usd) == before


def test_min_mcap_filter():
    c = ScanConfig(min_fdv_usd=2_000_000)
    assert not entry_signal(tsnap(fdv=1_000_000), c)[0]
    assert entry_signal(tsnap(fdv=3_000_000), c)[0]


def test_every_choice_shows_how_it_did_in_testing(tmp_path):
    bot, fake = make_bot(tmp_path)
    ask = lambda t: say(bot, fake, t)["text"]
    menu = ask("/focus")
    assert menu.count("🧪") == 7                      # 4 presets, degen, runner, graduation
    assert "449 past buys: <b>-11% a trade</b>" in menu and "Not proven" in menu
    assert "-11% a trade" in ask("/focus graduated")
    assert "Not tested yet" in ask("/focus safer")
    assert "-11% a trade" in ask("/degen on")
    assert "185 past buys: <b>-1% a trade</b>" in ask("/runner on")
    assert "-7% a trade" in ask("/kol on") and "past buys" not in ask("/kol off")


def test_tested_follows_what_the_bot_trades_now(tmp_path):
    bot, fake = make_bot(tmp_path)
    st = bot.settings
    assert "58 past buys" in st.tested()              # config.toml's own filters
    say(bot, fake, "/set minfdv 50000")
    assert "Not tested yet" in st.tested()            # hand-made filters
    say(bot, fake, "/focus momentum")
    assert "110 past buys" in st.tested()
    say(bot, fake, "/degen on")
    assert "449 past buys" in st.tested()
