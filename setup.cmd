@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>&1
    if errorlevel 1 (
        python -m venv .venv || exit /b 1
    ) else (
        py -3 -m venv .venv || exit /b 1
    )
)

".venv\Scripts\python.exe" -c "import sys; raise SystemExit(sys.version_info < (3, 10))"
if errorlevel 1 (
    echo The virtual environment needs Python 3.10 or newer.
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1

if not exist ".env" (
    (
        echo HOTEL_API_KEY=
        echo HOTEL_GEMINI_MODEL=auto
    ) > ".env"
)
echo Setup complete. Fill in HOTEL_API_KEY in .env, then run run.cmd --check-ai.
