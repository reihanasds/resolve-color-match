"""Core DaVinci Resolve Studio integration helpers (Python stdlib only).

Runs inside DaVinci Resolve's embedded Python interpreter without needing numpy/scipy.
Invokes the isolated .venv engine (engine.node_decomposer) via subprocess, then applies
decomposed CDL + split .cube LUTs + Skin-Tone Match via official Blackmagic APIs:
  - Graph.ApplyGradeFromDRX(path, 0)
  - Graph.GetNodeLabel(nodeIndex) / TimelineItem.GetNumNodes()
  - Project.ExportCurrentFrameAsStill(path)  [fallback: GrabStill + ExportStills]
  - Project.RefreshLUTList()
  - TimelineItem.SetCDL(...)
  - TimelineItem.SetLUT(nodeIndex, lut_filename)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time
from typing import Any


EXPECTED_LABELS = (
    "PRIMARY_CDL",
    "TONE_CONTRAST",
    "GLOBAL_COLOR",
    "SKIN_MATCH",
)

NEUTRAL_CDL_TEMPLATE = {
    "Slope": "1.0000 1.0000 1.0000",
    "Offset": "0.0000 0.0000 0.0000",
    "Power": "1.0000 1.0000 1.0000",
    "Saturation": "1.0000",
}


def detect_master_lut_dir() -> Path:
    """Return the default master LUT directory for DaVinci Resolve on this OS."""
    sys_name = platform.system().lower()
    if sys_name == "windows":
        prog_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return Path(prog_data) / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "LUT"
    if sys_name == "darwin":
        return Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve/LUT")
    return Path("/opt/resolve/LUT")


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load config.json sitting next to this script (or explicit path)."""
    here = Path(__file__).resolve().parent
    cfg_file = Path(config_path) if config_path else (here / "config.json")
    default_root = here.parent
    venv_py = (
        default_root / ".venv" / "Scripts" / "python.exe"
        if platform.system().lower() == "windows"
        else default_root / ".venv" / "bin" / "python"
    )
    defaults: dict[str, Any] = {
        "project_root": str(default_root),
        "venv_python": str(venv_py),
        "master_lut_dir": str(detect_master_lut_dir()),
        "drx_template": str(default_root / "templates" / "6node_skin_layer_mixer.drx"),
        "default_idt": "srgb",
        "default_mode": "balanced",
        "default_size": 33,
        "default_strength": 0.85,
        "default_tone_strength": 0.85,
        "default_color_strength": 0.85,
        "default_skin_strength": 0.80,
        "default_skin_protect_global": 0.85,
        "skin_apply_mode": "lut_only",  # "lut_only" (exact OKLab + clean wheels) or "cdl_only" (pure CDL wheels)
        "create_color_version": True,
        "lut_prefix": "RCM",
    }
    if cfg_file.is_file():
        loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
        defaults.update(loaded)
    return defaults


def _safe_get_num_nodes(item: Any, graph: Any) -> int:
    for obj in (item, graph):
        if obj is not None and hasattr(obj, "GetNumNodes"):
            val = obj.GetNumNodes()
            if isinstance(val, int) and val > 0:
                return val
    return 1


def _safe_get_node_label(item: Any, graph: Any, node_index: int) -> str:
    # Resolve 19+ uses graph.GetNodeLabel(idx); older versions may use item.GetNodeLabel(idx)
    for obj in (graph, item):
        if obj is not None and hasattr(obj, "GetNodeLabel"):
            try:
                lbl = obj.GetNodeLabel(node_index)
                if lbl:
                    return str(lbl).strip()
            except Exception:
                continue
    return ""


def find_node_map(item: Any) -> dict[str, int]:
    """Resolve 1-based node indices by node label, with safe fallback defaults."""
    graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
    num_nodes = _safe_get_num_nodes(item, graph)

    label_to_idx: dict[str, int] = {}
    for idx in range(1, num_nodes + 1):
        raw_label = _safe_get_node_label(item, graph, idx).upper().replace(" ", "_")
        if not raw_label:
            continue
        for key in EXPECTED_LABELS:
            if key in raw_label and key not in label_to_idx:
                label_to_idx[key] = idx

    # Safe fallback indices if user hasn't labeled nodes yet
    if num_nodes >= 5:
        defaults = {
            "PRIMARY_CDL": 2,
            "TONE_CONTRAST": 3,
            "GLOBAL_COLOR": 4,
            "SKIN_MATCH": 5,
        }
        for key, def_idx in defaults.items():
            label_to_idx.setdefault(key, def_idx)
    elif num_nodes == 4:
        defaults = {
            "PRIMARY_CDL": 1,
            "TONE_CONTRAST": 2,
            "GLOBAL_COLOR": 3,
            "SKIN_MATCH": 4,
        }
        for key, def_idx in defaults.items():
            label_to_idx.setdefault(key, def_idx)
    elif num_nodes >= 2:
        label_to_idx.setdefault("PRIMARY_CDL", 1)
        label_to_idx.setdefault("GLOBAL_COLOR", 2)
    else:
        label_to_idx.setdefault("GLOBAL_COLOR", 1)

    return label_to_idx


def _set_nodes_enabled(item: Any, indices: list[int], enabled: bool) -> list[int]:
    """Toggle node enabled state if API supports Graph.SetNodeEnabled (Resolve 18.5+)."""
    graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
    toggled: list[int] = []
    if graph is not None and hasattr(graph, "SetNodeEnabled"):
        for idx in indices:
            try:
                if graph.SetNodeEnabled(idx, enabled):
                    toggled.append(idx)
            except Exception:
                continue
    return toggled


def export_clean_source_frame(
    project: Any,
    timeline: Any,
    item: Any,
    node_map: dict[str, int],
    out_png: Path,
) -> Path:
    """Export current playhead frame with downstream match nodes temporarily bypassed.

    Prevents double-grading when re-running color match on an already-graded clip.
    Leaves Node 1 (CST) active so if user uses a CST node, source frame is clean Rec.709!
    """
    out_png.parent.mkdir(parents=True, exist_ok=True)
    match_indices = sorted(set(node_map.values()))
    disabled = _set_nodes_enabled(item, match_indices, False)

    try:
        # Preferred Resolve 17/18/19/20 direct frame export (does not clutter Gallery)
        if hasattr(project, "ExportCurrentFrameAsStill"):
            ok = project.ExportCurrentFrameAsStill(str(out_png))
            if ok and out_png.is_file():
                return out_png

        # Fallback: Gallery GrabStill -> ExportStills -> DeleteStills
        still = timeline.GrabStill() if hasattr(timeline, "GrabStill") else None
        if still is None:
            raise RuntimeError(
                "Gagal mengambil frame aktif (ExportCurrentFrameAsStill & GrabStill gagal). "
                "Pastikan playhead berada di atas clip video pada Color Page."
            )
        gallery = project.GetGallery()
        album = gallery.GetCurrentStillAlbum()
        prefix = out_png.stem
        try:
            ok = album.ExportStills([still], str(out_png.parent), prefix, "png")
            if not ok:
                raise RuntimeError("Gallery.ExportStills() gagal mengekspor frame PNG.")
            candidates = sorted(
                out_png.parent.glob(f"{prefix}*.png"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if not candidates:
                raise FileNotFoundError(f"File still ekspor tidak ditemukan di {out_png.parent}")
            if candidates[0] != out_png:
                shutil.move(str(candidates[0]), str(out_png))
            return out_png
        finally:
            try:
                album.DeleteStills([still])
            except Exception:
                pass
    finally:
        if disabled:
            _set_nodes_enabled(item, disabled, True)


def run_decomposer_subprocess(
    config: dict[str, Any],
    src_png: Path,
    ref_path: Path,
    work_dir: Path,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run engine.node_decomposer inside the isolated .venv and parse manifest JSON."""
    opts = options or {}
    venv_python = Path(config["venv_python"])
    project_root = Path(config["project_root"])

    if not venv_python.is_file():
        raise FileNotFoundError(
            f"Python .venv tidak ditemukan di: {venv_python}. "
            f"Jalankan install_to_resolve.py atau periksa resolve_scripts/config.json."
        )

    prefix = str(opts.get("title_prefix") or f"{config.get('lut_prefix', 'RCM')}_{int(time.time())}")
    cmd = [
        str(venv_python),
        "-m",
        "engine.node_decomposer",
        "--src",
        str(src_png),
        "--ref",
        str(ref_path),
        "--out-dir",
        str(work_dir),
        "--idt",
        str(opts.get("idt", config.get("default_idt", "srgb"))),
        "--mode",
        str(opts.get("mode", config.get("default_mode", "balanced"))),
        "--size",
        str(int(opts.get("size", config.get("default_size", 33)))),
        "--strength",
        str(float(opts.get("strength", config.get("default_strength", 0.85)))),
        "--tone-strength",
        str(float(opts.get("tone_strength", config.get("default_tone_strength", 0.85)))),
        "--color-strength",
        str(float(opts.get("color_strength", config.get("default_color_strength", 0.85)))),
        "--skin-strength",
        str(float(opts.get("skin_strength", config.get("default_skin_strength", 0.80)))),
        "--skin-protect-global",
        str(float(opts.get("skin_protect_global", config.get("default_skin_protect_global", 0.85)))),
        "--exposure",
        str(float(opts.get("exposure", 0.0))),
        "--contrast",
        str(float(opts.get("contrast", 0.0))),
        "--temp",
        str(float(opts.get("temp", 0.0))),
        "--tint",
        str(float(opts.get("tint", 0.0))),
        "--saturation",
        str(float(opts.get("saturation", 1.0))),
        "--title-prefix",
        prefix,
        "--no-previews",
        "--json",
    ]

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{project_root}{os.pathsep}{existing_pp}" if existing_pp else str(project_root)

    proc = subprocess.run(
        cmd,
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"node_decomposer gagal (exit={proc.returncode}):\n{proc.stderr or proc.stdout}"
        )
    return json.loads(proc.stdout)


def apply_multinode_manifest(
    project: Any,
    item: Any,
    manifest: dict[str, Any],
    master_lut_dir: Path,
    node_map: dict[str, int],
    skin_apply_mode: str = "lut_only",
) -> dict[str, Any]:
    """Copy generated LUTs to Resolve Master LUT root, refresh list, and apply CDL + LUTs."""
    master_lut_dir.mkdir(parents=True, exist_ok=True)
    nodes = manifest["nodes"]
    applied: dict[str, Any] = {}

    # 1. Copy all required .cube files directly to Master LUT root (no subfolder per Resolve API limit)
    lut_keys_to_copy = []
    if "TONE_CONTRAST" in node_map:
        lut_keys_to_copy.append("TONE_CONTRAST")
    if "GLOBAL_COLOR" in node_map:
        lut_keys_to_copy.append("GLOBAL_COLOR")
    if "SKIN_MATCH" in node_map and skin_apply_mode != "cdl_only":
        lut_keys_to_copy.append("SKIN_MATCH")

    copied_names: dict[str, str] = {}
    for key in lut_keys_to_copy:
        src_cube = Path(nodes[key]["lut_path"])
        dst_cube = master_lut_dir / src_cube.name
        shutil.copy2(src_cube, dst_cube)
        copied_names[key] = dst_cube.name

    # 2. Critical: refresh Resolve LUT registry before calling SetLUT()
    if copied_names and hasattr(project, "RefreshLUTList"):
        project.RefreshLUTList()

    # 3. Apply Node 2: PRIMARY_CDL
    if "PRIMARY_CDL" in node_map:
        idx = node_map["PRIMARY_CDL"]
        cdl_dict = dict(nodes["PRIMARY_CDL"]["resolve_cdl"])
        cdl_dict["NodeIndex"] = str(idx)
        ok = bool(item.SetCDL(cdl_dict))
        applied["PRIMARY_CDL"] = {"node": idx, "ok": ok, "cdl": cdl_dict}

    # 4. Apply Node 3: TONE_CONTRAST (Luma-only .cube)
    if "TONE_CONTRAST" in node_map:
        idx = node_map["TONE_CONTRAST"]
        lut_name = copied_names["TONE_CONTRAST"]
        ok = bool(item.SetLUT(idx, lut_name))
        applied["TONE_CONTRAST"] = {"node": idx, "ok": ok, "lut": lut_name}

    # 5. Apply Node 4: GLOBAL_COLOR (Chroma-only .cube)
    if "GLOBAL_COLOR" in node_map:
        idx = node_map["GLOBAL_COLOR"]
        lut_name = copied_names["GLOBAL_COLOR"]
        ok = bool(item.SetLUT(idx, lut_name))
        applied["GLOBAL_COLOR"] = {"node": idx, "ok": ok, "lut": lut_name}

    # 6. Apply Node 5: SKIN_MATCH (HSL Qualifier already lives in DRX template!)
    if "SKIN_MATCH" in node_map:
        idx = node_map["SKIN_MATCH"]
        if skin_apply_mode == "cdl_only":
            # Pure native Resolve Primary Wheels CDL (no LUT on skin node)
            item.SetLUT(idx, "")
            skin_cdl = dict(nodes["SKIN_MATCH"]["resolve_cdl"])
            skin_cdl["NodeIndex"] = str(idx)
            ok = bool(item.SetCDL(skin_cdl))
            applied["SKIN_MATCH"] = {
                "node": idx,
                "mode": "cdl_only",
                "ok": ok,
                "cdl": skin_cdl,
                "skin_mode": nodes["SKIN_MATCH"]["analysis"]["mode"],
            }
        else:
            # Precision OKLab skin LUT + neutral CDL so user wheels start clean at 0
            lut_name = copied_names["SKIN_MATCH"]
            ok_lut = bool(item.SetLUT(idx, lut_name))
            neutral = {"NodeIndex": str(idx), **NEUTRAL_CDL_TEMPLATE}
            item.SetCDL(neutral)
            applied["SKIN_MATCH"] = {
                "node": idx,
                "mode": "lut_only",
                "ok": ok_lut,
                "lut": lut_name,
                "skin_mode": nodes["SKIN_MATCH"]["analysis"]["mode"],
            }

    return applied


def _ensure_color_version(item: Any, version_name: str) -> str:
    """Create a unique local Color Version (type=0) so the original grade is preserved."""
    if not hasattr(item, "AddVersion"):
        return ""
    existing = item.GetVersionNameList(0) or []
    candidate = version_name
    suffix = 2
    while candidate in existing:
        candidate = f"{version_name}_{suffix}"
        suffix += 1
    if item.AddVersion(candidate, 0):
        return candidate
    return ""


def apply_multinode_workflow(
    resolve: Any,
    ref_path: str | Path,
    config: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """End-to-end Resolve Studio workflow for the active timeline clip."""
    cfg = config or load_config()
    opts = options or {}
    ref_file = Path(ref_path)
    if not ref_file.is_file():
        raise FileNotFoundError(f"Reference still tidak ditemukan: {ref_file}")

    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None:
        raise RuntimeError("Tidak ada project DaVinci Resolve yang terbuka.")

    timeline = project.GetCurrentTimeline()
    if timeline is None:
        raise RuntimeError("Tidak ada timeline aktif di project ini.")

    item = timeline.GetCurrentVideoItem()
    if item is None:
        raise RuntimeError("Tidak ada clip video aktif di posisi playhead.")

    # 1. Optional Color Version for non-destructive A/B comparison
    created_version = ""
    if opts.get("create_color_version", cfg.get("create_color_version", True)):
        ver_name = f"CM_{ref_file.stem[:20]}"
        created_version = _ensure_color_version(item, ver_name)

    # 2. Apply 6-node Layer Mixer + Skin Qualifier DRX template if present and node tree < 5
    drx_applied = False
    drx_path_str = str(opts.get("drx_template") or cfg.get("drx_template") or "").strip()
    graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
    num_nodes = _safe_get_num_nodes(item, graph)
    if drx_path_str and Path(drx_path_str).is_file():
        force_drx = bool(opts.get("force_drx", False))
        if force_drx or num_nodes < 5:
            if graph is not None and hasattr(graph, "ApplyGradeFromDRX"):
                drx_applied = bool(graph.ApplyGradeFromDRX(drx_path_str, 0))
            elif hasattr(item, "ApplyGradeFromDRX"):
                drx_applied = bool(item.ApplyGradeFromDRX(drx_path_str, 0))

    # 3. Discover node indices by label (PRIMARY_CDL, TONE_CONTRAST, GLOBAL_COLOR, SKIN_MATCH)
    node_map = find_node_map(item)

    # 4. Export clean frame & run multi-node decomposer in temp workspace
    with tempfile.TemporaryDirectory(prefix="resolve_cm_") as tmp:
        tmp_dir = Path(tmp)
        src_png = export_clean_source_frame(
            project=project,
            timeline=timeline,
            item=item,
            node_map=node_map,
            out_png=tmp_dir / "active_frame.png",
        )
        manifest = run_decomposer_subprocess(
            config=cfg,
            src_png=src_png,
            ref_path=ref_file,
            work_dir=tmp_dir / "out",
            options=opts,
        )
        applied = apply_multinode_manifest(
            project=project,
            item=item,
            manifest=manifest,
            master_lut_dir=Path(cfg["master_lut_dir"]),
            node_map=node_map,
            skin_apply_mode=str(opts.get("skin_apply_mode", cfg.get("skin_apply_mode", "lut_only"))),
        )

    return {
        "clip_name": item.GetName() if hasattr(item, "GetName") else "ActiveClip",
        "version_created": created_version,
        "drx_applied": drx_applied,
        "node_map": node_map,
        "applied": applied,
        "elapsed_ms": manifest.get("elapsed_ms"),
        "primary_cdl": manifest["nodes"]["PRIMARY_CDL"]["cdl"],
        "skin_analysis": manifest["nodes"]["SKIN_MATCH"]["analysis"],
        "manifest": manifest,
    }


def apply_live_cdl_trim(
    resolve: Any,
    node_map: dict[str, int],
    base_primary_cdl: dict[str, Any],
    exposure_stops: float = 0.0,
    saturation_mult: float = 1.0,
) -> dict[str, Any]:
    """Update Node 2 PRIMARY_CDL in real time without re-running the LUT solver."""
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    item = timeline.GetCurrentVideoItem() if timeline else None
    if item is None:
        raise RuntimeError("Tidak ada clip video aktif untuk live CDL trim.")

    node_idx = int(node_map.get("PRIMARY_CDL", 2))
    gain = 2.0 ** (float(exposure_stops) * 0.5)
    base_slope = base_primary_cdl.get("slope", [1.0, 1.0, 1.0])
    base_offset = base_primary_cdl.get("offset", [0.0, 0.0, 0.0])
    base_power = base_primary_cdl.get("power", [1.0, 1.0, 1.0])
    base_sat = float(base_primary_cdl.get("saturation", 1.0))

    new_slope = [max(0.1, min(4.0, float(v) * gain)) for v in base_slope]
    new_sat = max(0.0, min(3.0, base_sat * float(saturation_mult)))

    cdl_dict = {
        "NodeIndex": str(node_idx),
        "Slope": f"{new_slope[0]:.4f} {new_slope[1]:.4f} {new_slope[2]:.4f}",
        "Offset": f"{float(base_offset[0]):.4f} {float(base_offset[1]):.4f} {float(base_offset[2]):.4f}",
        "Power": f"{float(base_power[0]):.4f} {float(base_power[1]):.4f} {float(base_power[2]):.4f}",
        "Saturation": f"{new_sat:.4f}",
    }
    ok = bool(item.SetCDL(cdl_dict))
    return {"ok": ok, "node": node_idx, "cdl": cdl_dict}


def toggle_match_nodes(resolve: Any, node_indices: list[int], enabled: bool) -> list[int]:
    """Enable or bypass specific Resolve nodes via Graph.SetNodeEnabled."""
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    item = timeline.GetCurrentVideoItem() if timeline else None
    if item is None:
        return []
    return _set_nodes_enabled(item, node_indices, enabled)


def inspect_active_clip(resolve: Any) -> dict[str, Any]:
    """Return active clip name, node count, and resolved node map for UI display."""
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    timeline = project.GetCurrentTimeline() if project else None
    item = timeline.GetCurrentVideoItem() if timeline else None
    if item is None:
        return {"connected": bool(project), "clip_name": None, "num_nodes": 0, "node_map": {}}
    graph = item.GetNodeGraph() if hasattr(item, "GetNodeGraph") else None
    return {
        "connected": True,
        "clip_name": item.GetName() if hasattr(item, "GetName") else "ActiveClip",
        "num_nodes": _safe_get_num_nodes(item, graph),
        "node_map": find_node_map(item),
    }
