"""Step "Check order": the inputs once more against the allow-lists (the workflow may also be started by hand)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import OrderError, fail, log, read_order  # noqa: E402

try:
    o = read_order()
except OrderError as e:
    fail(f"invalid order ({e})")
log(f"Build {o['ident']}: {o['repo_url']}, base environment {o['env'] or '?'}, hacks {o['hacks'] or '-'}")
