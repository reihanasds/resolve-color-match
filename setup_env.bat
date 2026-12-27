@echo off
cd /d "%~dp0"
echo === Resolve Color Match — Windows Environment Setup ===

if not exist "vendor\lut-match\python\pyproject.toml" (
    echo [1/4] Mengambil submodule vendor/lut-match...
    git submodule update --init --recursive
    if errorlevel 1 (
        echo [INFO] Fallback: clone Lumonopolis/lut-match...
        git clone --depth 1 https://github.com/Lumonopolis/lut-match.git vendor\lut-match
    )
)

echo [2/4] Membuat virtual environment .venv...
python -m venv .venv
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan di PATH. Install Python 3.10+ terlebih dahulu.
    pause
    exit /b 1
)

echo [3/4] Meng-install lut-match dan dependensi (numpy, scipy, pillow)...
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip
"%~dp0.venv\Scripts\python.exe" -m pip install -e "%~dp0vendor\lut-match\python"
if errorlevel 1 (
    echo [ERROR] Gagal meng-install lut-match.
    pause
    exit /b 1
)

echo [4/4] Menjalankan automated tests...
"%~dp0.venv\Scripts\python.exe" -m unittest discover -s tests -p "test_*.py" -v
if errorlevel 1 (
    echo [WARN] Ada test yang gagal, periksa log di atas.
    pause
    exit /b 1
)

echo.
echo [OK] Setup selesai!
echo - Buka dashboard lokal     : run_dashboard.bat
echo - Install ke Resolve Studio: .venv\Scripts\python.exe install_to_resolve.py
pause
