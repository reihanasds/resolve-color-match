"""Extended Camera Log / CST Input Device Transforms (IDTs).

Provides exact manufacturer OETF-inverse / gamut-matrix transforms for camera log
profiles beyond the 11 IDTs bundled in ``lut_match.color`` — without modifying the
``vendor/lut-match`` git submodule.

Supported IDTs (25 total):
  Display / Standard : srgb, rec709
  Sony               : slog1, slog2, slog3 (S-Gamut3.Cine), slog3-sgamut3
  Panasonic          : vlog, vlog-l
  Canon              : clog, clog2, clog3
  Fujifilm           : flog, flog2
  Nikon              : nlog
  DJI                : dlog, dlog-m
  Blackmagic Design  : bmd-film-gen5
  ARRI               : logc3, logc4
  RED                : redlog3g10
  Apple / Leica      : apple-log, l-log
  Grading / HDR      : davinci-intermediate, acescct, hlg
"""

from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from lut_match.color import (
    SUPPORTED_IDTS as BASE_SUPPORTED_IDTS,
    _INV_NPM_REC709,
    _M_REC2020_TO_REC709,
    _M_REC709_TO_REC2020,
    _npm_from_xy,
    _slog3_oetf_inv,
    _tone_map_scene_to_display,
    _vlog_to_linear,
    apply_idt as base_apply_idt,
    linear_to_srgb,
)


@dataclass(frozen=True)
class IdtSpec:
    id: str
    label: str
    group: str
    gamut: str
    note: str = ""


IDT_SPECS: tuple[IdtSpec, ...] = (
    # Display / Standard
    IdtSpec("srgb", "sRGB (Display / Bypass Node 1 CST)", "Display / Standard", "sRGB"),
    IdtSpec("rec709", "Rec.709 (Broadcast Gamma)", "Display / Standard", "Rec.709"),
    # Sony
    IdtSpec("slog1", "Sony S-Log1 / S-Gamut", "Sony", "S-Gamut"),
    IdtSpec("slog2", "Sony S-Log2 / S-Gamut", "Sony", "S-Gamut"),
    IdtSpec("slog3", "Sony S-Log3 / S-Gamut3.Cine", "Sony", "S-Gamut3.Cine"),
    IdtSpec("slog3-sgamut3", "Sony S-Log3 / S-Gamut3", "Sony", "S-Gamut3"),
    # Panasonic
    IdtSpec("vlog", "Panasonic V-Log / V-Gamut", "Panasonic", "V-Gamut"),
    IdtSpec("vlog-l", "Panasonic V-Log L / V-Gamut (GH4/GH5/G9)", "Panasonic", "V-Gamut"),
    # Canon
    IdtSpec("clog", "Canon Log (C-Log 1) / Cinema Gamut", "Canon", "Cinema Gamut"),
    IdtSpec("clog2", "Canon Log 2 (C-Log2) / Cinema Gamut", "Canon", "Cinema Gamut"),
    IdtSpec("clog3", "Canon Log 3 (C-Log3) / Cinema Gamut", "Canon", "Cinema Gamut"),
    # Fujifilm
    IdtSpec("flog", "Fujifilm F-Log / Rec.2020", "Fujifilm", "Rec.2020"),
    IdtSpec("flog2", "Fujifilm F-Log2 / Rec.2020", "Fujifilm", "Rec.2020"),
    # Nikon
    IdtSpec("nlog", "Nikon N-Log / Rec.2020", "Nikon", "Rec.2020"),
    # DJI
    IdtSpec("dlog", "DJI D-Log / D-Gamut", "DJI", "D-Gamut"),
    IdtSpec("dlog-m", "DJI D-Log M / Rec.709 (Approx.)", "DJI", "Rec.709", "Approx. flat profile"),
    # Blackmagic Design
    IdtSpec("bmd-film-gen5", "Blackmagic Film Gen 5 / BMD Wide Gamut", "Blackmagic Design", "BMD Wide Gamut Gen 4/5"),
    # ARRI
    IdtSpec("logc3", "ARRI LogC3 (EI 800) / AWG3", "ARRI", "ARRI Wide Gamut 3"),
    IdtSpec("logc4", "ARRI LogC4 / AWG4", "ARRI", "ARRI Wide Gamut 4"),
    # RED
    IdtSpec("redlog3g10", "RED Log3G10 / REDWideGamutRGB", "RED", "REDWideGamutRGB"),
    # Apple & Leica
    IdtSpec("apple-log", "Apple Log / Rec.2020", "Apple & Leica", "Rec.2020"),
    IdtSpec("l-log", "Leica L-Log / Rec.2020", "Apple & Leica", "Rec.2020"),
    # Grading & HDR
    IdtSpec("davinci-intermediate", "DaVinci Intermediate / DWG", "Grading & HDR", "DaVinci Wide Gamut"),
    IdtSpec("acescct", "ACEScct / AP1", "Grading & HDR", "AP1 (D60→D65)"),
    IdtSpec("hlg", "Rec.2100 HLG / Rec.2020", "Grading & HDR", "Rec.2020"),
)

SUPPORTED_IDTS: tuple[str, ...] = tuple(spec.id for spec in IDT_SPECS)
IDT_SPEC_MAP: dict[str, IdtSpec] = {spec.id: spec for spec in IDT_SPECS}

# ---------------------------------------------------------------------------
# Gamut conversion matrices to Rec.709 linear (CIE 1931 xy -> XYZ -> Rec.709)
# ---------------------------------------------------------------------------
# Sony S-Gamut and S-Gamut3 share identical official primaries (D65)
_M_SGAMUT_TO_REC709 = _INV_NPM_REC709 @ _npm_from_xy(0.730, 0.280, 0.140, 0.855, 0.100, -0.050)
# Canon Cinema Gamut (D65)
_M_CGAMUT_TO_REC709 = _INV_NPM_REC709 @ _npm_from_xy(0.740, 0.270, 0.170, 1.140, 0.080, -0.100)
# DJI D-Gamut (D65)
_M_DGAMUT_TO_REC709 = _INV_NPM_REC709 @ _npm_from_xy(0.7300, 0.2800, 0.1900, 0.7900, 0.1200, -0.0700)
# Blackmagic Wide Gamut Gen 4/5 (D65)
_M_BMDWG_TO_REC709 = _INV_NPM_REC709 @ _npm_from_xy(0.717722, 0.317118, 0.228041, 0.861569, 0.100584, -0.082045)

# ACES AP1 (D60) -> D65 via Bradford chromatic adaptation -> Rec.709
_M_BRADFORD = np.array(
    [
        [0.8951, 0.2664, -0.1614],
        [-0.7502, 1.7135, 0.0367],
        [0.0389, -0.0685, 1.0296],
    ],
    dtype=np.float64,
)
_D60_XYZ = np.array([0.32168 / 0.33767, 1.0, (1.0 - 0.32168 - 0.33767) / 0.33767], dtype=np.float64)
_D65_XYZ = np.array([0.3127 / 0.3290, 1.0, (1.0 - 0.3127 - 0.3290) / 0.3290], dtype=np.float64)
_D60_LMS = _M_BRADFORD @ _D60_XYZ
_D65_LMS = _M_BRADFORD @ _D65_XYZ
_M_CAT_D60_TO_D65 = np.linalg.inv(_M_BRADFORD) @ np.diag(_D65_LMS / _D60_LMS) @ _M_BRADFORD
_NPM_AP1_D60 = _npm_from_xy(0.713, 0.293, 0.165, 0.830, 0.128, 0.044, wx=0.32168, wy=0.33767)
_M_AP1_TO_REC709 = _INV_NPM_REC709 @ _M_CAT_D60_TO_D65 @ _NPM_AP1_D60


# ---------------------------------------------------------------------------
# Transfer functions (OETF inverse: encoded [0, 1] -> scene linear, 18% = 0.18)
# ---------------------------------------------------------------------------
def _slog1_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Sony S-Log1 (normalized 10-bit code value, 18% gray ≈ 0.385)."""
    cv = np.asarray(y, dtype=np.float64) * 1023.0
    t = (cv - 64.0) / 876.0
    return (np.power(10.0, (t - 0.616596 - 0.03) / 0.432699) - 0.037584) * 0.9


def _slog2_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Sony S-Log2 (normalized [0, 1], 18% gray ≈ 0.323)."""
    x = np.asarray(y, dtype=np.float64)
    cut = 0.030001222851889303
    slope = 3.53881278538813
    s = 219.0 / 155.0
    lin_rel = np.where(
        x >= cut,
        (np.power(10.0, (x - 0.616596 - 0.03) / 0.432699) - 0.037584) * s,
        (x - cut) / slope,
    )
    return lin_rel * 0.9


def _clog1_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Canon Log (C-Log 1, normalized [0, 1], 18% gray ≈ 0.328)."""
    x = np.asarray(y, dtype=np.float64)
    c1, c2, c3 = 0.529136, 10.1596, 0.0730597
    lin_rel = np.where(
        x >= c3,
        (np.power(10.0, (x - c3) / c1) - 1.0) / c2,
        -(np.power(10.0, (c3 - x) / c1) - 1.0) / c2,
    )
    return lin_rel * 0.9


def _flog_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Fujifilm F-Log official datasheet (18% gray ≈ 0.459)."""
    x = np.asarray(y, dtype=np.float64)
    a, b, c, d, e, f = 0.555556, 0.009468, 0.344676, 0.790453, 8.735631, 0.092864
    cut2 = 0.100537775223865
    return np.where(
        x >= cut2,
        (np.power(10.0, (x - d) / c) - b) / a,
        (x - f) / e,
    )


def _flog2_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Fujifilm F-Log2 official datasheet (18% gray ≈ 0.391 / CV 400)."""
    x = np.asarray(y, dtype=np.float64)
    a, b, c, d, e, f = 5.555556, 0.064829, 0.245281, 0.384316, 8.799461, 0.092864
    cut2 = 0.100686685370811
    return np.where(
        x >= cut2,
        (np.power(10.0, (x - d) / c) - b) / a,
        (x - f) / e,
    )


def _nlog_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Nikon N-Log official specification (18% gray ≈ CV 372 / 0.364)."""
    cv = np.asarray(y, dtype=np.float64) * 1023.0
    return np.where(
        cv < 452.0,
        np.power(np.maximum(cv / 650.0, 0.0), 3.0) - 0.0075,
        np.exp((cv - 619.0) / 150.0),
    )


def _llog_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Leica L-Log official reference manual (18% gray ≈ 0.435)."""
    x = np.asarray(y, dtype=np.float64)
    a, b, c, d, e, f = 8.0, 0.09, 0.27, 1.3, 0.0115, 0.6
    cut = a * 0.006 + b
    return np.where(
        x <= cut,
        (x - b) / a,
        (np.power(10.0, (x - f) / c) - e) / d,
    )


def _dlog_oetf_inv(y: np.ndarray) -> np.ndarray:
    """DJI D-Log official whitepaper (18% gray ≈ 0.399)."""
    x = np.asarray(y, dtype=np.float64)
    return np.where(
        x <= 0.14,
        (x - 0.0929) / 6.025,
        (np.power(10.0, (x - 0.584555) / 0.256663) - 0.0108) / 0.9892,
    )


def _dlog_m_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Approximate DJI D-Log M flat profile decode into Rec.709 scene-linear."""
    x = np.clip(np.asarray(y, dtype=np.float64), 0.0, 1.0)
    # D-Log M is a 10-bit low-contrast gamma curve close to log-toe + ~2.2 power.
    lifted = np.maximum((x - 0.06) / 0.88, 0.0)
    return np.power(lifted, 2.35) * 0.95


def _bmd_film_gen5_oetf_inv(y: np.ndarray) -> np.ndarray:
    """Blackmagic Film Generation 5 official OETF inverse (18% gray ≈ 0.384)."""
    x = np.asarray(y, dtype=np.float64)
    a = 0.08692876065491224
    b = 0.005494072432257808
    c = 0.5300133392291939
    d = 8.283605932402494
    e = 0.09246575342465753
    log_cut = d * 0.005 + e
    return np.where(
        x < log_cut,
        (x - e) / d,
        np.exp((x - c) / a) - b,
    )


def _acescct_oetf_inv(y: np.ndarray) -> np.ndarray:
    """ACEScct (S-2016-001) decode to ACES AP1 linear."""
    x = np.asarray(y, dtype=np.float64)
    cut = 0.155251141552511
    return np.where(
        x <= cut,
        (x - 0.07290553441958355) / 10.5402377416545,
        np.power(2.0, np.clip(x * 17.52 - 9.72, -16.0, 12.0)),
    )


def _hlg_oetf_inv(y: np.ndarray) -> np.ndarray:
    """ITU-R BT.2100 HLG inverse OETF."""
    x = np.clip(np.asarray(y, dtype=np.float64), 0.0, 1.0)
    a = 0.17883277
    b = 0.28466892
    c = 0.55991073
    return np.where(
        x <= 0.5,
        (x * x) / 3.0,
        (np.exp((x - c) / a) + b) / 12.0,
    )


def decode_extended_scene_linear(rgb: np.ndarray, idt: str = "srgb") -> np.ndarray:
    """Decode an encoded camera frame into Rec.709 scene-linear light (18% gray = 0.18)."""
    key = idt.lower().strip()
    if key not in IDT_SPEC_MAP:
        raise ValueError(f"Unsupported IDT '{idt}'. Expected one of: {', '.join(SUPPORTED_IDTS)}")
    x = np.asarray(rgb, dtype=np.float64)
    if key == "slog1":
        return _slog1_oetf_inv(x) @ _M_SGAMUT_TO_REC709.T
    if key == "slog2":
        return _slog2_oetf_inv(x) @ _M_SGAMUT_TO_REC709.T
    if key == "slog3-sgamut3":
        return _slog3_oetf_inv(x) @ _M_SGAMUT_TO_REC709.T
    if key == "vlog-l":
        # V-Log L shares the exact V-Log transfer curve and V-Gamut primaries
        return _vlog_to_linear(np.clip(x, 0.0, 1.0))
    if key == "clog":
        return _clog1_oetf_inv(x) @ _M_CGAMUT_TO_REC709.T
    if key == "flog":
        return _flog_oetf_inv(x) @ _M_REC2020_TO_REC709.T
    if key == "flog2":
        return _flog2_oetf_inv(x) @ _M_REC2020_TO_REC709.T
    if key == "nlog":
        return _nlog_oetf_inv(x) @ _M_REC2020_TO_REC709.T
    if key == "dlog":
        return _dlog_oetf_inv(x) @ _M_DGAMUT_TO_REC709.T
    if key == "dlog-m":
        return _dlog_m_oetf_inv(x)
    if key == "bmd-film-gen5":
        return _bmd_film_gen5_oetf_inv(x) @ _M_BMDWG_TO_REC709.T
    if key == "l-log":
        return _llog_oetf_inv(x) @ _M_REC2020_TO_REC709.T
    if key == "acescct":
        return _acescct_oetf_inv(x) @ _M_AP1_TO_REC709.T
    if key == "hlg":
        return _hlg_oetf_inv(x) @ _M_REC2020_TO_REC709.T
    from lut_match.color import decode_scene_linear

    return decode_scene_linear(x, space=key)


def apply_extended_idt(rgb: np.ndarray, idt: str = "srgb") -> np.ndarray:
    """Convert encoded image RGB from any supported IDT into working sRGB [0, 1]."""
    key = idt.lower().strip()
    if key not in IDT_SPEC_MAP:
        raise ValueError(f"Unsupported IDT '{idt}'. Expected one of: {', '.join(SUPPORTED_IDTS)}")
    if key in BASE_SUPPORTED_IDTS:
        return base_apply_idt(rgb, idt=key)
    lin = decode_extended_scene_linear(rgb, idt=key)
    return np.clip(linear_to_srgb(_tone_map_scene_to_display(lin)), 0.0, 1.0)


def infer_idt_from_filename(filename: str) -> str:
    """Infer camera log IDT from a source frame filename."""
    lower = filename.lower().replace("_", "-")
    rules = (
        ("slog3-sgamut3", ("slog3-sgamut3", "sgamut3.", "s-log3-sgamut3")),
        ("slog3", ("slog3", "s-log3")),
        ("slog2", ("slog2", "s-log2")),
        ("slog1", ("slog1", "s-log1")),
        ("vlog-l", ("vlog-l", "v-log-l", "vlogl")),
        ("vlog", ("vlog", "v-log")),
        ("clog3", ("clog3", "c-log3")),
        ("clog2", ("clog2", "c-log2")),
        ("clog", ("clog1", "c-log1", "clog", "c-log")),
        ("flog2", ("flog2", "f-log2")),
        ("flog", ("flog", "f-log")),
        ("nlog", ("nlog", "n-log")),
        ("dlog-m", ("dlog-m", "d-log-m", "dlogm")),
        ("dlog", ("dlog", "d-log")),
        ("bmd-film-gen5", ("bmd-film", "bmdfilm", "bmd-gen5", "braw-gen5", "film-gen5")),
        ("logc4", ("logc4", "log-c4")),
        ("logc3", ("logc3", "log-c3", "logc")),
        ("redlog3g10", ("redlog", "log3g10")),
        ("apple-log", ("apple-log", "applelog")),
        ("l-log", ("l-log", "llog", "leica-log")),
        ("davinci-intermediate", ("davinci", "dwg")),
        ("acescct", ("acescct", "aces-cct")),
        ("hlg", ("hlg", "bt2100", "rec2100")),
    )
    for idt_id, tokens in rules:
        if any(tok in lower for tok in tokens):
            return idt_id
    return "srgb"


def get_idt_catalog() -> list[dict[str, str]]:
    """Return UI-ready catalog of supported IDTs with group and gamut metadata."""
    return [
        {
            "id": spec.id,
            "label": spec.label,
            "group": spec.group,
            "gamut": spec.gamut,
            "note": spec.note,
        }
        for spec in IDT_SPECS
    ]
