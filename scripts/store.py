"""Step "Store result": result.json plus the files of out/ into <date>/<ident>/ of this repository.

Runs always (also after a failed build), so log.txt and result.json are there in every case; the page waits for
result.json (CMP-30). The folder is new for every build, so a rejected push is solved by fetching again and
re-adding the same folder (several builds can finish at the same time).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import OrderError, out_dir, read_order  # noqa: E402

KEEP = ["log.txt", "build-info.json", "pio-config.json", "bootloader.bin", "partitions.bin", "boot_app0.bin", "wled.bin"]


def result(order: dict, outcomes: dict[str, str], files: list[str]) -> dict:
    ok = outcomes.get("compile") == "success" and outcomes.get("package") == "success" and "wled.bin" in files
    return {
        "schema": 1,
        "ok": ok,
        "ident": order["ident"],
        "date": order["date"],
        "env": order["env"],
        "repo_url": order["repo_url"],
        "hacks": order["hack_ids"],
        "steps": outcomes,
        "files": sorted(files),
        "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True)


def main() -> int:
    try:
        order = read_order()
    except OrderError as e:
        print(f"invalid order ({e}), nothing stored")
        return 1
    out = out_dir()
    files = [f for f in KEEP if (out / f).is_file()]
    outcomes = {k: os.environ.get(f"OUTCOME_{k.upper()}", "skipped") for k in ("source", "compile", "package")}
    res = result(order, outcomes, files)
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    folder = Path(order["date"]) / order["ident"]
    for attempt in range(1, 6):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            # only the new folder is checked out: the results repository is large
            git("clone", "--depth", "1", "--filter=blob:none", "--no-checkout", f"https://x-access-token:{token}@github.com/{repo}.git", str(work), cwd=Path(tmp))
            git("sparse-checkout", "set", "--no-cone", f"/{folder.as_posix()}/", cwd=work)
            git("checkout", cwd=work)
            dest = work / folder
            dest.mkdir(parents=True, exist_ok=True)
            for f in files:
                shutil.copyfile(out / f, dest / f)
            (dest / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
            git("-c", "user.name=GitHub Actions Bot", "-c", "user.email=<>", "add", "--sparse", folder.as_posix(), cwd=work)
            git("-c", "user.name=GitHub Actions Bot", "-c", "user.email=<>", "commit", "-q", "-m", f"Build {order['ident']}", cwd=work)
            p = subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=work)
            if p.returncode == 0:
                print(f"stored {folder} ({'ok' if res['ok'] else 'failed'})")
                return 0
        print(f"push rejected (attempt {attempt}), trying again")
        time.sleep(3 * attempt)
    return 1


if __name__ == "__main__":
    sys.exit(main())
