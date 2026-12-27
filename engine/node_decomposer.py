"""Multi-Node Color Match Decomposer & Reference Skin-Tone Matcher.

Decomposes a reference-still color match into independent, tweakable nodes for
DaVinci Resolve Studio's official Scripting API (ApplyGradeFromDRX + SetCDL + SetLUT):

    [01_CST (optional)]
          |
    [02_PRIMARY_CDL]       -> Native Resolve ASC CDL (Slope / Offset / Power / Sat)
          |
    [03_TONE_CONTRAST]     -> Luma-only 3D .cube LUT (0% inversions, chroma neutral)
          |
          +---> [04_GLOBAL_COLOR] -> Chroma-only 3D .cube LUT (environment & split-tone)
          |                                   |
          +---> [05_SKIN_MATCH]  -------------+---> (Layer Mixer) ---> [06_POLISH]
                (Resolve HSL Skin Qualifier + Reference-Matched Skin CDL / LUT)

Built strictly on top of Lumonopolis/lut-match (MIT) and official Blackmagic Resolve API.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import time

import numpy as np
from PIL import Image
from scipy.interpolate import PchipInterpolator
from scipy.ndimage import gaussian_filter

from engine.camera_idts import (
    SUPPORTED_IDTS,
    apply_extended_idt as apply_idt,
)
from lut_match.color import (
    linear_to_srgb,
    oklab_to_srgb,
    srgb_to_linear,
    srgb_to_oklab,
)
from lut_match.io import (
    apply_lut,
    identity_lut,
    inspect_lut,
    load_image,
    save_cube,
    save_image,
)
from lut_match.solver import (
    ColoristTrim,
    _density_weights,
    _fit_luminance_curve,
    _laplacian_smooth_3d,
    _monotone_separable_smooth_3d,
    _project_monotone_lattice,
    _smoothstep_band,
    _srgb_endpoint_curve,
    _strict_neutral_mean,
    _subsample_rgb,
    solve_lut,
)


@dataclass
class NodeMatchConfig:
    idt: str = "srgb"
    mode: str = "balanced"
    size: int = 33
    strength: float = 0.85
    tone_strength: float = 0.85
    color_strength: float = 0.85
    skin_strength: float = 0.80
    skin_protect_global: float = 0.85
    smoothness: float = 0.35
    exposure: float = 0.0
    contrast: float = 0.0
    temp: float = 0.0
    tint: float = 0.0
    saturation: float = 1.0
    skin_apply_mode: str = "cdl_and_lut"  # "cdl_only" | "lut_only" | "cdl_and_lut"
    title_prefix: str = "ColorMatch"
    save_previews: bool = True


def apply_asc_cdl(rgb: np.ndarray, cdl: dict[str, list[float] | float]) -> np.ndarray:
    """Apply standard ASC CDL (Slope, Offset, Power, Saturation) in [0, 1] RGB."""
    arr = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    slope = np.asarray(cdl["slope"], dtype=np.float64).reshape((1, 1, 3))
    offset = np.asarray(cdl["offset"], dtype=np.float64).reshape((1, 1, 3))
    power = np.asarray(cdl["power"], dtype=np.float64).reshape((1, 1, 3))
    sat = float(cdl.get("saturation", 1.0))

    lin = np.clip(arr * slope + offset, 0.0, 1.0)
    # Guard zero before fractional power
    out = np.power(np.maximum(lin, 1e-8), power)
    out = np.where(lin <= 1e-8, 0.0, out)

    if abs(sat - 1.0) > 1e-6:
        luma = (
            0.2126 * out[..., 0] + 0.7152 * out[..., 1] + 0.0722 * out[..., 2]
        )[..., None]
        out = luma + sat * (out - luma)
    return np.clip(out, 0.0, 1.0)


def format_resolve_cdl(cdl: dict[str, list[float] | float], node_index: int) -> dict[str, str]:
    """Convert numeric CDL dict into DaVinci Resolve TimelineItem.SetCDL() string dict."""
    s = cdl["slope"]
    o = cdl["offset"]
    p = cdl["power"]
    sat = float(cdl.get("saturation", 1.0))
    return {
        "NodeIndex": str(int(node_index)),
        "Slope": f"{s[0]:.4f} {s[1]:.4f} {s[2]:.4f}",
        "Offset": f"{o[0]:.4f} {o[1]:.4f} {o[2]:.4f}",
        "Power": f"{p[0]:.4f} {p[1]:.4f} {p[2]:.4f}",
        "Saturation": f"{sat:.4f}",
    }


def compute_skin_mask(rgb: np.ndarray, softness: float = 1.0) -> np.ndarray:
    """Compute smooth [0, 1] skin-tone probability matte aligned with OKLab skin locus.

    Matches the vectorscope skin-tone line (~44 deg in OKLab, L in [0.22, 0.88],
    chroma in [0.018, 0.19]). Used both for pixel analysis and dashboard Shift+H preview.
    """
    arr = np.clip(np.asarray(rgb, dtype=np.float64), 0.0, 1.0)
    orig_shape = arr.shape[:-1]
    lab = srgb_to_oklab(arr.reshape((-1, 3)))
    l_v = lab[:, 0]
    a_v = lab[:, 1]
    b_v = lab[:, 2]
    c_v = np.hypot(a_v, b_v)
    h_deg = np.degrees(np.arctan2(b_v, a_v)) % 360.0

    # Smooth band masks in L, Chroma, and Hue
    m_l = _smoothstep_band(l_v, 0.24, 0.86, 0.10 * softness)
    m_c = _smoothstep_band(c_v, 0.022, 0.185, 0.024 * softness)
    dh = ((h_deg - 44.0 + 180.0) % 360.0) - 180.0
    m_h = np.exp(-0.5 * (dh / (19.0 * softness)) ** 2)

    # Extra guard: skin almost always has R > G >= B*0.85 in display space
    flat = arr.reshape((-1, 3))
    rg_gap = np.clip((flat[:, 0] - flat[:, 1] + 0.01) / 0.06, 0.0, 1.0)
    rb_gap = np.clip((flat[:, 0] - flat[:, 2] + 0.01) / 0.08, 0.0, 1.0)
    m_rgb = rg_gap * rb_gap

    mask = np.clip(m_l * m_c * m_h * m_rgb, 0.0, 1.0).reshape(orig_shape)
    if mask.ndim == 2 and min(mask.shape) >= 32:
        # Spatial feathering similar to Resolve Qualifier Blur Radius + Denoise
        sigma = max(1.2, min(mask.shape) / 360.0)
        mask = np.clip(gaussian_filter(mask, sigma=sigma), 0.0, 1.0)
    return mask


def _rgb_to_hex(rgb: np.ndarray) -> str:
    c = np.rint(np.clip(rgb, 0.0, 1.0) * 255.0).astype(int)
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}"


def _fit_primary_cdl(
    src_working: np.ndarray,
    ref_rgb: np.ndarray,
    strength: float,
    exposure_trim: float = 0.0,
    temp_trim: float = 0.0,
    tint_trim: float = 0.0,
    sat_trim: float = 1.0,
) -> dict[str, list[float] | float]:
    """Fit conservative Node 2 Primary ASC CDL (exposure, WB, black-point, midtone power)."""
    s_samp = _subsample_rgb(np.clip(src_working, 0.0, 1.0), 16384)
    r_samp = _subsample_rgb(np.clip(ref_rgb, 0.0, 1.0), 16384)

    s_lab = srgb_to_oklab(s_samp)
    r_lab = srgb_to_oklab(r_samp)
    w_s = _density_weights(s_lab)
    w_r = _density_weights(r_lab)

    # 1. Global exposure gain from mid-high luminance (65th percentile)
    l_s_50 = float(np.quantile(s_lab[:, 0], 0.50))
    l_r_50 = float(np.quantile(r_lab[:, 0], 0.50))
    l_s_85 = float(np.quantile(s_lab[:, 0], 0.85))
    l_r_85 = float(np.quantile(r_lab[:, 0], 0.85))

    raw_gain = (l_r_85 + 0.08) / max(l_s_85 + 0.08, 0.12)
    gain = 1.0 + 0.55 * strength * (float(np.clip(raw_gain, 0.72, 1.38)) - 1.0)
    if abs(exposure_trim) > 1e-5:
        gain *= 2.0 ** (exposure_trim * 0.5)
    gain = float(np.clip(gain, 0.65, 1.55))

    # 2. Neutral white-balance slope tint from neutral pixels
    mu_s, cov_s = _strict_neutral_mean(s_lab[:, 1:3], w_s, sigma=0.06)
    mu_r, cov_r = _strict_neutral_mean(r_lab[:, 1:3], w_r, sigma=0.06)
    neu_conf = float(np.clip((min(cov_s, cov_r) - 0.02) / 0.14, 0.0, 1.0))
    d_ab = (mu_r - mu_s) * (0.45 * strength * neu_conf)
    d_ab[0] += 0.010 * temp_trim + 0.035 * tint_trim
    d_ab[1] += 0.040 * temp_trim - 0.008 * tint_trim

    # Convert tiny OKLab neutral shift at L=0.6 to RGB channel multipliers
    base_mid = oklab_to_srgb(np.array([[0.60, 0.0, 0.0]]))[0]
    shifted_mid = oklab_to_srgb(np.array([[0.60, float(np.clip(d_ab[0], -0.05, 0.05)), float(np.clip(d_ab[1], -0.05, 0.05))]]))[0]
    wb_mult = np.clip(shifted_mid / np.maximum(base_mid, 1e-4), 0.86, 1.16)
    # Normalize WB multiplier to preserve luminance
    wb_luma = 0.2126 * wb_mult[0] + 0.7152 * wb_mult[1] + 0.0722 * wb_mult[2]
    wb_mult = wb_mult / max(float(wb_luma), 1e-4)

    slope = np.clip(gain * wb_mult, 0.60, 1.65)

    # 3. Gentle black-point offset (2nd percentile luminance)
    b_s = float(np.quantile(np.min(s_samp, axis=1), 0.02))
    b_r = float(np.quantile(np.min(r_samp, axis=1), 0.02))
    off_scalar = float(np.clip(0.45 * strength * (b_r - b_s * gain), -0.035, 0.045))
    offset = np.array([off_scalar, off_scalar, off_scalar], dtype=np.float64)

    # 4. Midtone gamma (CDL Power) to match median brightness after slope+offset
    est_mid = float(np.clip(l_s_50 * gain + off_scalar, 0.08, 0.92))
    tgt_mid = float(np.clip(l_s_50 + 0.55 * strength * (l_r_50 - l_s_50), 0.08, 0.92))
    raw_power = math.log(max(tgt_mid, 1e-4)) / math.log(max(est_mid, 1e-4))
    power_scalar = float(np.clip(raw_power, 0.82, 1.22))
    power = np.array([power_scalar, power_scalar, power_scalar], dtype=np.float64)

    return {
        "slope": [round(float(v), 4) for v in slope],
        "offset": [round(float(v), 4) for v in offset],
        "power": [round(float(v), 4) for v in power],
        "saturation": round(float(np.clip(sat_trim, 0.0, 2.0)), 4),
    }


def _fit_luma_only_tone_lut(
    src_after_cdl: np.ndarray,
    ref_rgb: np.ndarray,
    size: int,
    tone_strength: float,
    contrast_trim: float,
    smoothness: float,
    mode: str,
) -> np.ndarray:
    """Fit Node 3 Luma-Only Tone/Contrast 3D LUT (keeps OKLab a,b chroma neutral)."""
    s_samp = _subsample_rgb(np.clip(src_after_cdl, 0.0, 1.0), 24576)
    r_samp = _subsample_rgb(np.clip(ref_rgb, 0.0, 1.0), 24576)
    s_lab = srgb_to_oklab(s_samp)
    r_lab = srgb_to_oklab(r_samp)
    w_s = _density_weights(s_lab)
    w_r = _density_weights(r_lab)

    grid65 = np.linspace(0.0, 1.0, 65, dtype=np.float64)
    ep_gain = 0.42 if mode == "balanced" else 0.58
    ep_y = _srgb_endpoint_curve(s_samp, r_samp, ep_gain=ep_gain, neu_gate=0.75)
    ep_pchip = PchipInterpolator(grid65, ep_y, extrapolate=True)
    l_curve = _fit_luminance_curve(
        s_lab[:, 0], w_s, r_lab[:, 0], w_r, shadow_lift=0.0, highlight_rolloff=0.0
    )

    ident = identity_lut(size)
    flat = ident.reshape((-1, 3))
    toned_ep = np.clip(ep_pchip(flat), 0.0, 1.0)
    lab_in = srgb_to_oklab(flat)
    lab_ep = srgb_to_oklab(toned_ep)

    luma_blend = 0.35 if mode == "balanced" else 0.55
    l_target = (1.0 - luma_blend) * lab_ep[:, 0] + luma_blend * np.clip(l_curve(lab_in[:, 0]), 0.0, 1.0)

    if abs(contrast_trim) > 1e-5:
        k = 1.0 + 1.2 * float(np.clip(contrast_trim, -0.5, 0.5))
        lo = 0.5 * np.power(np.clip(2.0 * l_target, 0.0, 1.0), k)
        hi = 1.0 - 0.5 * np.power(np.clip(2.0 * (1.0 - l_target), 0.0, 1.0), k)
        l_target = np.where(l_target <= 0.5, lo, hi)

    l_out = (1.0 - tone_strength) * lab_in[:, 0] + tone_strength * np.clip(l_target, 0.0, 1.0)

    # Preserve original OKLab chroma (a, b), gently attenuating only near 0/1 gamut bounds
    gamut_guard = np.clip(np.minimum(l_out / 0.06, (1.0 - l_out) / 0.06), 0.0, 1.0)
    ab_scale = 0.85 + 0.15 * gamut_guard
    lab_out = np.column_stack([l_out, lab_in[:, 1] * ab_scale, lab_in[:, 2] * ab_scale])

    rgb_out = np.clip(oklab_to_srgb(lab_out), 0.0, 1.0).reshape((size, size, size, 3))
    rgb_out = _laplacian_smooth_3d(rgb_out, smoothness=smoothness * 0.6)
    rgb_out = _project_monotone_lattice(rgb_out, max_iters=64)
    rgb_out = _monotone_separable_smooth_3d(rgb_out, smoothness=smoothness * 0.5)
    return np.clip(rgb_out, 0.0, 1.0)


def _fit_chroma_only_global_lut(
    src_after_tone: np.ndarray,
    ref_rgb: np.ndarray,
    size: int,
    color_strength: float,
    skin_protect: float,
    smoothness: float,
    mode: str,
) -> np.ndarray:
    """Fit Node 4 Chroma-Only Global Color & Split-Tone LUT (zero luminance jump)."""
    full_lut = solve_lut(
        src_rgb=src_after_tone,
        ref_rgbs=[ref_rgb],
        size=size,
        strength=color_strength,
        skin_protect=skin_protect,
        smoothness=smoothness,
        idt="srgb",
        mode=mode,
    )
    ident = identity_lut(size)
    lab_in = srgb_to_oklab(ident.reshape((-1, 3)))
    lab_full = srgb_to_oklab(full_lut.reshape((-1, 3)))

    # Keep input luminance L_in intact; transfer ONLY (a, b) palette & split-toning
    lab_chroma = np.column_stack([lab_in[:, 0], lab_full[:, 1], lab_full[:, 2]])
    rgb_out = np.clip(oklab_to_srgb(lab_chroma), 0.0, 1.0).reshape((size, size, size, 3))
    rgb_out = _project_monotone_lattice(rgb_out, max_iters=64)
    rgb_out = _monotone_separable_smooth_3d(rgb_out, smoothness=smoothness * 0.4)
    return np.clip(rgb_out, 0.0, 1.0)


def _skin_cluster_stats(rgb: np.ndarray, mask: np.ndarray) -> dict[str, object]:
    flat_rgb = np.clip(rgb, 0.0, 1.0).reshape((-1, 3))
    w = np.clip(mask, 0.0, 1.0).reshape((-1,))
    coverage = float(np.mean(w > 0.25))
    w_sum = float(np.sum(w))
    if w_sum < 1e-4 or coverage < 0.002:
        return {
            "has_skin": False,
            "coverage": round(coverage, 5),
            "mean_lab": [0.62, 0.055, 0.055],
            "mean_rgb": [0.65, 0.48, 0.39],
            "hue_deg": 45.0,
            "chroma": 0.078,
            "hex": "#a67a63",
        }
    lab = srgb_to_oklab(flat_rgb)
    mean_lab = (lab * w[:, None]).sum(axis=0) / w_sum
    mean_rgb = (flat_rgb * w[:, None]).sum(axis=0) / w_sum
    hue_deg = float(np.degrees(np.arctan2(mean_lab[2], mean_lab[1])) % 360.0)
    chroma = float(np.hypot(mean_lab[1], mean_lab[2]))
    return {
        "has_skin": True,
        "coverage": round(coverage, 5),
        "mean_lab": [round(float(v), 5) for v in mean_lab],
        "mean_rgb": [round(float(v), 5) for v in mean_rgb],
        "hue_deg": round(hue_deg, 2),
        "chroma": round(chroma, 5),
        "hex": _rgb_to_hex(mean_rgb),
    }


def _fit_skin_match_node(
    src_after_tone: np.ndarray,
    ref_rgb: np.ndarray,
    size: int,
    skin_strength: float,
    smoothness: float,
) -> tuple[dict[str, list[float] | float], np.ndarray, dict[str, object], np.ndarray]:
    """Analyze skin cluster in Source vs Reference and build Node 5 Skin CDL + Skin LUT.

    Returns (skin_cdl, skin_lut, skin_analysis, src_skin_mask).
    """
    src_mask = compute_skin_mask(src_after_tone)
    ref_mask = compute_skin_mask(ref_rgb)

    src_stats = _skin_cluster_stats(src_after_tone, src_mask)
    ref_stats = _skin_cluster_stats(ref_rgb, ref_mask)

    s_lab = np.asarray(src_stats["mean_lab"], dtype=np.float64)
    s_hue = float(src_stats["hue_deg"])
    s_chr = max(float(src_stats["chroma"]), 0.02)

    if ref_stats["has_skin"] and float(ref_stats["coverage"]) >= 0.012:
        # Mode 1: Direct Reference Skin-Tone Match
        match_mode = "direct_reference_skin"
        r_lab = np.asarray(ref_stats["mean_lab"], dtype=np.float64)
        r_hue = float(ref_stats["hue_deg"])
        r_chr = max(float(ref_stats["chroma"]), 0.02)

        d_l = float(np.clip(r_lab[0] - s_lab[0], -0.14, 0.14)) * skin_strength
        raw_dh = ((r_hue - s_hue + 180.0) % 360.0) - 180.0
        d_hue_deg = float(np.clip(raw_dh, -16.0, 16.0)) * skin_strength
        c_ratio = float(np.clip(r_chr / s_chr, 0.72, 1.32))
        c_scale = 1.0 + (c_ratio - 1.0) * skin_strength
        note = (
            f"Referensi memiliki piksel kulit ({ref_stats['coverage']*100:.1f}% frame). "
            f"Skin Match menyelaraskan kulit footage langsung ke target kulit referensi."
        )
    else:
        # Mode 2: Reference-Harmonized Skin (reference has no visible faces/skin)
        match_mode = "reference_harmonized_skin"
        r_samp = _subsample_rgb(np.clip(ref_rgb, 0.0, 1.0), 16384)
        r_all_lab = srgb_to_oklab(r_samp)
        mid_w = np.exp(-0.5 * ((r_all_lab[:, 0] - 0.55) / 0.22) ** 2)
        mid_w_sum = max(float(np.sum(mid_w)), 1e-8)
        ref_mid_lab = (r_all_lab * mid_w[:, None]).sum(axis=0) / mid_w_sum

        # Subtly harmonize skin luminance & warmth with reference midtones,
        # strictly anchored near natural vectorscope skin-tone line (40..50 deg)
        d_l = float(np.clip((ref_mid_lab[0] - s_lab[0]) * 0.28, -0.07, 0.07)) * skin_strength
        warmth_nudge = float(np.clip(ref_mid_lab[2] * 45.0, -5.0, 6.0))
        target_hue = float(np.clip(45.0 + warmth_nudge, 38.0, 52.0))
        raw_dh = ((target_hue - s_hue + 180.0) % 360.0) - 180.0
        d_hue_deg = float(np.clip(raw_dh, -8.0, 8.0)) * skin_strength

        ref_c = float(np.mean(np.hypot(r_all_lab[:, 1], r_all_lab[:, 2])))
        c_nudge = float(np.clip(ref_c / 0.085, 0.85, 1.15))
        c_scale = 1.0 + (c_nudge - 1.0) * 0.45 * skin_strength
        note = (
            f"Referensi tidak memiliki wajah/kulit signifikan ({ref_stats['coverage']*100:.2f}% frame). "
            f"Menggunakan Reference-Harmonized Skin agar kulit tetap natural di garis skin-tone sekaligus menyatu dengan mood referensi."
        )

    # Target skin OKLab & RGB swatch for inspection
    tgt_hue_rad = math.radians(s_hue + d_hue_deg)
    tgt_chr = float(np.clip(s_chr * c_scale, 0.015, 0.22))
    tgt_lab = np.array(
        [
            float(np.clip(s_lab[0] + d_l, 0.15, 0.90)),
            tgt_chr * math.cos(tgt_hue_rad),
            tgt_chr * math.sin(tgt_hue_rad),
        ],
        dtype=np.float64,
    )
    tgt_rgb = np.clip(oklab_to_srgb(tgt_lab[None, :])[0], 0.0, 1.0)

    # 1. Build native ASC CDL for Node 5 (directly editable on Resolve Primary Wheels!)
    src_mean_rgb = np.asarray(src_stats["mean_rgb"], dtype=np.float64)
    # Channel-wise slope ratio moving Source Skin mean -> Target Skin mean
    raw_slope = tgt_rgb / np.maximum(src_mean_rgb, 0.06)
    skin_slope = np.clip(raw_slope, 0.78, 1.28)
    # Keep offset near zero, power=1.0, saturation reflects subtle chroma adjustment
    skin_cdl = {
        "slope": [round(float(v), 4) for v in skin_slope],
        "offset": [0.0, 0.0, 0.0],
        "power": [1.0, 1.0, 1.0],
        "saturation": round(float(np.clip(c_scale, 0.75, 1.25)), 4),
    }

    # 2. Build precision OKLab Skin-Match 3D LUT (0% inversions, smooth everywhere)
    ident = identity_lut(size)
    lab_in = srgb_to_oklab(ident.reshape((-1, 3)))
    a_in = lab_in[:, 1]
    b_in = lab_in[:, 2]
    c_in = np.hypot(a_in, b_in)
    h_in = np.arctan2(b_in, a_in)

    dh_rad = math.radians(d_hue_deg)
    # Smoothly apply shift with fade near black/white to prevent clipping/inversions
    fade = (
        np.clip(lab_in[:, 0] / 0.10, 0.0, 1.0)
        * np.clip((1.0 - lab_in[:, 0]) / 0.10, 0.0, 1.0)
    )
    l_new = np.clip(lab_in[:, 0] + d_l * fade, 0.0, 1.0)
    c_new = c_in * (1.0 + (c_scale - 1.0) * fade)
    h_new = h_in + dh_rad * fade
    lab_new = np.column_stack([l_new, c_new * np.cos(h_new), c_new * np.sin(h_new)])

    skin_lut = np.clip(oklab_to_srgb(lab_new), 0.0, 1.0).reshape((size, size, size, 3))
    skin_lut = _project_monotone_lattice(skin_lut, max_iters=64)
    skin_lut = _monotone_separable_smooth_3d(skin_lut, smoothness=smoothness * 0.4)

    analysis = {
        "mode": match_mode,
        "note": note,
        "source_skin": src_stats,
        "reference_skin": ref_stats,
        "target_skin": {
            "mean_lab": [round(float(v), 5) for v in tgt_lab],
            "mean_rgb": [round(float(v), 5) for v in tgt_rgb],
            "hue_deg": round((s_hue + d_hue_deg) % 360.0, 2),
            "chroma": round(tgt_chr, 5),
            "hex": _rgb_to_hex(tgt_rgb),
        },
        "delta": {
            "luma": round(d_l, 4),
            "hue_deg": round(d_hue_deg, 2),
            "chroma_scale": round(c_scale, 4),
        },
    }
    return skin_cdl, skin_lut, analysis, src_mask


def _render_skin_mask_highlight(rgb: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Render a Resolve Shift+H style highlight preview of the detected skin mask."""
    arr = np.clip(rgb, 0.0, 1.0)
    m = np.clip(mask, 0.0, 1.0)[..., None]
    gray = (0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2])[..., None]
    bg = np.concatenate([gray * 0.28, gray * 0.29, gray * 0.33], axis=-1)
    # Subtle warm rim tint on soft mask edges so falloff is visible
    edge = np.clip(4.0 * m * (1.0 - m), 0.0, 1.0)
    tint = np.array([1.0, 0.62, 0.12], dtype=np.float64).reshape((1, 1, 3))
    comp = bg * (1.0 - m) + arr * m
    comp = comp * (1.0 - 0.25 * edge) + tint * (0.25 * edge)
    return np.clip(comp, 0.0, 1.0)


def run_multinode_match(
    src_path: str | Path,
    ref_path: str | Path,
    out_dir: str | Path,
    config: NodeMatchConfig | None = None,
) -> dict[str, object]:
    """Run full multi-node decomposition + skin-tone reference matching.

    Writes 3 .cube LUTs, manifest.json (with Resolve CDL dicts), and optional stage previews.
    """
    cfg = config or NodeMatchConfig()
    if cfg.idt not in SUPPORTED_IDTS:
        raise ValueError(f"Unsupported IDT: {cfg.idt}")
    if cfg.mode not in ("balanced", "creative"):
        raise ValueError(f"Unsupported mode: {cfg.mode}")
    if cfg.size not in (17, 33, 65):
        raise ValueError(f"Unsupported LUT size: {cfg.size}")

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()

    src_raw = load_image(src_path)
    ref_rgb = load_image(ref_path)

    # Node 1 equivalent (CST / IDT into working Rec.709/sRGB space)
    src_working = apply_idt(src_raw, idt=cfg.idt) if cfg.idt != "srgb" else np.clip(src_raw, 0.0, 1.0)

    # Node 2: Primary Exposure & WB (Native Resolve ASC CDL)
    primary_cdl = _fit_primary_cdl(
        src_working=src_working,
        ref_rgb=ref_rgb,
        strength=cfg.strength,
        exposure_trim=cfg.exposure,
        temp_trim=cfg.temp,
        tint_trim=cfg.tint,
        sat_trim=cfg.saturation,
    )
    stage_primary = apply_asc_cdl(src_working, primary_cdl)

    # Node 3: Tone & Contrast (Luma-Only .cube LUT)
    eff_tone = float(np.clip(cfg.tone_strength * cfg.strength, 0.0, 1.0))
    tone_lut = _fit_luma_only_tone_lut(
        src_after_cdl=stage_primary,
        ref_rgb=ref_rgb,
        size=cfg.size,
        tone_strength=eff_tone,
        contrast_trim=cfg.contrast,
        smoothness=cfg.smoothness,
        mode=cfg.mode,
    )
    stage_tone = apply_lut(stage_primary, tone_lut)

    # Node 4: Global Environment Color & Split-Tone (Chroma-Only .cube LUT)
    eff_color = float(np.clip(cfg.color_strength * cfg.strength, 0.0, 1.0))
    global_color_lut = _fit_chroma_only_global_lut(
        src_after_tone=stage_tone,
        ref_rgb=ref_rgb,
        size=cfg.size,
        color_strength=eff_color,
        skin_protect=cfg.skin_protect_global,
        smoothness=cfg.smoothness,
        mode=cfg.mode,
    )
    branch_global = apply_lut(stage_tone, global_color_lut)

    # Node 5: Masked Skin-Tone Match (pulls key cleanly from stage_tone / Node 3!)
    eff_skin = float(np.clip(cfg.skin_strength * cfg.strength, 0.0, 1.0))
    skin_cdl, skin_lut, skin_analysis, skin_mask = _fit_skin_match_node(
        src_after_tone=stage_tone,
        ref_rgb=ref_rgb,
        size=cfg.size,
        skin_strength=eff_skin,
        smoothness=cfg.smoothness,
    )

    if cfg.skin_apply_mode == "cdl_only":
        branch_skin = apply_asc_cdl(stage_tone, skin_cdl)
    elif cfg.skin_apply_mode == "lut_only":
        branch_skin = apply_lut(stage_tone, skin_lut)
    else:
        # Apply skin LUT (exact OKLab hue/chroma/luma) while keeping CDL neutral for user wheels,
        # OR expose skin_cdl as the editable starting point. For exact preview parity with Resolve:
        # In "cdl_and_lut" we use skin_lut for Node 5 LUT and neutral CDL, OR in "cdl_only" pure CDL.
        # Actually: let's apply skin_lut on Node 5 and store skin_cdl as alternative pure-CDL preset!
        branch_skin = apply_lut(stage_tone, skin_lut)

    # Layer Mixer composite: Node 5 (masked skin) overrides Node 4 (global color) inside skin matte
    m3 = skin_mask[..., None]
    stage_final = np.clip(branch_global * (1.0 - m3) + branch_skin * m3, 0.0, 1.0)

    # Save 3 independent .cube LUTs
    prefix = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in cfg.title_prefix).strip("_") or "ColorMatch"
    tone_name = f"{prefix}_03_ToneContrast_{cfg.size}.cube"
    color_name = f"{prefix}_04_GlobalColor_{cfg.size}.cube"
    skin_name = f"{prefix}_05_SkinMatch_{cfg.size}.cube"

    tone_path = out_path / tone_name
    color_path = out_path / color_name
    skin_path = out_path / skin_name

    save_cube(tone_lut, tone_path, title=f"{prefix} Tone Contrast")
    save_cube(global_color_lut, color_path, title=f"{prefix} Global Color")
    save_cube(skin_lut, skin_path, title=f"{prefix} Skin Match")

    tone_metrics = {"size": cfg.size, **inspect_lut(tone_lut)}
    color_metrics = {"size": cfg.size, **inspect_lut(global_color_lut)}
    skin_metrics = {"size": cfg.size, **inspect_lut(skin_lut)}

    previews: dict[str, str] = {}
    if cfg.save_previews:
        skin_highlight = _render_skin_mask_highlight(stage_tone, skin_mask)
        preview_map = {
            "working": (f"{prefix}_prev_01_working.jpg", src_working),
            "primary": (f"{prefix}_prev_02_primary.jpg", stage_primary),
            "tone": (f"{prefix}_prev_03_tone.jpg", stage_tone),
            "global_color": (f"{prefix}_prev_04_global.jpg", branch_global),
            "skin_mask": (f"{prefix}_prev_05_skin_mask.jpg", skin_highlight),
            "final": (f"{prefix}_prev_06_final.jpg", stage_final),
        }
        for key, (fname, arr) in preview_map.items():
            p = out_path / fname
            save_image(arr, p)
            previews[key] = fname

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    manifest: dict[str, object] = {
        "schema_version": 1,
        "architecture": "resolve_6node_layer_mixer_option_a",
        "elapsed_ms": elapsed_ms,
        "source": str(Path(src_path).resolve()),
        "reference": str(Path(ref_path).resolve()),
        "config": asdict(cfg),
        "nodes": {
            "PRIMARY_CDL": {
                "default_index": 2,
                "cdl": primary_cdl,
                "resolve_cdl": format_resolve_cdl(primary_cdl, 2),
            },
            "TONE_CONTRAST": {
                "default_index": 3,
                "lut_name": tone_name,
                "lut_path": str(tone_path.resolve()),
                "metrics": tone_metrics,
            },
            "GLOBAL_COLOR": {
                "default_index": 4,
                "lut_name": color_name,
                "lut_path": str(color_path.resolve()),
                "metrics": color_metrics,
            },
            "SKIN_MATCH": {
                "default_index": 5,
                "apply_mode": cfg.skin_apply_mode,
                "cdl": skin_cdl,
                "resolve_cdl": format_resolve_cdl(skin_cdl, 5),
                "lut_name": skin_name,
                "lut_path": str(skin_path.resolve()),
                "metrics": skin_metrics,
                "analysis": skin_analysis,
            },
        },
        "previews": previews,
    }

    manifest_path = out_path / f"{prefix}_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path.resolve())
    return manifest


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="node-decomposer",
        description="Decompose reference color match into DaVinci Resolve multi-node CDL + split .cube LUTs + Skin Match.",
    )
    p.add_argument("--src", required=True, help="Source footage frame path.")
    p.add_argument("--ref", required=True, help="Reference film still path.")
    p.add_argument("--out-dir", required=True, help="Output directory for LUTs and manifest.json.")
    p.add_argument("--idt", default="srgb", choices=SUPPORTED_IDTS)
    p.add_argument("--mode", default="balanced", choices=("balanced", "creative"))
    p.add_argument("--size", type=int, default=33, choices=(17, 33, 65))
    p.add_argument("--strength", type=float, default=0.85)
    p.add_argument("--tone-strength", type=float, default=0.85)
    p.add_argument("--color-strength", type=float, default=0.85)
    p.add_argument("--skin-strength", type=float, default=0.80)
    p.add_argument("--skin-protect-global", type=float, default=0.85)
    p.add_argument("--smoothness", type=float, default=0.35)
    p.add_argument("--exposure", type=float, default=0.0)
    p.add_argument("--contrast", type=float, default=0.0)
    p.add_argument("--temp", type=float, default=0.0)
    p.add_argument("--tint", type=float, default=0.0)
    p.add_argument("--saturation", type=float, default=1.0)
    p.add_argument(
        "--skin-apply-mode",
        default="cdl_and_lut",
        choices=("cdl_only", "lut_only", "cdl_and_lut"),
    )
    p.add_argument("--title-prefix", default="ColorMatch")
    p.add_argument("--no-previews", action="store_true")
    p.add_argument("--json", action="store_true", help="Print full manifest JSON to stdout.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    cfg = NodeMatchConfig(
        idt=args.idt,
        mode=args.mode,
        size=args.size,
        strength=args.strength,
        tone_strength=args.tone_strength,
        color_strength=args.color_strength,
        skin_strength=args.skin_strength,
        skin_protect_global=args.skin_protect_global,
        smoothness=args.smoothness,
        exposure=args.exposure,
        contrast=args.contrast,
        temp=args.temp,
        tint=args.tint,
        saturation=args.saturation,
        skin_apply_mode=args.skin_apply_mode,
        title_prefix=args.title_prefix,
        save_previews=not args.no_previews,
    )
    manifest = run_multinode_match(args.src, args.ref, args.out_dir, cfg)
    if args.json:
        print(json.dumps(manifest, indent=2))
    else:
        nodes = manifest["nodes"]
        skin = nodes["SKIN_MATCH"]["analysis"]
        print(f"Multi-node match complete in {manifest['elapsed_ms']} ms")
        print(f"  Node 2 PRIMARY_CDL:   {nodes['PRIMARY_CDL']['resolve_cdl']}")
        print(
            f"  Node 3 TONE_CONTRAST: {nodes['TONE_CONTRAST']['lut_name']} "
            f"(inversions={nodes['TONE_CONTRAST']['metrics']['inversion_count']})"
        )
        print(
            f"  Node 4 GLOBAL_COLOR:  {nodes['GLOBAL_COLOR']['lut_name']} "
            f"(inversions={nodes['GLOBAL_COLOR']['metrics']['inversion_count']})"
        )
        print(
            f"  Node 5 SKIN_MATCH:    {nodes['SKIN_MATCH']['lut_name']} "
            f"(mode={skin['mode']}, dHue={skin['delta']['hue_deg']:+.2f} deg, "
            f"inversions={nodes['SKIN_MATCH']['metrics']['inversion_count']})"
        )
        print(f"  Manifest:             {manifest['manifest_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
