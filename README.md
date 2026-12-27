# Resolve Color Match — Open-Source Multi-Node Color Matching Tool

Tool color matching open-source untuk **DaVinci Resolve Studio** yang menganalisis distribusi warna antara **reference film still** dan **frame footage user**, lalu memecah hasilnya menjadi **6-node Layer Mixer + Masking Skin-Tone sesuai Referensi** agar setiap komponen warna tetap bebas diulik di Color Page.

Dibangun 100% dari repositori open-source & Blackmagic Scripting API resmi:
- **Mesin matching & `.cube` 33³**: [`Lumonopolis/lut-match`](https://github.com/Lumonopolis/lut-match) (MIT) — OKLab, zero-inversion spline/PAVA, 11 camera log IDT (`slog3`, `clog2/3`, `vlog`, `logc3/4`, `apple-log`, `davinci-intermediate`, dll.)
- **Referensi algoritma**: [`hahnec/color-matcher`](https://github.com/hahnec/color-matcher)
- **Pola integrasi API Resolve**: [`nobphotographr/davinci-resolve-automation`](https://github.com/nobphotographr/davinci-resolve-automation)

---

## Arsitektur 6-Node Layer Mixer (Opsi A + Masking Skin-Tone Referensi)

```text
                                           ┌─► [Node 4: GLOBAL_COLOR] ──┐
[Node 1: CST] ─► [Node 2: PRIMARY_CDL] ─► [Node 3: TONE_CONTRAST]       ├─► (Layer Mixer) ─► [Node 6: POLISH]
                                           └─► [Node 5: SKIN_MATCH]  ───┘
                                                (HSL Skin Qualifier)
```

| Node & Label | Fungsi | Kontrol Tweak di Resolve Studio |
|---|---|---|
| `01_CST` | *(Opsional)* Log kamera → Rec.709 / DWG | Gamut & tone mapping bebas |
| `02_PRIMARY_CDL` | `SetCDL` otomatis (Exposure & White Balance global) | Putar langsung di Primary Wheels / slider live panel |
| `03_TONE_CONTRAST` | Luma-only 33³ `.cube` (`0.00%` inversions) | Bypass (`Ctrl+D`) / Key Output Gain |
| `04_GLOBAL_COLOR` | Chroma-only 33³ `.cube` (`0.00%` inversions) | Key Output Gain tanpa mengganggu warna kulit |
| `05_SKIN_MATCH` | Native HSL Skin Qualifier (input dari Node 3) + Reference Skin-Tone Matcher (`direct_reference_skin` / `reference_harmonized_skin`) | Tekan **`Shift+H`** untuk haluskan mask kulit, ubah Key Output Gain atau Primary Wheels |
| `06_POLISH` | Kosong | Curves, Hue vs Sat, Vignette, Grain |

---

## Quick Start untuk Kolaborator (Windows / macOS / Linux)

### 1. Clone Repo (beserta Submodule `lut-match`)

```bash
git clone --recurse-submodules https://github.com/reihanasds/resolve-color-match.git
cd resolve-color-match
```

*(Jika terlanjur `git clone` biasa tanpa `--recurse-submodules`, jalankan `git submodule update --init --recursive`.)*

### 2. Setup Python `.venv` & Jalankan Test

- **Windows**: double-click `setup_env.bat` (atau jalankan di terminal)
- **macOS / Linux**:
  ```bash
  chmod +x setup_env.sh && ./setup_env.sh
  ```

### 3. Coba Local Web Dashboard (Eksperimen Offline + Preview `Shift+H` Skin Mask)

- **Windows**: double-click `run_dashboard.bat`
- **macOS / Linux**: `./.venv/bin/python dashboard/server.py`
- Buka `http://127.0.0.1:8765` di browser.

### 4. Pasang ke DaVinci Resolve Studio

1. Buat template 6-node `.drx` sekali saja mengikuti panduan 1 menit di [templates/README_DRX.md](templates/README_DRX.md) dan simpan di `templates/6node_skin_layer_mixer.drx`.
2. Jalankan installer portabel:
   ```bash
   # Windows
   .venv\Scripts\python.exe install_to_resolve.py

   # macOS / Linux
   ./.venv/bin/python install_to_resolve.py
   ```
3. Buka **DaVinci Resolve Studio → Color Page → `Workspace > Scripts > Color`**:
   - **`ColorMatch_Panel`** — Panel UI native (pilih reference, dropdown IDT/Mode/Grid, slider strength per node, slider live Exposure & Saturation CDL, Bypass Skin/Match, tombol `Create Grade`).
   - **`ColorMatch_MultiNode`** — Script cepat 1-klik tanpa panel.

---

## Struktur Proyek

```text
resolve-color-match/
├── engine/
│   └── node_decomposer.py        # Multi-node decomposer + Reference Skin-Tone Matcher
├── dashboard/
│   ├── server.py                 # Local HTTP server (Python stdlib)
│   └── index.html                # Dark colorist dashboard + 6-node inspector + Shift+H skin mask
├── resolve_scripts/
│   ├── color_match_core.py       # Resolve API core (stdlib only, anti double-grading, live CDL)
│   ├── ColorMatch_MultiNode.py   # Script 1-klik untuk Workspace > Scripts
│   └── ColorMatch_Panel.py       # Panel UI native Fusion UIManager
├── templates/
│   └── README_DRX.md             # Panduan 1 menit membuat template 6-node .drx
├── tests/
│   ├── test_stage2.py            # Automated test engine + Mock Resolve API
│   └── test_stage3_panel.py      # Automated test Fusion UIManager Panel
├── vendor/lut-match/             # Git submodule -> github.com/Lumonopolis/lut-match (MIT)
├── install_to_resolve.py         # Installer portabel ke Resolve Studio
├── setup_env.bat / setup_env.sh  # One-click setup untuk kolaborator
└── run_dashboard.bat             # Launcher dashboard Windows
```

## Lisensi

MIT — lihat [LICENSE](LICENSE). Seluruh integrasi DaVinci Resolve menggunakan API scripting resmi Blackmagic Design.
