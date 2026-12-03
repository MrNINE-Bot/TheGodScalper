@echo off
REM Double-click to run memebot. Restarts automatically if it stops.
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python from https://python.org first ^(tick "Add Python to PATH"^). & pause & exit /b)
if not exist config.toml copy config.example.toml config.toml >nul
if not exist telegram_token.txt (
  set /p TOKEN=Paste your Telegram bot token from @BotFather and press Enter: 
  call echo %%TOKEN%%> telegram_token.txt
)
set /p MEMEBOT_TELEGRAM_TOKEN=<telegram_token.txt
python -m pip install -q requests websocket-client solders "python-socketio[client]" numpy
if exist wallet_key.txt (
  set /p MEMEBOT_PRIVATE_KEY=<wallet_key.txt
  python -m pip install -q solders
  echo Wallet key found - set mode = "live" in config.toml to trade real SOL.
)
:loop
echo Starting memebot... (close this window to stop)
python -m memebot
echo memebot stopped - restarting in 10 seconds. Close the window to quit.
timeout /t 10
goto loop
