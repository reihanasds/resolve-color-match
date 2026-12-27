# Panduan 1 Menit: Membuat Template 6-Node `.drx` (Layer Mixer + HSL Skin Mask)

Karena API resmi Blackmagic tidak memiliki fungsi `AddNode()` atau `SetQualifier()`, struktur node + HSL Skin Qualifier dibuat **sekali saja** di DaVinci Resolve Studio lalu diekspor sebagai `.drx`. Setelah itu, script `ColorMatch_MultiNode` otomatis menerapkan seluruh node tree ini ke clip mana pun dengan 1 klik!

## 1. Susunan Node di Color Page

Buat 6 Corrector Node + 1 Layer Mixer dengan urutan berikut:

```text
                                           ┌─► [Node 4: GLOBAL_COLOR] ──┐
[Node 1: CST] ─► [Node 2: PRIMARY_CDL] ─► [Node 3: TONE_CONTRAST]       ├─► (Layer Mixer) ─► [Node 6: POLISH]
                                           └─► [Node 5: SKIN_MATCH]  ───┘
                                                (HSL Skin Qualifier)
```

### Langkah Cepat di Color Page Resolve Studio:
1. Mulai dari 1 node default, beri label (`Right-click > Change Label`): **`01_CST`**
   - *(Opsional)* Jika footage kamu kamera Log (mis. S-Log3), pasang **Color Space Transform (CST)** di Node 1: `Sony S-Gamut3.Cine / S-Log3` → `Rec.709 / Gamma 2.4`. *(Jika pakai Resolve Color Management / footage sudah Rec.709, biarkan Node 1 kosong sebagai bypass).*
2. Tekan **`Alt+S`** (Serial Node), beri label: **`02_PRIMARY_CDL`**
3. Tekan **`Alt+S`**, beri label: **`03_TONE_CONTRAST`**
4. Tekan **`Alt+S`**, beri label: **`04_GLOBAL_COLOR`**
5. Klik Node 4, lalu tekan **`Alt+L`** (*Add Layer Node*)! Ini otomatis membuat **Node 5** di bawah Node 4 + **Layer Mixer** yang terhubung langsung ke output Node 3!
   - Beri label Node 5: **`05_SKIN_MATCH`**
   - **Kenapa ini penting?** Karena input Node 5 diambil langsung dari **Node 3 (`TONE_CONTRAST`)** *sebelum* warna global Node 4, jadi mask kulit kamu tetap bersih dan tidak rusak walaupun Node 4 kamu ubah-ubah!
6. Klik Node 5 (**`05_SKIN_MATCH`**), buka panel **Qualifier (HSL)**:
   - Aktifkan **Hue**: Center ≈ `24°`, Width ≈ `36°`, Softness ≈ `22` (menangkap garis skin-tone vectorscope merah-oranye-kuning)
   - Aktifkan **Saturation**: Low ≈ `12`, High ≈ `78`, Low Soft ≈ `10`, High Soft ≈ `15`
   - Aktifkan **Luminance**: Low ≈ `15`, High ≈ `92`, Low Soft ≈ `10`, High Soft ≈ `10`
   - Di **Matte Finesse**: set **Denoise** ≈ `15` dan **Blur Radius** ≈ `8` agar tepi mask kulit sehalus sutera (tidak bergerigi).
7. Klik output **Layer Mixer**, tekan **`Alt+S`**, beri label: **`06_POLISH`** (kosong, siap untuk finishing Curves / Vignette / Grain).

## 2. Export Menjadi `.drx`

1. Klik kanan di Viewer Color Page → **Grab Still**.
2. Buka panel **Gallery** → klik kanan Still yang baru dibuat → **Export...**
3. Simpan sebagai:
   `D:\resolve-color-match\templates\6node_skin_layer_mixer.drx`
   *(atau copy ke folder `templates\` yang sama di mesin DaVinci Resolve Studio Anda)*.

## 3. Verifikasi Label Node

Script `ColorMatch_MultiNode.py` otomatis mencari node berdasarkan kata kunci label (`PRIMARY_CDL`, `TONE_CONTRAST`, `GLOBAL_COLOR`, `SKIN_MATCH`) melalui `Graph.GetNodeLabel(i)` — jadi nomor urut node tidak akan pernah tertukar!

## 4. Cara Mengulik Hasil Setelah Script Berjalan

- **Exposure / White Balance**: klik Node 2 (`02_PRIMARY_CDL`) → putar langsung roda **Primary / Offset / Gain / Gamma**!
- **Kurangi/Tambah Kontras**: klik Node 3 (`03_TONE_CONTRAST`) → atur **Key > Key Output Gain** (atau tekan `Ctrl+D` untuk bypass).
- **Kurangi/Tambah Warna Environment**: klik Node 4 (`04_GLOBAL_COLOR`) → atur **Key Output Gain** (kulit tidak ikut terpengaruh!).
- **Haluskan Masking & Warna Kulit**: klik Node 5 (`05_SKIN_MATCH`) → tekan **`Shift+H`** untuk melihat mask kulit → fine-tune Qualifier jika perlu, atau atur **Key Output Gain** / Primary Wheels langsung di Node 5!
