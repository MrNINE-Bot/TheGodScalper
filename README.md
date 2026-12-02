# memebot: Solana memecoin trading bot

Scans DexScreener for trending or new Solana tokens and filters them on liquidity,
volume, age, buy pressure and momentum. It screens the survivors with RugCheck,
then buys. Positions are managed with take-profit, stop-loss, trailing stop and
max-hold exits. It trades **paper** (simulated) by default. **Live** mode swaps
through Jupiter.

## Quick start
```bash
pip install -r requirements.txt
cp config.example.toml config.toml
python -m memebot            # paper trading loop (Ctrl+C to stop; state resumes)
python -m memebot --once -v  # one cycle, show why each token was skipped
python -m memebot --stats    # PnL summary and recent trades
python -m pytest -q
```

## Telegram progress & control
1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token it gives you.
2. Open your new bot and send it `/start`.
3. Run:
   ```bash
   export MEMEBOT_TELEGRAM_TOKEN=<token>
   python -m memebot --telegram-chat-id      # prints your chat id
   export MEMEBOT_TELEGRAM_CHAT_ID=<id>
   python -m memebot --telegram-test         # sends a test message
   python -m memebot                         # run with alerts on
   ```
You get messages for every buy and sell (with PnL and reason), errors, the
daily loss limit, and a status summary every `summary_min` minutes.

Commands (accepted only from your chat id): `/status` `/positions` `/trades`
`/pause` `/resume` `/closeall` `/help`.

## Live mode (real money)
1. Use a **fresh burner wallet** that holds only what you can afford to lose.
2. `export MEMEBOT_PRIVATE_KEY=<base58>`. Set `MEMEBOT_RPC_URL` to a paid RPC.
3. Set `mode = "live"` in config.toml. Start with a tiny `position_size_sol`.

## Layout
| file | role |
|---|---|
| `dexscreener.py` | token discovery + pair stats |
| `safety.py` | RugCheck screening (fails closed) |
| `strategy.py` | entry filters / exit rules (pure, tested) |
| `executor.py` | paper fills or Jupiter swaps + RPC |
| `portfolio.py` | positions, PnL, daily loss limit, JSON state |
| `telegram.py` | alerts + remote commands |
| `bot.py` | main loop |

## Run 24/7 on a server
**Docker** (simplest):
```bash
cp .env.example .env              # fill in your Telegram token / chat id
cp config.example.toml data/config.toml
docker compose up -d --build
docker compose logs -f            # watch logs
docker compose down               # stop (state is saved in data/)
```
**systemd** (no Docker): copy the project to `/opt/memebot`, create
`.venv` with `pip install -r requirements.txt`, put secrets in `/opt/memebot/.env`,
then follow the comments in `deploy/memebot.service`.

Both restart the bot automatically if it crashes or the server reboots.

## Risks
Most memecoins go to zero. Rugs, honeypots, sandwich/MEV bots and slippage
will eat edge that looks good on paper. Paper results overstate live results.
Run paper mode for a while before risking anything. Nothing here is financial advice.
