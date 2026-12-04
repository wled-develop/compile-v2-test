"""Retention of build results (30 days, owner decision 2026-12-04; privacy text of the compiler).

1. remove: result folders <YYYYMMDD>/ older than the limit leave the current tree (one normal commit).
2. compact: the history of main becomes a single commit with the current tree, so removed results are no longer
   reachable through old commits either (public repository) and the repository stops growing. Only done when no
   build of either workflow is queued or running: the legacy workflow ends with "git pull --rebase" on a full clone
   and would push the old history back if main changed under it.

Works on a blobless shallow clone (results are never downloaded). Usage:
  python scripts/retention.py remove --days 30
  python scripts/retention.py compact
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DATE_DIR = re.compile(r"^\d{8}$")
WORKFLOWS = ["wled-compile.yaml", "wled-compile-v2.yaml"]


def git(*args: str, cwd: Path, capture: bool = False) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, check=True, text=True, capture_output=capture)
    return p.stdout.strip() if capture else ""


def expired(names: list[str], today: date, days: int) -> list[str]:
    """date folders older than `days` (a folder of exactly `days` days stays)"""
    out = []
    for n in names:
        if not DATE_DIR.match(n):
            continue
        try:
            d = datetime.strptime(n, "%Y%m%d").date()
        except ValueError:
            continue
        if today - d > timedelta(days=days):
            out.append(n)
    return sorted(out)


def clone(remote: str, tmp: Path) -> Path:
    work = tmp / "repo"
    git("clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout", remote, str(work), cwd=tmp)
    git("read-tree", "HEAD", cwd=work)  # index without checking out files
    return work


def remove(remote: str, days: int, today: date) -> int:
    """returns the number of removed folders"""
    for attempt in range(1, 6):
        with tempfile.TemporaryDirectory() as t:
            work = clone(remote, Path(t))
            names = git("ls-tree", "-d", "--name-only", "HEAD", cwd=work, capture=True).splitlines()
            old = expired(names, today, days)
            if not old:
                print("nothing older than", days, "days")
                return 0
            git("rm", "-r", "-q", "--cached", *old, cwd=work)
            git("-c", "user.name=GitHub Actions Bot", "-c", "user.email=<>", "commit", "-q", "-m", f"Remove results older than {days} days ({', '.join(old)})", cwd=work)
            if subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=work).returncode == 0:
                print("removed:", " ".join(old))
                return len(old)
        print(f"push rejected (attempt {attempt}), trying again")
        time.sleep(5 * attempt)
    raise SystemExit("could not push the removal")


def builds_active(repo: str, token: str) -> bool:
    """any queued or running run of the build workflows (GitHub API)"""
    for wf in WORKFLOWS:
        for status in ("queued", "in_progress", "waiting", "pending", "requested"):
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status={status}&per_page=1",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "wled-compile-retention"},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    if json.load(r).get("total_count", 0) > 0:
                        return True
            except urllib.error.HTTPError as e:
                if e.code == 404:  # workflow file not in this repository
                    continue
                raise
    return False


def compact(remote: str, is_busy) -> bool:
    """history → one commit with the current tree; False when skipped because builds are active"""
    for attempt in range(1, 4):
        if is_busy():
            print("builds are queued or running: history not compacted this time")
            return False
        with tempfile.TemporaryDirectory() as t:
            work = clone(remote, Path(t))
            head = git("rev-parse", "HEAD", cwd=work, capture=True)
            # the raw commit object names its parents even in a shallow clone (rev-list/log hide them there)
            if not any(l.startswith("parent ") for l in git("cat-file", "-p", "HEAD", cwd=work, capture=True).splitlines()):
                print("history is already a single commit")
                return True
            new = git(
                "-c", "user.name=GitHub Actions Bot", "-c", "user.email=<>",
                "commit-tree", "HEAD^{tree}", "-m", f"Results of the last 30 days (history compacted {datetime.now(timezone.utc):%Y-%m-%d})",
                cwd=work, capture=True,
            )
            if is_busy():
                print("a build started meanwhile: history not compacted this time")
                return False
            # only replaces main if nobody pushed since the clone (a finished build would otherwise be lost)
            p = subprocess.run(["git", "push", "-q", f"--force-with-lease=main:{head}", "origin", f"{new}:refs/heads/main"], cwd=work)
            if p.returncode == 0:
                print("history compacted to", new[:10])
                return True
        print(f"main changed meanwhile (attempt {attempt}), trying again")
        time.sleep(10)
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["remove", "compact"])
    ap.add_argument("--days", type=int, default=30)
    a = ap.parse_args(argv)
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    remote = f"https://x-access-token:{token}@github.com/{repo}.git"
    if a.action == "remove":
        remove(remote, a.days, datetime.now(timezone.utc).date())
    else:
        compact(remote, lambda: builds_active(repo, token))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(main())
