@echo off
REM Double-click to get the newest version of all bots. Your tokens, keys, settings and results stay.
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python from https://python.org first ^(tick "Add Python to PATH"^). & pause & exit /b)
REM one line, because this file may be replaced while it runs
python -m pip install -q requests & python -m memebot.update & pause & exit /b
