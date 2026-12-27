"""Portable installer for DaVinci Resolve Studio (Windows / macOS / Linux).

Run this script on the machine where DaVinci Resolve Studio is installed:
    python install_to_resolve.py

It writes resolve_scripts/config.json with the local paths of this project and
installs ColorMatch_MultiNode.py + color_match_core.py into Resolve's
Fusion/Scripts/Color (and Utility) directory so it appears under:
    Workspace > Scripts > Color > ColorMatch_MultiNode
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil


def detect_resolve_scripts_dirs() -> list[Path]:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        base = appdata / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "Fusion" / "Scripts"
    elif sys_name == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Blackmagic Design" / "DaVinci Resolve" / "Fusion" / "Scripts"
    else:
        base = Path.home() / ".local" / "share" / "DaVinciResolve" / "Fusion" / "Scripts"
    return [base / "Color", base / "Utility"]


def detect_master_lut_dir() -> Path:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        prog_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return Path(prog_data) / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "LUT"
    if sys_name == "darwin":
        return Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT")
    return Path("/opt/resolve/LUT")


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Resolve Color Match scripts into DaVinci Resolve Studio.")
    parser.add_argument("--drx", default="", help="Optional path to your 6-node .drx template.")
    parser.add_argument("--idt", default="srgb", help="Default source IDT (use srgb/rec709 if Node 1 is CST).")
    parser.add_argument(
        "--skin-mode",
        default="lut_only",
        choices=("lut_only", "cdl_only"),
        help="Node 5 skin application mode: 'lut_only' (exact OKLab + clean wheels) or 'cdl_only' (pure CDL wheels).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print actions without copying files.")
    args = parser.parse_args()

    project_root = Path(__file__).resolve().parent
    scripts_src = project_root / "resolve_scripts"
    venv_py = (
        project_root / ".venv" / "Scripts" / "python.exe"
        if platform.system().lower() == "windows"
        else project_root / ".venv" / "bin" / "python"
    )
    drx_path = Path(args.drx).resolve() if args.drx else (project_root / "templates" / "6node_skin_layer_mixer.drx")
    master_lut_dir = detect_master_lut_dir()

    cfg = {
        "project_root": str(project_root),
        "venv_python": str(venv_py),
        "master_lut_dir": str(master_lut_dir),
        "drx_template": str(drx_path),
        "default_idt": args.idt,
        "default_mode": "balanced",
        "default_size": 33,
        "default_strength": 0.85,
        "default_tone_strength": 0.85,
        "default_color_strength": 0.85,
        "default_skin_strength": 0.80,
        "default_skin_protect_global": 0.85,
        "skin_apply_mode": args.skin_mode,
        "create_color_version": True,
        "lut_prefix": "RCM",
    }

    print("=== Resolve Color Match Studio Installer ===")
    print(f"Project Root   : {project_root}")
    print(f"Venv Python    : {venv_py} (exists={venv_py.is_file()})")
    print(f"Master LUT Dir : {master_lut_dir} (exists={master_lut_dir.is_dir()})")
    print(f"DRX Template   : {drx_path} (exists={drx_path.is_file()})")

    target_dirs = detect_resolve_scripts_dirs()
    for tdir in target_dirs:
        print(f"Target Script  : {tdir}")

    if args.dry_run:
        print("\n[DRY RUN] Tidak ada file yang disalin.")
        return 0

    cfg_path = scripts_src / "config.json"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    files_to_copy = [
        scripts_src / "ColorMatch_Panel.py",
        scripts_src / "ColorMatch_MultiNode.py",
        scripts_src / "color_match_core.py",
        cfg_path,
    ]
    for tdir in target_dirs:
        tdir.mkdir(parents=True, exist_ok=True)
        for f in files_to_copy:
            shutil.copy2(f, tdir / f.name)

    print("\n[OK] Berhasil dipasang!")
    print("Buka DaVinci Resolve Studio -> Color Page -> Workspace > Scripts > Color:")
    print("  1. ColorMatch_Panel      (Panel UI lengkap: pilih ref, slider strength, live CDL trim, Create Grade)")
    print("  2. ColorMatch_MultiNode  (Script cepat 1-klik tanpa panel)")
    if not drx_path.is_file():
        print(f"[TIP] Template .drx belum dibuat. Ikuti panduan 1 menit di: {project_root / 'templates' / 'README_DRX.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
