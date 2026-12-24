@echo off
REM Double-click to run the crash trader. It starts with practice money. Restarts automatically.
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python from https://python.org first ^(tick "Add Python to PATH"^). & pause & exit /b)
if not exist trader_token.txt (
  echo The crash trader needs its OWN Telegram bot - not the memebot's and not the dip caller's.
  echo In Telegram open @BotFather, send /newbot, and copy the token it gives you.
  set /p TOKEN=Paste the NEW bot's token here and press Enter: 
  call echo %%TOKEN%%> trader_token.txt
)
python -m pip install -q requests
:loop
echo Starting crash trader... (close this window to stop)
python -m memebot.trader
echo crash trader stopped - restarting in 10 seconds. Close the window to quit.
timeout /t 10
goto loop
