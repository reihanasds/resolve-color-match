#!/usr/bin/env python3
"""DaVinci Resolve Studio Script: Multi-Node Color Match + Reference Skin-Tone Masking.

Install via `install_to_resolve.py`, then run from inside DaVinci Resolve Studio:
    Workspace > Scripts > Color > ColorMatch_MultiNode

Respects all official Blackmagic Resolve Scripting API rules:
- Uses DRX template (if present) for 6-node Layer Mixer + HSL Skin Qualifier tree.
- Resolves node targets by label (PRIMARY_CDL, TONE_CONTRAST, GLOBAL_COLOR, SKIN_MATCH).
- Bypasses match nodes while exporting current frame to avoid double-grading.
- Copies split 33^3 .cube LUTs to Master LUT root + RefreshLUTList() + SetLUT() + SetCDL().
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from color_match_core import apply_multinode_workflow, load_config


def _get_resolve_and_fusion():
    # Inside Resolve Workspace > Scripts, `bmd` and `fusion` are injected globally
    bmd_obj = globals().get("bmd")
    fusion_obj = globals().get("fusion") or globals().get("fu")

    if bmd_obj is not None:
        resolve_obj = bmd_obj.scriptapp("Resolve")
        if fusion_obj is None:
            fusion_obj = bmd_obj.scriptapp("Fusion")
        return resolve_obj, fusion_obj

    # Fallback for external execution on DaVinci Resolve Studio
    import DaVinciResolveScript as dvr_script  # type: ignore

    resolve_obj = dvr_script.scriptapp("Resolve")
    fusion_obj = resolve_obj.Fusion() if resolve_obj else None
    return resolve_obj, fusion_obj


def _pick_reference_still(fusion_obj, initial_dir: str = "") -> str:
    if len(sys.argv) > 1 and Path(sys.argv[1]).is_file():
        return sys.argv[1]
    if fusion_obj is not None and hasattr(fusion_obj, "RequestFile"):
        selected = fusion_obj.RequestFile(
            initial_dir,
            "",
            {
                "FReqS_Title": "Pilih Reference Film Still untuk Multi-Node Color Match",
                "FReqS_Filter": "Images (*.png *.jpg *.jpeg *.webp *.tif *.tiff)|*.png;*.jpg;*.jpeg;*.webp;*.tif;*.tiff",
            },
        )
        return str(selected or "").strip()
    return ""


def main() -> None:
    print("=== Resolve Color Match (Multi-Node + Skin Mask) ===")
    resolve, fusion = _get_resolve_and_fusion()
    if resolve is None:
        print("[ERROR] Tidak bisa terhubung ke DaVinci Resolve Studio.")
        return

    cfg = load_config()
    default_samples = Path(cfg["project_root"]) / "vendor" / "lut-match" / "web" / "public" / "samples"
    initial_dir = str(default_samples) if default_samples.is_dir() else str(Path.home())

    ref_path = _pick_reference_still(fusion, initial_dir=initial_dir)
    if not ref_path:
        print("[INFO] Dibatalkan: tidak ada reference still yang dipilih.")
        return

    print(f"[INFO] Reference still: {ref_path}")
    print("[INFO] Mengambil frame aktif & menghitung dekomposisi 6-node...")

    try:
        result = apply_multinode_workflow(resolve=resolve, ref_path=ref_path, config=cfg)
    except Exception as exc:
        print(f"[ERROR] {exc}")
        return

    print(f"[OK] Selesai dalam {result['elapsed_ms']} ms untuk clip: {result['clip_name']}")
    if result["version_created"]:
        print(f"  Color Version : {result['version_created']} (grade lama tetap aman)")
    print(f"  DRX Applied   : {result['drx_applied']}")
    print(f"  Node Mapping  : {result['node_map']}")
    for name, info in result["applied"].items():
        print(f"  - {name:14s}: {info}")
    skin = result["skin_analysis"]
    print(
        f"  Skin Match    : mode={skin['mode']}, "
        f"dHue={skin['delta']['hue_deg']:+.2f} deg, "
        f"chroma_scale={skin['delta']['chroma_scale']}"
    )
    print("  Tip: Pilih Node 5 (SKIN_MATCH) lalu tekan Shift+H di Resolve untuk fine-tune HSL Qualifier mask.")


if __name__ == "__main__":
    main()
