import argparse
import logging

from .bot import Bot
import shutil
from pathlib import Path

from .config import ConfigTypo, load_config
from .telegram import any_window


def repair_config(path: str, err: Exception):
    """config.toml has a typo: keep it as config.broken.toml and start from the example (paper mode)."""
    cfg_path = Path(path)
    example = cfg_path.with_name("config.example.toml")
    print(err)
    if not example.exists():
        raise SystemExit(1)
    broken = cfg_path.with_name("config.broken.toml")
    shutil.copyfile(cfg_path, broken)
    shutil.copyfile(example, cfg_path)
    print(f"\nFixed: your old file is saved as {broken.name} and {cfg_path.name} was reset to the "
          "default settings (PAPER mode, no real money). Settings changed with /set in Telegram are "
          "kept. Set mode = \"live\" again only when you want to trade real SOL.\n")
    logging.getLogger("memebot").warning("config.toml had a typo; reset to defaults (paper mode)")
    return load_config(path)


def main():
    any_window()
    ap = argparse.ArgumentParser(prog="memebot", description="Solana memecoin trading bot")
    ap.add_argument("-c", "--config", default="config.toml")
    ap.add_argument("--once", action="store_true", help="run a single scan cycle")
    ap.add_argument("-v", "--verbose", action="store_true", help="show skip reasons")
    ap.add_argument("--stats", action="store_true", help="print trade stats and exit")
    ap.add_argument("--telegram-chat-id", action="store_true",
                    help="show chat ids that messaged your bot (setup helper)")
    ap.add_argument("--telegram-test", action="store_true",
                    help="send a test message + current status to Telegram")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    try:
        cfg = load_config(args.config)
    except ConfigTypo as e:
        cfg = repair_config(args.config, e)
    if args.telegram_chat_id:
        if not cfg.telegram.token:
            raise SystemExit("set MEMEBOT_TELEGRAM_TOKEN first (get it from @BotFather)")
        from .telegram import discover_chat_id
        discover_chat_id(cfg.telegram.token)
        return
    if cfg.execution.mode == "live":
        print("\n*** LIVE MODE: real funds will be traded. Ctrl+C within 5s to abort. ***\n")
        import time; time.sleep(5)

    bot = Bot(cfg)
    if args.telegram_test:
        if not bot.tg or not bot.tg.chat_id:
            raise SystemExit("telegram not ready: set MEMEBOT_TELEGRAM_TOKEN, start the bot "
                             "and send it /start in Telegram first")
        bot.tg.send_now("✅ memebot test message\n\n" + bot.status_text())
        print("sent - check Telegram")
        return
    if args.stats:
        print(bot.pf.stats())
        for t in bot.pf.trades[-20:]:
            print(f"{t.side:4} {t.symbol:10} {t.sol:.4f} SOL pnl {t.pnl_sol:+.4f} {t.reason}")
        return
    bot.run(once=args.once)


if __name__ == "__main__":
    main()
