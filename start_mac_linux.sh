#!/usr/bin/env bash
# Run memebot; restarts automatically if it stops. Usage: ./start_mac_linux.sh
cd "$(dirname "$0")"
[ -f config.toml ] || cp config.example.toml config.toml
if [ ! -f telegram_token.txt ]; then
  read -rp "Paste your Telegram bot token from @BotFather: " t
  printf '%s' "$t" > telegram_token.txt && chmod 600 telegram_token.txt
fi
export MEMEBOT_TELEGRAM_TOKEN="$(cat telegram_token.txt)"
python3 -m pip install -q requests websocket-client solders "python-socketio[client]" numpy
if [ -f wallet_key.txt ]; then
  chmod 600 wallet_key.txt
  export MEMEBOT_PRIVATE_KEY="$(cat wallet_key.txt)"
  python3 -m pip install -q solders
  echo 'Wallet key found - set mode = "live" in config.toml to trade real SOL.'
fi
while true; do
  python3 -m memebot
  echo "memebot stopped - restarting in 10s (Ctrl+C twice to quit)"; sleep 10
done
