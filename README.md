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
1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Put it in `.env` as `MEMEBOT_TELEGRAM_TOKEN=...` (or `export` it) and start memebot.
3. Open your bot in Telegram and send `/start`. The first chat to do so becomes
   the owner (saved in `telegram_owner.txt` next to the state file). Everyone else
   is ignored. To re-link, delete that file and send `/start` again.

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

## Run 24/7 on your own computer
1. Install Python from https://python.org (Windows: tick **"Add Python to PATH"**).
2. Download this repo (green **Code** button → **Download ZIP**, then unzip it).
3. Start it:
   - **Windows:** double-click `start_windows.bat`
   - **Mac/Linux:** run `./start_mac_linux.sh` in a terminal
4. Paste your BotFather token when asked (asked only the first time).
5. Send `/start` to your bot in Telegram.

Keep the computer awake. On Windows: Settings → System → Power → Sleep = **Never**.
On a Mac: System Settings → Energy → **Prevent automatic sleeping**.

## Run on an Android phone (free, no server)
1. Install **Termux** from F-Droid (the Play Store version is outdated).
2. In Termux:
   ```bash
   pkg update && pkg install -y python git
   git clone https://github.com/MrNINE-Bot/TheGodScalper.git && cd TheGodScalper
   pip install requests
   cp config.example.toml config.toml
   export MEMEBOT_TELEGRAM_TOKEN=<token from BotFather>
   termux-wake-lock          # keep running with the screen off
   python -m memebot
   ```
3. Send `/start` to your bot in Telegram.

The bot only runs while the phone is on, online and Termux is open. Use a server for 24/7.

## Risks
Most memecoins go to zero. Rugs, honeypots, sandwich/MEV bots and slippage
will eat edge that looks good on paper. Paper results overstate live results.
Run paper mode for a while before risking anything. Nothing here is financial advice.
