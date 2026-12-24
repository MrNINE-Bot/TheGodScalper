"""Brings the newest version of the bots from GitHub into this folder.

    python -m memebot.update            Windows: update.bat

Your own files (tokens, keys, settings, results) stay as they are: they aren't part of the download. The files it
replaces are kept in before_update.zip.
"""
from __future__ import annotations

import io
import socket
import sys
import zipfile
from pathlib import Path, PurePosixPath

import requests                         # and nothing of the bots: this must also work when one of them is broken

URL = "https://github.com/MrNINE-Bot/TheGodScalper/archive/refs/heads/main.zip"
BACKUP = "before_update.zip"


def trader_runs(port: int = 47653) -> bool:
    """The running crash trader holds this port of the PC (trader.only_one)."""
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def newest(get=requests.get) -> dict:
    """{path: content} of the newest version, checked."""
    r = get(URL, timeout=60)
    if r.status_code != 200:
        raise ValueError(f"GitHub answers with {r.status_code}")
    files = {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for f in z.infolist():
            path = PurePosixPath(f.filename)
            if path.is_absolute() or any(p == ".." or set(p) & set("\\:") for p in path.parts):
                raise ValueError("there are strange file names in it")
            if not f.is_dir():
                files["/".join(path.parts[1:])] = z.read(f)      # without the folder that holds everything
    if not {"README.md", "memebot/__main__.py", "memebot/update.py"} <= set(files):
        raise ValueError("parts of the bots are missing in it")
    return files


def update(folder: Path, files: dict) -> list:
    """Writes the files that are new or different, all of them or none. Answers with their names."""
    old = {name: (folder / name).read_bytes() if (folder / name).exists() else None for name in files}
    new = [name for name in files if files[name] != old[name]]
    if not new:
        return []
    with zipfile.ZipFile(folder / BACKUP, "w", zipfile.ZIP_DEFLATED) as z:
        for name in new:
            if old[name] is not None:
                z.writestr(name, old[name])
    try:
        for name in new:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(files[name])
    except OSError:
        for name in new:                                         # back to the old version
            try:
                if old[name] is None:
                    (folder / name).unlink(missing_ok=True)
                elif (folder / name).read_bytes() != old[name]:
                    (folder / name).write_bytes(old[name])
            except OSError as e:
                print(f"Please take {name} out of {BACKUP} again ({e}).")
        raise
    return new


def main(folder: Path = Path(__file__).resolve().parent.parent, get=requests.get, ask=input) -> int:
    if (folder / ".git").exists():
        print("This folder belongs to git. Please use: git pull")
        return 1
    if trader_runs():
        print("The crash trader is still running. Close its window, and those of the other bots, then try again.")
        return 1
    ask("Close the windows of all bots now. Then press Enter here to get the newest version. ")
    print("Downloading ...")
    try:
        new = update(folder, newest(get))
    except (requests.RequestException, ValueError, zipfile.BadZipFile) as e:
        print(f"That didn't work: {type(e).__name__}: {e}\nNothing was changed. Please try again later.")
        return 1
    except OSError as e:
        print(f"A file couldn't be written: {e}\nYou still have the old version. Is a bot still running? Close it and "
              "try again.")
        return 1
    print(f"Done: {len(new)} files are new. Your tokens, keys, settings and results stayed as they were.\nStart your "
          "bots again now." if new else "You already have the newest version. Start your bots again now.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
