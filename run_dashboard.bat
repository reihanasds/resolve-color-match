@echo off
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [ERROR] .venv belum ditemukan. Jalankan setup_env.bat terlebih dahulu!
    pause
    exit /b 1
)
echo Starting Resolve Color Match Local Dashboard...
"%~dp0.venv\Scripts\python.exe" "%~dp0dashboard\server.py" %*
pause
