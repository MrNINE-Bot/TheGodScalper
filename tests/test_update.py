"""update.bat: the newest version comes into the folder, the user's own files stay."""
import io
import zipfile
from pathlib import Path

import pytest
import requests

from memebot import trader as T
from memebot import update as U

NEW = {"README.md": b"new", "memebot/__main__.py": b"new code", "memebot/update.py": b"same", "tools/x/y.py": b"y"}
OWN = {"trader_wallet_key.txt": b"secret", "trader.json": b"{}", "config.toml": b"mode = 'paper'",
       "runner_data/launches.jsonl": b"[]"}


class Answer:
    def __init__(self, files, status=200, top="TheGodScalper-main/"):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr(top, "")
            for name, content in files.items():
                z.writestr(top + name, content)
        self.status_code, self.content = status, b.getvalue()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "trader_runs", lambda: False)
    for name, content in (OWN | {"README.md": b"old", "memebot/__main__.py": b"old code",
                                 "memebot/update.py": b"same"}).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(content)
    return tmp_path


def inside(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def run(folder, answer):
    def get(url, timeout):
        if isinstance(answer, Exception):
            raise answer
        assert url.startswith("https://github.com/MrNINE-Bot/TheGodScalper/")
        return answer
    return U.main(folder, get, lambda text: "")


def test_new_files_come_and_own_files_stay(folder, capsys):
    assert run(folder, Answer(NEW)) == 0
    have = inside(folder)
    backup = have.pop(U.BACKUP)
    assert have == OWN | NEW
    with zipfile.ZipFile(io.BytesIO(backup)) as z:
        assert {n: z.read(n) for n in z.namelist()} == {"README.md": b"old", "memebot/__main__.py": b"old code"}
    assert "3 files are new" in capsys.readouterr().out
    assert run(folder, Answer(NEW)) == 0
    assert "already have the newest version" in capsys.readouterr().out and inside(folder)[U.BACKUP] == backup


@pytest.mark.parametrize("answer", [
    requests.ConnectionError("no internet"), Answer(NEW, status=404), Answer({"README.md": b"something else"}),
    Answer(NEW | {"../../evil.py": b"x"}), Answer(NEW | {"C:\\evil.py": b"x"})])
def test_a_bad_download_changes_nothing(folder, answer, capsys):
    before = inside(folder)
    assert run(folder, answer) == 1
    assert inside(folder) == before and "Nothing was changed" in capsys.readouterr().out


def test_a_cut_off_download_changes_nothing(folder, capsys):
    before, answer = inside(folder), Answer(NEW)
    answer.content = answer.content[:-40]
    assert run(folder, answer) == 1 and inside(folder) == before


def test_all_files_or_none(folder, monkeypatch, capsys):
    before, write = inside(folder), Path.write_bytes

    def locked(self, content):
        if self.name == "__main__.py":
            raise PermissionError(13, "in use", str(self))
        return write(self, content)
    monkeypatch.setattr(Path, "write_bytes", locked)
    assert run(folder, Answer({"a/new.py": b"1"} | NEW)) == 1
    have = inside(folder)
    del have[U.BACKUP]
    assert have == before and "still have the old version" in capsys.readouterr().out


def test_not_while_the_trader_runs_and_not_in_a_git_folder(folder, monkeypatch, capsys):
    before = inside(folder)
    monkeypatch.setattr(U, "trader_runs", lambda: True)
    assert run(folder, Answer(NEW)) == 1 and "still running" in capsys.readouterr().out
    (folder / ".git").mkdir()
    assert run(folder, Answer(NEW)) == 1 and "git pull" in capsys.readouterr().out
    assert inside(folder) == before


def test_it_notices_the_running_trader():
    s = T.only_one(0)                                    # any free port
    port = s.getsockname()[1]
    assert U.trader_runs(port)
    s.close()
    assert not U.trader_runs(port)
    assert U.trader_runs.__defaults__ == T.only_one.__defaults__


def test_windows_can_run_it():
    b = (Path(__file__).parent.parent / "update.bat").read_bytes()
    assert b.count(b"\n") == b.count(b"\r\n") > 3 and b.isascii()
    assert b.rstrip().endswith(b"python -m memebot.update & pause & exit /b")
