"""Step "Fetch source": download the WLED archive, add the custom environment, apply hacks (CMP-15) and record
the configuration PlatformIO actually uses (CMP-34, counter-check of the page's parser).

Same effect as the legacy workflow (wget, unzip, sed fixes, npm install, append env text, do_hacks.py), but
the inputs come from environment variables and nothing of them reaches a shell.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from common import OrderError, fail, load_hacks, log, out_dir, read_order, run_logged

# fixes of old platformio.ini files: the sed lines of the legacy workflow, same regular expressions (an
# unescaped "." matches any character, as in sed) and literal replacements, applied in the same order
LEGACY_SED = [
    ("ESPAsyncWebServer.git @ 2.2.1", "ESPAsyncWebServer.git#v2.2.1"),
    ("ESPAsyncWebServer.git @ ~2.0.4", "ESPAsyncWebServer.git#v2.0.4"),
    ("ESPAsyncWebServer.git @ ~2.0.", "ESPAsyncWebServer.git#v2.0."),
    ("codm-controller-0.6-", "codm_controller_0_6_"),
    ("codm-controller-0.6", "codm_controller_0_6"),
]

VERSION_NOTE = (
    '##VERSION##<br>Compiled using <a href="https://wled-compile.github.io/" target="_blank">online wled compiler</a> '
    'provided by <a href="https://shop.myhome-control.de" target="_blank">MyHome-Control</a><br>(compile UTC date/time: {now})'
)


def safe_extract(zf: zipfile.ZipFile, dest: Path) -> Path:
    """extract an archive, refusing entries outside dest; returns the single top folder"""
    dest = dest.resolve()
    for m in zf.infolist():
        target = (dest / m.filename).resolve()
        if dest != target and dest not in target.parents:
            raise ValueError(f"archive entry outside the folder: {m.filename}")
    zf.extractall(dest)
    tops = [p for p in dest.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise ValueError("archive must contain exactly one folder")
    return tops[0]


def fix_ini(text: str) -> str:
    import re

    for pattern, repl in LEGACY_SED:
        text = re.sub(pattern, lambda _m, r=repl: r, text)
    return text


def apply_hacks(src: Path, ids: list[int], now: datetime) -> None:
    """like do_hacks.py: plain search/replace per change; a hack that does not fit is reported, not fatal"""
    known = load_hacks()
    for i in ids:
        h = known[i]
        log(f"Apply hack {i}: {h['label']['en']}")
        for c in h["changes"]:
            f = (src / c["file"]).resolve()
            if src.resolve() not in f.parents or not f.is_file():
                log(f"  cannot apply: {c['file']} not found")
                continue
            text = f.read_text(encoding="utf-8")
            if c["search"] not in text:
                log(f"  cannot apply: text not found in {c['file']}")
                continue
            f.write_text(text.replace(c["search"], c["replace"]), encoding="utf-8")
    sec = src / "wled00" / "data" / "settings_sec.htm"
    if sec.is_file():
        text = sec.read_text(encoding="utf-8")
        sec.write_text(text.replace("##VERSION##", VERSION_NOTE.format(now=now.strftime("%Y-%m-%d %H:%M:%S"))), encoding="utf-8")
    else:
        log("cannot add version info")


def append_env(ini: Path, envtext: str) -> None:
    text = fix_ini(ini.read_text(encoding="utf-8"))
    ini.write_text(text.rstrip("\n") + "\n\n" + envtext.rstrip("\n") + "\n", encoding="utf-8")


def download(url: str, to: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "wled-compile-v2"})
    with urllib.request.urlopen(req, timeout=120) as r, open(to, "wb") as f:
        shutil.copyfileobj(r, f)


def main() -> None:
    try:
        order = read_order()
    except OrderError as e:
        fail(f"invalid order ({e})")
    src_root = Path(os.environ.get("SRC", "src"))
    src_root.mkdir(parents=True, exist_ok=True)
    log(f"Repo to build:\n{order['repo_url']}\nEnvironment to build:\n{order['envtext']}\nHacks to apply:\n{order['hacks']}")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "source.zip"
        try:
            download(order["repo_url"], archive)
            with zipfile.ZipFile(archive) as zf:
                src = safe_extract(zf, src_root)
        except Exception as e:  # noqa: BLE001 - every failure ends the build with a readable line
            fail(f"cannot load the source: {e}")
    (out_dir() / "srcdir").write_text(str(src), encoding="utf-8")
    ini = src / "platformio.ini"
    if not ini.is_file():
        fail("platformio.ini not found in the source")
    append_env(ini, order["envtext"])
    apply_hacks(src, order["hack_ids"], datetime.now(timezone.utc))
    if (src / "package.json").is_file():
        run_logged(["npm", "install"], cwd=src)
    # configuration as PlatformIO resolves it (CMP-34); failure here is reported by the compile step anyway
    p = subprocess.run(["pio", "project", "config", "--json-output"], cwd=src, capture_output=True, text=True)
    if p.returncode == 0:
        start = p.stdout.find("[")
        try:
            cfg = json.loads(p.stdout[start:])
            # [platformio] directory options are absolute paths of the runner: not useful, left out
            cfg = [[s, [o for o in opts if not (s == "platformio" and o[0].endswith("_dir"))]] for s, opts in cfg]
            (out_dir() / "pio-config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        except (ValueError, TypeError):
            log("pio project config: no JSON")
    else:
        log("pio project config failed:\n" + p.stdout + p.stderr)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    main()
