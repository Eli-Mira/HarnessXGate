#!/usr/bin/env python3
"""Build a standalone single-file Windows `HarnessXGate.exe` and copy it to the Desktop.

Generates a crisp multi-resolution obsidian-and-gold `.ico` using pure Python stdlib
(zero Pillow dependency) and runs PyInstaller (`--onefile --windowed`).
"""

from __future__ import annotations

import argparse
import pathlib
import shutil
import struct
import subprocess
import sys
import zlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "harnessxgate.ico"
DIST_EXE = REPO_ROOT / "dist" / "HarnessXGate.exe"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _render_icon_png(size: int) -> bytes:
    """Render an obsidian + warm-gold geometric HarnessXGate emblem as RGBA PNG."""
    bg = (15, 15, 17, 255)
    frame = (39, 39, 44, 255)
    gold = (224, 176, 122, 255)
    bright = (246, 214, 170, 255)
    emerald = (94, 196, 136, 255)

    rows = bytearray()
    rad = size * 0.22
    for y in range(size):
        rows.append(0)  # PNG filter type 0
        ny = (y + 0.5) / size
        for x in range(size):
            nx = (x + 0.5) / size
            # Rounded square mask
            dx = max(0.0, abs(x + 0.5 - size / 2) - (size / 2 - rad))
            dy = max(0.0, abs(y + 0.5 - size / 2) - (size / 2 - rad))
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > rad:
                rows.extend((0, 0, 0, 0))
                continue
            px = bg
            if dist > rad - max(1.5, size * 0.045):
                px = frame
            # Left & right vertical gate pillars ('H')
            pillar_l = 0.21 <= nx <= 0.31 and 0.22 <= ny <= 0.78
            pillar_r = 0.69 <= nx <= 0.79 and 0.22 <= ny <= 0.78
            # Center horizontal gate bar
            crossbar = 0.28 <= nx <= 0.72 and 0.45 <= ny <= 0.55
            # Diagonal X-gate beams inside the H
            diag1 = abs((nx - 0.5) - (ny - 0.5)) <= 0.055 and 0.28 <= nx <= 0.72 and 0.26 <= ny <= 0.74
            diag2 = abs((nx - 0.5) + (ny - 0.5)) <= 0.055 and 0.28 <= nx <= 0.72 and 0.26 <= ny <= 0.74
            # Status emerald dot top-right
            dot = ((nx - 0.78) ** 2 + (ny - 0.22) ** 2) ** 0.5 <= 0.065

            if dot:
                px = emerald
            elif diag1 or diag2:
                px = bright
            elif pillar_l or pillar_r or crossbar:
                px = gold
            rows.extend(px)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def generate_ico(out_path: pathlib.Path) -> pathlib.Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sizes = [16, 32, 48, 64, 128, 256]
    pngs = [_render_icon_png(sz) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = bytearray()
    for sz, png in zip(sizes, pngs, strict=True):
        w = 0 if sz >= 256 else sz
        h = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    out_path.write_bytes(header + bytes(entries) + b"".join(pngs))
    return out_path


def _windows_desktop_dir() -> pathlib.Path:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        p = proc.stdout.strip()
        if p and pathlib.Path(p).is_dir():
            return pathlib.Path(p)
    except Exception:
        pass
    return pathlib.Path.home() / "Desktop"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build standalone HarnessXGate.exe")
    ap.add_argument("--python", default=sys.executable, help="Python interpreter with PyInstaller installed")
    ap.add_argument("--desktop", action="store_true", help="Copy built HarnessXGate.exe to the user's Desktop")
    args = ap.parse_args(argv)

    ico = generate_ico(ICON_PATH)
    print(f"Generated icon: {ico}")

    cmd = [
        args.python,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "HarnessXGate",
        "--icon",
        str(ico),
        "--paths",
        str(REPO_ROOT),
        "--hidden-import",
        "harnessxgate.catalog",
        "--hidden-import",
        "harnessxgate.classifier",
        "--hidden-import",
        "harnessxgate.cli",
        "--hidden-import",
        "harnessxgate.command_center",
        "--hidden-import",
        "harnessxgate.context_seeder",
        "--hidden-import",
        "harnessxgate.dashboard",
        "--hidden-import",
        "harnessxgate.drivers",
        "--hidden-import",
        "harnessxgate.mcp_server",
        "--hidden-import",
        "harnessxgate.router",
        "--hidden-import",
        "harnessxgate.routing_profiles",
        "--hidden-import",
        "harnessxgate.sandbox",
        "--hidden-import",
        "harnessxgate.skills",
        "--hidden-import",
        "harnessxgate.store",
        "--hidden-import",
        "harnessxgate.team",
        "--hidden-import",
        "harnessxgate.watch",
        "--hidden-import",
        "harnessxgate.wsl_bridge",
        str(REPO_ROOT / "harnessxgate" / "desktop_app.py"),
    ]
    print("Running PyInstaller...")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if proc.returncode != 0 or not DIST_EXE.is_file():
        print("PyInstaller build failed.", file=sys.stderr)
        return proc.returncode or 1

    size_mb = DIST_EXE.stat().st_size / (1024 * 1024)
    print(f"Built standalone executable: {DIST_EXE} ({size_mb:.1f} MB)")

    if args.desktop:
        desk = _windows_desktop_dir()
        target = desk / "HarnessXGate.exe"
        shutil.copy2(DIST_EXE, target)
        print(f"Installed on Desktop: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
