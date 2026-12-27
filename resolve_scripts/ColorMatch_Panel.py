#!/usr/bin/env python3
"""DaVinci Resolve Studio Native Panel UI (Tahap 3 — Fusion UIManager).

Install via `install_to_resolve.py`, then launch from inside DaVinci Resolve Studio:
    Workspace > Scripts > Color > ColorMatch_Panel

Features:
- Reference Film Still picker (native Resolve file dialog) + optional .drx template picker
- Source IDT, Transfer Mode, LUT Grid Size (17/33/65), and Skin Apply Mode selectors
- Per-node Strength sliders (Master, Tone/Contrast, Global Color, Skin Match, Global Skin Protect)
- Live Real-Time Exposure & Saturation Trim sliders updating Node 2 (PRIMARY_CDL) via SetCDL()
- Quick Bypass toggles for Match Nodes / Skin Node + Create New Color Version checkbox
- Built 100% with official Blackmagic Resolve API & Fusion UIManager (no PyQt/Tkinter required)
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from color_match_core import (
    apply_live_cdl_trim,
    apply_multinode_workflow,
    inspect_active_clip,
    load_config,
    toggle_match_nodes,
)

SUPPORTED_IDTS = (
    "srgb",
    "rec709",
    "slog1",
    "slog2",
    "slog3",
    "slog3-sgamut3",
    "vlog",
    "vlog-l",
    "clog",
    "clog2",
    "clog3",
    "flog",
    "flog2",
    "nlog",
    "dlog",
    "dlog-m",
    "bmd-film-gen5",
    "logc3",
    "logc4",
    "redlog3g10",
    "apple-log",
    "l-log",
    "davinci-intermediate",
    "acescct",
    "hlg",
)

SKIN_APPLY_MODES = (
    ("lut_only", "OKLab Skin LUT + Clean Wheels (Recommended)"),
    ("cdl_only", "Pure Native Primary Wheels (SetCDL Only)"),
)


def _get_resolve_fusion_bmd():
    bmd_obj = globals().get("bmd")
    fusion_obj = globals().get("fusion") or globals().get("fu")

    if bmd_obj is not None:
        resolve_obj = bmd_obj.scriptapp("Resolve")
        if fusion_obj is None:
            fusion_obj = bmd_obj.scriptapp("Fusion")
        return resolve_obj, fusion_obj, bmd_obj

    import DaVinciResolveScript as dvr_script  # type: ignore

    resolve_obj = dvr_script.scriptapp("Resolve")
    fusion_obj = resolve_obj.Fusion() if resolve_obj else None
    return resolve_obj, fusion_obj, dvr_script


def build_and_run_panel(
    resolve: Any,
    fusion: Any,
    bmd_mod: Any,
    config: dict[str, Any] | None = None,
    auto_run_loop: bool = True,
) -> dict[str, Any]:
    """Construct the native Resolve Fusion UIManager window and wire all event handlers.

    When `auto_run_loop=False` (used in automated unit tests), returns the window,
    items, handlers, and state dictionary without blocking on `disp.RunLoop()`.
    """
    cfg = config or load_config()
    ui = fusion.UIManager
    disp = bmd_mod.UIDispatcher(ui)

    state: dict[str, Any] = {
        "last_result": None,
        "base_primary_cdl": {
            "slope": [1.0, 1.0, 1.0],
            "offset": [0.0, 0.0, 0.0],
            "power": [1.0, 1.0, 1.0],
            "saturation": 1.0,
        },
        "node_map": {"PRIMARY_CDL": 2, "TONE_CONTRAST": 3, "GLOBAL_COLOR": 4, "SKIN_MATCH": 5},
        "match_bypassed": False,
        "skin_bypassed": False,
    }

    def _slider_row(slider_id: str, label_text: str, value_id: str, default_text: str):
        return ui.HGroup(
            {"Spacing": 8, "Weight": 0},
            [
                ui.Label({"Text": label_text, "Weight": 0.38}),
                ui.Slider(
                    {
                        "ID": slider_id,
                        "Weight": 0.48,
                        "Events": {"ValueChanged": True},
                    }
                ),
                ui.Label(
                    {
                        "ID": value_id,
                        "Text": default_text,
                        "Alignment": {"AlignRight": True, "AlignVCenter": True},
                        "Weight": 0.14,
                    }
                ),
            ],
        )

    win = disp.AddWindow(
        {
            "ID": "ColorMatchWin",
            "WindowTitle": "Resolve Color Match — 6-Node + Skin Mask Panel",
            "Geometry": [160, 110, 540, 680],
            "Spacing": 8,
        },
        [
            ui.VGroup(
                {"Spacing": 8},
                [
                    # Active clip banner
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Label(
                                {
                                    "ID": "ClipInfoLabel",
                                    "Text": "Active Clip: (checking...)",
                                    "Weight": 0.78,
                                }
                            ),
                            ui.Button(
                                {
                                    "ID": "RefreshClipBtn",
                                    "Text": "Refresh Clip",
                                    "Weight": 0.22,
                                }
                            ),
                        ],
                    ),
                    # Reference still picker
                    ui.Label({"Text": "1. Reference Film Still", "Weight": 0}),
                    ui.HGroup(
                        {"Spacing": 6, "Weight": 0},
                        [
                            ui.LineEdit(
                                {
                                    "ID": "RefPathEdit",
                                    "PlaceholderText": "Pilih screenshot film referensi (.jpg / .png)...",
                                    "Weight": 0.78,
                                }
                            ),
                            ui.Button({"ID": "BrowseRefBtn", "Text": "Browse...", "Weight": 0.22}),
                        ],
                    ),
                    # Optional DRX template picker
                    ui.Label({"Text": "2. 6-Node Layer Mixer Template (.drx — Opsional)", "Weight": 0}),
                    ui.HGroup(
                        {"Spacing": 6, "Weight": 0},
                        [
                            ui.LineEdit(
                                {
                                    "ID": "DrxPathEdit",
                                    "Text": str(cfg.get("drx_template", "")),
                                    "PlaceholderText": "Path ke templates/6node_skin_layer_mixer.drx",
                                    "Weight": 0.78,
                                }
                            ),
                            ui.Button({"ID": "BrowseDrxBtn", "Text": "Browse .drx", "Weight": 0.22}),
                        ],
                    ),
                    # Pipeline selectors
                    ui.Label({"Text": "3. Pipeline & Solver Settings", "Weight": 0}),
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Label({"Text": "Source IDT:", "Weight": 0.22}),
                            ui.ComboBox({"ID": "IdtCombo", "Weight": 0.33}),
                            ui.Label({"Text": "Mode:", "Weight": 0.16}),
                            ui.ComboBox({"ID": "ModeCombo", "Weight": 0.29}),
                        ],
                    ),
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Label({"Text": "LUT Grid:", "Weight": 0.22}),
                            ui.ComboBox({"ID": "SizeCombo", "Weight": 0.20}),
                            ui.Label({"Text": "Node 5 Skin:", "Weight": 0.22}),
                            ui.ComboBox({"ID": "SkinModeCombo", "Weight": 0.36}),
                        ],
                    ),
                    # Multi-node strength sliders
                    ui.Label({"Text": "4. Multi-Node Strength Controls", "Weight": 0}),
                    _slider_row("MasterSlider", "Master Strength", "MasterVal", "85%"),
                    _slider_row("ToneSlider", "Node 3 · Tone/Contrast", "ToneVal", "85%"),
                    _slider_row("ColorSlider", "Node 4 · Global Color", "ColorVal", "85%"),
                    _slider_row("SkinSlider", "Node 5 · Skin Match", "SkinVal", "80%"),
                    _slider_row("SkinProtSlider", "Global Skin Protect", "SkinProtVal", "85%"),
                    # Live real-time CDL trim
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Label({"Text": "5. Live Primary Trim (Node 2 CDL — Real-Time)", "Weight": 0.78}),
                            ui.Button({"ID": "ResetTrimBtn", "Text": "Reset Trim", "Weight": 0.22}),
                        ],
                    ),
                    _slider_row("ExpTrimSlider", "Exposure (stops)", "ExpTrimVal", "+0.00"),
                    _slider_row("SatTrimSlider", "Saturation", "SatTrimVal", "1.00"),
                    # Checkboxes
                    ui.HGroup(
                        {"Spacing": 12, "Weight": 0},
                        [
                            ui.CheckBox(
                                {
                                    "ID": "VersionCheck",
                                    "Text": "Create New Color Version (A/B Safe)",
                                    "Checked": bool(cfg.get("create_color_version", True)),
                                }
                            ),
                            ui.CheckBox(
                                {
                                    "ID": "ForceDrxCheck",
                                    "Text": "Force Apply .drx",
                                    "Checked": False,
                                }
                            ),
                        ],
                    ),
                    # Primary action buttons
                    ui.HGroup(
                        {"Spacing": 8, "Weight": 0},
                        [
                            ui.Button(
                                {
                                    "ID": "CreateGradeBtn",
                                    "Text": "Create Grade (6-Node + Skin Match)",
                                    "Weight": 0.56,
                                }
                            ),
                            ui.Button(
                                {
                                    "ID": "ToggleSkinBtn",
                                    "Text": "Bypass Skin",
                                    "Weight": 0.22,
                                }
                            ),
                            ui.Button(
                                {
                                    "ID": "ToggleAllBtn",
                                    "Text": "Bypass Match",
                                    "Weight": 0.22,
                                }
                            ),
                        ],
                    ),
                    # Status & log box
                    ui.TextEdit(
                        {
                            "ID": "StatusLog",
                            "ReadOnly": True,
                            "Text": "Siap. Pilih Reference Film Still lalu klik 'Create Grade'.",
                            "Weight": 1.0,
                        }
                    ),
                ],
            )
        ],
    )

    itm = win.GetItems()

    # Populate ComboBoxes
    for idt in SUPPORTED_IDTS:
        itm["IdtCombo"].AddItem(idt)
    default_idt = str(cfg.get("default_idt", "srgb"))
    if default_idt in SUPPORTED_IDTS:
        itm["IdtCombo"].CurrentIndex = SUPPORTED_IDTS.index(default_idt)

    modes = ("balanced", "creative")
    for m in modes:
        itm["ModeCombo"].AddItem(m)
    default_mode = str(cfg.get("default_mode", "balanced"))
    itm["ModeCombo"].CurrentIndex = modes.index(default_mode) if default_mode in modes else 0

    sizes = ("33", "17", "65")
    for sz in sizes:
        itm["SizeCombo"].AddItem(sz)
    default_size = str(cfg.get("default_size", 33))
    itm["SizeCombo"].CurrentIndex = sizes.index(default_size) if default_size in sizes else 0

    for _, label in SKIN_APPLY_MODES:
        itm["SkinModeCombo"].AddItem(label)
    default_skin_mode = str(cfg.get("skin_apply_mode", "lut_only"))
    itm["SkinModeCombo"].CurrentIndex = 1 if default_skin_mode == "cdl_only" else 0

    # Initialize Sliders
    def _init_slider(sid: str, lo: int, hi: int, val: int) -> None:
        itm[sid].Minimum = lo
        itm[sid].Maximum = hi
        itm[sid].Value = val

    _init_slider("MasterSlider", 0, 100, int(round(float(cfg.get("default_strength", 0.85)) * 100)))
    _init_slider("ToneSlider", 0, 100, int(round(float(cfg.get("default_tone_strength", 0.85)) * 100)))
    _init_slider("ColorSlider", 0, 100, int(round(float(cfg.get("default_color_strength", 0.85)) * 100)))
    _init_slider("SkinSlider", 0, 100, int(round(float(cfg.get("default_skin_strength", 0.80)) * 100)))
    _init_slider("SkinProtSlider", 0, 100, int(round(float(cfg.get("default_skin_protect_global", 0.85)) * 100)))
    _init_slider("ExpTrimSlider", -100, 100, 0)
    _init_slider("SatTrimSlider", 0, 200, 100)

    def _log(msg: str) -> None:
        itm["StatusLog"].Text = msg

    def _refresh_clip_banner(_ev=None) -> None:
        info = inspect_active_clip(resolve)
        if info["clip_name"]:
            state["node_map"] = info["node_map"]
            itm["ClipInfoLabel"].Text = (
                f"Active Clip: {info['clip_name']} ({info['num_nodes']} nodes)"
            )
        else:
            itm["ClipInfoLabel"].Text = "Active Clip: (tidak ada clip aktif di playhead)"

    def _on_close(_ev) -> None:
        disp.ExitLoop()

    def _on_browse_ref(_ev) -> None:
        default_dir = Path(cfg["project_root"]) / "vendor" / "lut-match" / "web" / "public" / "samples"
        start_dir = str(default_dir) if default_dir.is_dir() else str(Path.home())
        selected = fusion.RequestFile(
            start_dir,
            "",
            {
                "FReqS_Title": "Pilih Reference Film Still",
                "FReqS_Filter": "Images (*.png *.jpg *.jpeg *.webp *.tif *.tiff)|*.png;*.jpg;*.jpeg;*.webp;*.tif;*.tiff",
            },
        )
        if selected:
            itm["RefPathEdit"].Text = str(selected)

    def _on_browse_drx(_ev) -> None:
        start_dir = str(Path(cfg["project_root"]) / "templates")
        selected = fusion.RequestFile(
            start_dir,
            "",
            {
                "FReqS_Title": "Pilih 6-Node Layer Mixer Template (.drx)",
                "FReqS_Filter": "DaVinci Resolve Grade (*.drx)|*.drx",
            },
        )
        if selected:
            itm["DrxPathEdit"].Text = str(selected)

    def _make_pct_handler(val_id: str):
        def _handler(ev) -> None:
            v = int(ev.get("Value", 0)) if isinstance(ev, dict) else int(ev)
            itm[val_id].Text = f"{v}%"

        return _handler

    def _apply_live_trim() -> None:
        exp_stops = float(itm["ExpTrimSlider"].Value) / 100.0
        sat_mult = float(itm["SatTrimSlider"].Value) / 100.0
        itm["ExpTrimVal"].Text = f"{exp_stops:+.2f}"
        itm["SatTrimVal"].Text = f"{sat_mult:.2f}"
        try:
            res = apply_live_cdl_trim(
                resolve=resolve,
                node_map=state["node_map"],
                base_primary_cdl=state["base_primary_cdl"],
                exposure_stops=exp_stops,
                saturation_mult=sat_mult,
            )
            if res["ok"]:
                _log(
                    f"[LIVE CDL] Node {res['node']} (PRIMARY_CDL) diperbarui instan:\n"
                    f"  Exposure Trim: {exp_stops:+.2f} stops | Saturation: {sat_mult:.2f}\n"
                    f"  Slope={res['cdl']['Slope']} | Sat={res['cdl']['Saturation']}"
                )
        except Exception as exc:
            _log(f"[WARN] Live CDL trim belum diterapkan: {exc}")

    def _on_exp_trim(ev) -> None:
        if isinstance(ev, dict) and "Value" in ev:
            itm["ExpTrimSlider"].Value = int(ev["Value"])
        _apply_live_trim()

    def _on_sat_trim(ev) -> None:
        if isinstance(ev, dict) and "Value" in ev:
            itm["SatTrimSlider"].Value = int(ev["Value"])
        _apply_live_trim()

    def _on_reset_trim(_ev) -> None:
        itm["ExpTrimSlider"].Value = 0
        itm["SatTrimSlider"].Value = 100
        _apply_live_trim()

    def _on_create_grade(_ev) -> None:
        ref_path = str(itm["RefPathEdit"].Text).strip()
        if not ref_path:
            _log("[ERROR] Pilih Reference Film Still terlebih dahulu (klik 'Browse...').")
            return

        skin_idx = int(itm["SkinModeCombo"].CurrentIndex)
        skin_apply_mode = SKIN_APPLY_MODES[skin_idx][0] if 0 <= skin_idx < len(SKIN_APPLY_MODES) else "lut_only"

        options = {
            "idt": str(itm["IdtCombo"].CurrentText or "srgb"),
            "mode": str(itm["ModeCombo"].CurrentText or "balanced"),
            "size": int(str(itm["SizeCombo"].CurrentText or "33")),
            "strength": float(itm["MasterSlider"].Value) / 100.0,
            "tone_strength": float(itm["ToneSlider"].Value) / 100.0,
            "color_strength": float(itm["ColorSlider"].Value) / 100.0,
            "skin_strength": float(itm["SkinSlider"].Value) / 100.0,
            "skin_protect_global": float(itm["SkinProtSlider"].Value) / 100.0,
            "exposure": float(itm["ExpTrimSlider"].Value) / 100.0,
            "saturation": float(itm["SatTrimSlider"].Value) / 100.0,
            "skin_apply_mode": skin_apply_mode,
            "create_color_version": bool(itm["VersionCheck"].Checked),
            "force_drx": bool(itm["ForceDrxCheck"].Checked),
            "drx_template": str(itm["DrxPathEdit"].Text).strip(),
        }

        _log("Memproses: export frame aktif -> dekomposisi 6-node -> skin match -> apply ke Resolve...")
        try:
            result = apply_multinode_workflow(
                resolve=resolve,
                ref_path=ref_path,
                config=cfg,
                options=options,
            )
            state["last_result"] = result
            state["node_map"] = result["node_map"]
            state["base_primary_cdl"] = result["primary_cdl"]
            state["match_bypassed"] = False
            state["skin_bypassed"] = False
            itm["ToggleAllBtn"].Text = "Bypass Match"
            itm["ToggleSkinBtn"].Text = "Bypass Skin"
            # Reset live trim sliders to neutral relative to the freshly baked Primary CDL
            itm["ExpTrimSlider"].Value = 0
            itm["SatTrimSlider"].Value = 100
            itm["ExpTrimVal"].Text = "+0.00"
            itm["SatTrimVal"].Text = "1.00"

            skin = result["skin_analysis"]
            lines = [
                f"[OK] Grade 6-Node selesai dalam {result['elapsed_ms']} ms!",
                f"Clip          : {result['clip_name']}",
                f"Color Version : {result['version_created'] or '(current)'} | DRX applied: {result['drx_applied']}",
                f"Node Map      : {result['node_map']}",
                f"Skin Match    : {skin['mode']} (dHue {skin['delta']['hue_deg']:+.2f} deg, C x{skin['delta']['chroma_scale']})",
                "Tip           : Pilih Node 5 (SKIN_MATCH) lalu tekan Shift+H di Resolve untuk ulik mask kulit.",
                "                Geser Exposure/Saturation di atas untuk live CDL tweak di Node 2!",
            ]
            _log("\n".join(lines))
            _refresh_clip_banner()
        except Exception as exc:
            _log(f"[ERROR] Gagal membuat grade:\n{exc}")

    def _on_toggle_skin(_ev) -> None:
        skin_idx = state["node_map"].get("SKIN_MATCH")
        if not skin_idx:
            _log("[INFO] Node SKIN_MATCH belum ditemukan di clip ini.")
            return
        state["skin_bypassed"] = not state["skin_bypassed"]
        toggle_match_nodes(resolve, [int(skin_idx)], enabled=not state["skin_bypassed"])
        itm["ToggleSkinBtn"].Text = "Enable Skin" if state["skin_bypassed"] else "Bypass Skin"
        _log(f"[NODE {skin_idx}] SKIN_MATCH {'BYPASSED' if state['skin_bypassed'] else 'ENABLED'}.")

    def _on_toggle_all(_ev) -> None:
        indices = sorted(set(int(v) for v in state["node_map"].values()))
        if not indices:
            return
        state["match_bypassed"] = not state["match_bypassed"]
        toggle_match_nodes(resolve, indices, enabled=not state["match_bypassed"])
        itm["ToggleAllBtn"].Text = "Enable Match" if state["match_bypassed"] else "Bypass Match"
        _log(f"[NODES {indices}] Match nodes {'BYPASSED (A/B Original)' if state['match_bypassed'] else 'ENABLED'}.")

    # Bind event handlers
    win.On.ColorMatchWin.Close = _on_close
    win.On.RefreshClipBtn.Clicked = _refresh_clip_banner
    win.On.BrowseRefBtn.Clicked = _on_browse_ref
    win.On.BrowseDrxBtn.Clicked = _on_browse_drx
    win.On.MasterSlider.ValueChanged = _make_pct_handler("MasterVal")
    win.On.ToneSlider.ValueChanged = _make_pct_handler("ToneVal")
    win.On.ColorSlider.ValueChanged = _make_pct_handler("ColorVal")
    win.On.SkinSlider.ValueChanged = _make_pct_handler("SkinVal")
    win.On.SkinProtSlider.ValueChanged = _make_pct_handler("SkinProtVal")
    win.On.ExpTrimSlider.ValueChanged = _on_exp_trim
    win.On.SatTrimSlider.ValueChanged = _on_sat_trim
    win.On.ResetTrimBtn.Clicked = _on_reset_trim
    win.On.CreateGradeBtn.Clicked = _on_create_grade
    win.On.ToggleSkinBtn.Clicked = _on_toggle_skin
    win.On.ToggleAllBtn.Clicked = _on_toggle_all

    _refresh_clip_banner()

    if auto_run_loop:
        win.Show()
        disp.RunLoop()
        win.Hide()

    return {
        "window": win,
        "dispatcher": disp,
        "items": itm,
        "state": state,
        "handlers": {
            "close": _on_close,
            "refresh_clip": _refresh_clip_banner,
            "browse_ref": _on_browse_ref,
            "browse_drx": _on_browse_drx,
            "create_grade": _on_create_grade,
            "exp_trim": _on_exp_trim,
            "sat_trim": _on_sat_trim,
            "reset_trim": _on_reset_trim,
            "toggle_skin": _on_toggle_skin,
            "toggle_all": _on_toggle_all,
        },
    }


def main() -> None:
    resolve, fusion, bmd_mod = _get_resolve_fusion_bmd()
    if resolve is None or fusion is None:
        print("[ERROR] Tidak bisa terhubung ke DaVinci Resolve Studio / Fusion UIManager.")
        return
    build_and_run_panel(resolve=resolve, fusion=fusion, bmd_mod=bmd_mod, auto_run_loop=True)


if __name__ == "__main__":
    main()
