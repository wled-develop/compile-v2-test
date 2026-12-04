"""Step "Package": the result in the package format of the installer (CMP-07, INS-71/72): build-info.json
(schema 1, docs/05-firmware-paket.md) and all flash parts.

Port of assemblePackage() of wled-install.github.io (src/core/firmware/package.ts and espImage.ts): roles of
the flash images come from their content, chip and flash data from the image headers, app address from the
partition table; nothing is taken from file or board names. The firmware is stored as wled.bin, the name users
know from the compiler.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import CUSTOM_ENV, log, out_dir, read_order  # noqa: E402

CHIP_ID = {0x0000: "ESP32", 0x0002: "ESP32-S2", 0x0005: "ESP32-C3", 0x0009: "ESP32-S3", 0x000D: "ESP32-C6", 0x0010: "ESP32-H2", 0x0012: "ESP32-P4"}
FLASH_MODES = ["qio", "qout", "dio", "dout"]
SIZE_MB_ESP32 = {0: 1, 1: 2, 2: 4, 3: 8, 4: 16, 5: 32, 6: 64, 7: 128}
SIZE_MB_ESP8266 = {0: 0.5, 1: 0.25, 2: 1, 3: 2, 4: 4, 5: 2, 6: 4, 8: 8, 9: 16}
FREQ_CLASSIC = {0x0: "40m", 0x1: "26m", 0x2: "20m", 0xF: "80m"}
CLASSIC_FREQ_CHIPS = {"ESP8266", "ESP32", "ESP32-S2", "ESP32-S3", "ESP32-C3"}
BOOTLOADER_OFFSET = {"ESP32": 0x1000, "ESP32-S2": 0x1000, "ESP32-S3": 0x0, "ESP32-C3": 0x0, "ESP32-C6": 0x0, "ESP32-H2": 0x0, "ESP32-P4": 0x2000}
FEATURE_FLAGS = {
    "WLED_USE_ETHERNET": "ethernet",
    "UM_AUDIOREACTIVE_ENABLE": "audioreactive",
    "USERMOD_AUDIOREACTIVE": "audioreactive",
    "WLED_ENABLE_DMX": "dmx",
    "USERMOD_MULTI_RELAY": "multi_relay",
}
FILE_NAME = {"bootloader": "bootloader.bin", "partitions": "partitions.bin", "boot_app0": "boot_app0.bin", "app": "wled.bin"}


class PackageError(Exception):
    pass


def image_header(buf: bytes, platform: str) -> dict:
    if len(buf) < (24 if platform == "esp32" else 8):
        raise PackageError(f"file too short for an image header ({len(buf)} bytes)")
    if buf[0] != 0xE9:
        raise PackageError(f"not an ESP image: first byte 0x{buf[0]:x}")
    if buf[2] >= len(FLASH_MODES):
        raise PackageError(f"unknown flash mode code {buf[2]}")
    size_code, freq_code = buf[3] >> 4, buf[3] & 0x0F
    if platform == "esp8266":
        chip, size = "ESP8266", SIZE_MB_ESP8266.get(size_code)
    else:
        cid = buf[12] | (buf[13] << 8)
        if cid not in CHIP_ID:
            raise PackageError(f"unknown chip id 0x{cid:x}")
        chip, size = CHIP_ID[cid], SIZE_MB_ESP32.get(size_code)
    if size is None:
        raise PackageError(f"unknown flash size code {size_code}")
    freq = FREQ_CLASSIC.get(freq_code) if chip in CLASSIC_FREQ_CHIPS else None
    return {"chip": chip, "mode": FLASH_MODES[buf[2]], "size_mb": size, "freq": freq or f"0x{freq_code:x}"}


def partitions(buf: bytes) -> list[dict]:
    out = []
    for i in range(0, len(buf) - 31, 32):
        if buf[i] != 0xAA or buf[i + 1] != 0x50:
            break
        off, size = struct.unpack_from("<II", buf, i + 4)
        out.append({"type": buf[i + 2], "subtype": buf[i + 3], "offset": off, "size": size})
    if not out:
        raise PackageError("no valid partition table (magic 0xAA50 missing)")
    return out


def app_offset(parts: list[dict]) -> int:
    apps = [p for p in parts if p["type"] == 0]
    if not apps:
        raise PackageError("partition table has no app partition")
    app = next((p for p in apps if p["subtype"] == 0x00), None) or next((p for p in apps if p["subtype"] == 0x10), None) or apps[0]
    return app["offset"]


def parse_define(d: str) -> tuple[str, str | bool]:
    if "=" not in d:
        return d, True
    k, v = d.split("=", 1)
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return k, v.replace('\\"', '"')


def text_define(defines: dict, name: str) -> str | None:
    v = defines.get(name)
    return v if isinstance(v, str) and v else None


def assemble(meta: dict, app: bytes, images: dict[str, bytes], version: str, built_at: str, git: dict) -> tuple[dict, dict[str, bytes], list[str]]:
    """pure function: build-info, files by name, warnings (same rules as package.ts)"""
    defines = dict(parse_define(d) for d in meta.get("defines", []))
    flash_images = [{"offset": int(str(i["offset"]), 0), "path": str(i["path"])} for i in (meta.get("extra") or {}).get("flash_images", [])]
    warnings: list[str] = []
    release = text_define(defines, "WLED_RELEASE_NAME")
    if not release:
        raise PackageError("WLED_RELEASE_NAME is not set")
    if "ARDUINO_ARCH_ESP8266" in defines or "ESP8266" in defines:
        platform = "esp8266"
    elif "ARDUINO_ARCH_ESP32" in defines or "ESP32" in defines or flash_images:
        platform = "esp32"
    else:
        raise PackageError("platform unknown (neither ARDUINO_ARCH_ESP8266 nor ARDUINO_ARCH_ESP32)")
    hdr = image_header(app, platform)
    chip = hdr["chip"]
    parts: list[dict] = []
    min_mb = None
    app_at = 0
    if platform == "esp8266":
        parts.append({"role": "app", "offset": 0, "data": app})
    else:
        for img in flash_images:
            data = images.get(img["path"])
            if data is None:
                raise PackageError(f"file from the metadata missing: {img['path']}")
            if not data:
                raise PackageError(f"file is empty: {img['path']}")
            if data[0] == 0xAA and data[1] == 0x50:
                role = "partitions"
            elif data[0] == 0xE9:
                role = "bootloader"
                bl = image_header(data, "esp32")
                if bl["chip"] != chip:
                    raise PackageError(f"bootloader is for {bl['chip']}, firmware for {chip}")
                if bl["mode"] != hdr["mode"]:
                    warnings.append(f"flash mode of the bootloader ({bl['mode']}) differs from the firmware ({hdr['mode']})")
                if bl["size_mb"] != hdr["size_mb"]:
                    warnings.append(f"flash size of the bootloader ({bl['size_mb']} MB) differs from the firmware ({hdr['size_mb']} MB)")
            else:
                role = "boot_app0"
            if any(p["role"] == role for p in parts):
                raise PackageError(f'two flash images with role "{role}"')
            parts.append({"role": role, "offset": img["offset"], "data": data})
        table = next((p for p in parts if p["role"] == "partitions"), None)
        if table is None:
            raise PackageError("no partition table among the flash images")
        entries = partitions(table["data"])
        app_at = app_offset(entries)
        min_mb = max(p["offset"] + p["size"] for p in entries) / (1024 * 1024)
        slot = min(p["size"] for p in entries if p["type"] == 0)
        if len(app) > slot:
            raise PackageError(f"firmware ({len(app)} bytes) does not fit into the app partition ({slot} bytes)")
        if len(app) > slot * 0.95:
            warnings.append(f"firmware uses more than 95 % of the app partition ({len(app)} of {slot} bytes)")
        if min_mb < hdr["size_mb"]:
            warnings.append(f"partition table uses only {min_mb:g} MB of {hdr['size_mb']} MB flash")
        bl = next((p for p in parts if p["role"] == "bootloader"), None)
        if bl and bl["offset"] != BOOTLOADER_OFFSET[chip]:
            raise PackageError(f"bootloader at 0x{bl['offset']:x}, expected 0x{BOOTLOADER_OFFSET[chip]:x} for {chip}")
        parts.append({"role": "app", "offset": app_at, "data": app})
    parts.sort(key=lambda p: p["offset"])
    info = {
        "schema": 1,
        "source": "pio",
        "env": CUSTOM_ENV,
        "release_name": release,
        "product_name": text_define(defines, "WLED_PRODUCT_NAME"),
        "version": version,
        "repo": text_define(defines, "WLED_REPO"),
        "branch": git.get("branch"),
        **({"tag": git["tag"]} if git.get("tag") else {}),
        "commit": None,
        "built_at": built_at,
        "chip": chip,
        "flash": {"size_mb": hdr["size_mb"], "min_mb": min_mb, "mode": hdr["mode"], "freq": hdr["freq"]},
        "idf": text_define(defines, "IDF_VER"),
        "psram": "BOARD_HAS_PSRAM" in defines,
        "features": sorted({f for flag, f in FEATURE_FLAGS.items() if flag in defines}),
        "app_offset": app_at,
        "parts": [
            {"role": p["role"], "file": FILE_NAME[p["role"]], "offset": p["offset"], "size": len(p["data"]), "sha256": hashlib.sha256(p["data"]).hexdigest()}
            for p in parts
        ],
    }
    check(info)
    return info, {FILE_NAME[p["role"]]: p["data"] for p in parts}, warnings


def check(b: dict) -> None:
    """the cross checks of validateBuildInfo() (wled-install src/core/firmware/buildInfo.ts)"""
    errs = []
    parts = sorted(b["parts"], key=lambda p: p["offset"])
    for a, c in zip(parts, parts[1:]):
        if a["offset"] + a["size"] > c["offset"]:
            errs.append(f"parts overlap: {a['file']} and {c['file']}")
    roles = [p["role"] for p in parts]
    if len(set(roles)) != len(roles):
        errs.append("a role occurs twice")
    app = next((p for p in parts if p["role"] == "app"), None)
    if not app or app["offset"] != b["app_offset"]:
        errs.append("app missing or not at app_offset")
    if b["chip"] == "ESP8266":
        if len(parts) != 1 or not app or app["offset"] != 0:
            errs.append("ESP8266: exactly one part at 0x0 expected")
    else:
        for r in ("bootloader", "partitions", "app"):
            if r not in roles:
                errs.append(f"{b['chip']}: part {r} missing")
    if parts and parts[-1]["offset"] + parts[-1]["size"] > b["flash"]["size_mb"] * 1024 * 1024:
        errs.append("parts reach beyond the flash size")
    if b["flash"]["min_mb"] is not None and b["flash"]["min_mb"] > b["flash"]["size_mb"]:
        errs.append("partition table needs more flash than there is")
    if errs:
        raise PackageError("package invalid: " + "; ".join(errs))


def git_ref(repo_url: str) -> dict:
    m = re.search(r"/archive/refs/(heads|tags)/(.+)\.zip$", repo_url)
    if not m:
        return {}
    from urllib.parse import unquote

    return {"branch": unquote(m.group(2))} if m.group(1) == "heads" else {"tag": unquote(m.group(2))}


def main() -> int:
    order = read_order()
    out = out_dir()
    src = Path((out / "srcdir").read_text(encoding="utf-8").strip())
    meta_file = out / "metadata.json"
    if not meta_file.is_file():
        log("Packaging failed: no flash layout (pio project metadata) from the compile step")
        return 1
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    prog = Path(meta["prog_path"])
    app_file = prog.parent / "firmware.bin"
    if not app_file.is_file():
        log(f"Packaging failed: {app_file.name} missing after the build")
        return 1
    app = app_file.read_bytes()
    images = {}
    for img in (meta.get("extra") or {}).get("flash_images", []):
        path = Path(img["path"])
        if path.is_file():
            images[img["path"]] = path.read_bytes()
    try:
        version = json.loads((src / "package.json").read_text(encoding="utf-8")).get("version", "unknown")
    except (OSError, ValueError):
        version = "unknown"
    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        info, files, warnings = assemble(meta, app, images, version, built_at, git_ref(order["repo_url"]))
    except PackageError as e:
        log(f"Packaging failed: {e}")
        return 1
    for w in warnings:
        log(f"Note: {w}")
    for name, data in files.items():
        (out / name).write_bytes(data)
    (out / "build-info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    log(f"Package: {info['chip']}, {info['flash']['size_mb']} MB {info['flash']['mode']}, {len(files)} parts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
