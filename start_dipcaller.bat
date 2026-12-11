@echo off
REM Double-click to run the dip caller (alerts only, it never trades). Restarts automatically.
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python from https://python.org first ^(tick "Add Python to PATH"^). & pause & exit /b)
if not exist dipcaller_token.txt (
  echo The dip caller needs its OWN Telegram bot - not the memebot one.
  echo In Telegram open @BotFather, send /newbot, and copy the token it gives you.
  set /p TOKEN=Paste the NEW bot's token here and press Enter: 
  call echo %%TOKEN%%> dipcaller_token.txt
)
python -m pip install -q requests websocket-client
if exist rpc_url.txt set /p MEMEBOT_RPC_URL=<rpc_url.txt
:loop
echo Starting dip caller... (close this window to stop)
python -m memebot.dipcaller
echo dip caller stopped - restarting in 10 seconds. Close the window to quit.
timeout /t 10
goto loop
