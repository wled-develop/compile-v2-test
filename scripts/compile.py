"""Step "Compile": pio run -e custom_build; like the legacy workflow one retry (sporadic download failures).

The flash layout (pio project metadata) is asked BEFORE building and kept in out/metadata.json: the first build
creates source files (wled00/html_*.h, my_config.h), which changes PlatformIO's project checksum, and the next pio
call would wipe .pio/build (the installer met this as TODO 35 and builds twice). Asked first, the wipe happens at
the start of the build, where it costs nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import json  # noqa: E402
import subprocess  # noqa: E402

from common import CUSTOM_ENV, log, out_dir, run_logged  # noqa: E402


def metadata(src: Path) -> bool:
    p = subprocess.run(["pio", "project", "metadata", "-e", CUSTOM_ENV, "--json-output"], cwd=src, capture_output=True, text=True)
    start = p.stdout.find('{"')
    if p.returncode != 0 or start < 0:
        log("pio project metadata failed:\n" + (p.stdout + p.stderr)[-3000:])
        return False
    meta = json.loads(p.stdout[start:]).get(CUSTOM_ENV)
    if not meta:
        log("pio project metadata: environment missing")
        return False
    (out_dir() / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return True


def main() -> int:
    src = Path((out_dir() / "srcdir").read_text(encoding="utf-8").strip())
    metadata(src)  # a failure shows up in the build itself; packaging reports the missing file
    code = run_logged(["pio", "run", "-e", CUSTOM_ENV], cwd=src)
    if code != 0:
        log("Build failed, trying once more")
        code = run_logged(["pio", "run", "-e", CUSTOM_ENV], cwd=src)
    return code


if __name__ == "__main__":
    sys.exit(main())
