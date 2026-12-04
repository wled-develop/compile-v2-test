"""Shared helpers of the v2 build scripts (CMP-19, CMP-20).

All inputs of the workflow arrive as environment variables (never via ${{ }} in a shell line) and are checked
here again, independent of the server: the workflow can also be started by hand.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent

# the same allow-list as server/v2/config.php
REPO_URL = re.compile(
    r"^https://github\.com/(wled/WLED|MoonModules/WLED-MM)/archive/refs/(heads|tags)/[A-Za-z0-9._/+%-]{1,200}\.zip$"
)
IDENT = re.compile(r"^(01)?\d{14}[A-Za-z0-9]{10}$")
DATE = re.compile(r"^\d{8}$")
ENV = re.compile(r"^[A-Za-z0-9_.-]{0,64}$")
HACKS = re.compile(r"^(\d{1,3}(;\d{1,3})*)?$")
CUSTOM_ENV = "custom_build"
MAX_ENVTEXT = 32000


class OrderError(Exception):
    pass


def load_hacks() -> dict[int, dict]:
    data = json.loads((SCRIPTS / "hacks.json").read_text(encoding="utf-8"))
    return {h["id"]: h for h in data["hacks"]}


def read_order(env: dict[str, str] | None = None) -> dict:
    """The build order from IN_* variables, checked; raises OrderError."""
    e = os.environ if env is None else env
    order = {
        "envtext": e.get("IN_ENVTEXT", "").replace("\r\n", "\n"),
        "ident": e.get("IN_IDENT", ""),
        "date": e.get("IN_DATE", ""),
        "repo_url": e.get("IN_REPO_URL", ""),
        "env": e.get("IN_ENV", ""),
        "hacks": e.get("IN_HACKS", ""),
    }
    if not IDENT.match(order["ident"]):
        raise OrderError("ident")
    if not DATE.match(order["date"]) or order["ident"][-24:-16] != order["date"]:
        raise OrderError("date")
    if not REPO_URL.match(order["repo_url"]) or ".." in order["repo_url"]:
        raise OrderError("repo_url")
    if not ENV.match(order["env"]):
        raise OrderError("env")
    if not HACKS.match(order["hacks"]):
        raise OrderError("hacks")
    known = load_hacks()
    ids = [int(x) for x in order["hacks"].split(";") if x]
    if any(i not in known for i in ids):
        raise OrderError("hacks")
    order["hack_ids"] = sorted(set(ids))
    text = order["envtext"]
    if not text.startswith(f"[env:{CUSTOM_ENV}]\n") or len(text) > MAX_ENVTEXT or "\0" in text:
        raise OrderError("envtext")
    return order


def out_dir() -> Path:
    p = Path(os.environ.get("OUT", "out"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def log(text: str) -> None:
    """append to log.txt (the build log users see) and echo to the workflow log"""
    with open(out_dir() / "log.txt", "a", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    print(text, flush=True)


def run_logged(cmd: list[str], cwd: Path | str, env: dict[str, str] | None = None) -> int:
    """run a command, its output goes into log.txt; returns the exit code"""
    with open(out_dir() / "log.txt", "a", encoding="utf-8") as f:
        f.write(f"$ {' '.join(cmd)}\n")
        f.flush()
        p = subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, env=env)
        f.write(f"(exit code {p.returncode})\n")
    return p.returncode


def fail(msg: str) -> None:
    log(f"ERROR: {msg}")
    sys.exit(1)
