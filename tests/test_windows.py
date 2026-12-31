"""The four programs in a window (or a file) that knows only the old Windows letters: an emoji must not stop them."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = str(Path(__file__).resolve().parent.parent)
TRADER = """
from memebot import trader as T
T.only_one = lambda: T.socket.socket()
T.stay_awake = lambda: None
T.Trader.run = lambda self, stop: self.send("\U0001f916 still here")
T.main()
"""
ARBITRAGE = """
from memebot import arbitrage as A
A.only_one = lambda *a, **k: A.threading.Lock()
A.stay_awake = lambda: None
def run(self, stop):
    self.send("\U0001f916 still here")
    raise SystemExit
A.Finder.run = run
A.main()
"""
DIP_CALLER = """
from memebot import dipcaller as D
class Caller(D.DipCaller):
    def __init__(self, *a, send=print, **k):
        send("\U0001f916 still here")
        raise SystemExit
D.DipCaller = Caller
D.main()
"""
MEMEBOT = """
import sys
from memebot import __main__ as M
class Bot:
    def __init__(self, *a, **k):
        print("\U0001f916 still here")
        raise SystemExit
M.Bot = Bot
sys.argv = ["memebot", "-c", "none.toml", "--stats"]
M.main()
"""


@pytest.mark.parametrize("code", [TRADER, ARBITRAGE, DIP_CALLER, MEMEBOT],
                         ids=["trader", "arbitrage", "dip caller", "memebot"])
def test_a_window_without_emojis(tmp_path, code):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMEBOT_")}
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, timeout=60,
                       env=env | {"PYTHONPATH": ROOT, "PYTHONIOENCODING": "cp1252"})
    assert r.returncode == 0, r.stderr[-800:].decode()
    assert b"? still here" in r.stdout
