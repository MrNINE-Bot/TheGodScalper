@echo off
REM Double-click to run the arbitrage finder (alerts and practice money only, it never trades). Restarts automatically.
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python from https://python.org first ^(tick "Add Python to PATH"^). & pause & exit /b)
if not exist arbitrage_token.txt (
  echo The arbitrage finder needs its OWN Telegram bot - not the one of another bot here.
  echo In Telegram open @BotFather, send /newbot, and copy the token it gives you.
  set /p TOKEN=Paste the NEW bot's token here and press Enter: 
  call echo %%TOKEN%%> arbitrage_token.txt
)
python -m pip install -q requests
:loop
echo Starting arbitrage finder... (close this window to stop)
python -m memebot.arbitrage
echo arbitrage finder stopped - restarting in 10 seconds. Close the window to quit.
timeout /t 10
goto loop
