@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0" || exit /b 1

if not exist ".venv\Scripts\python.exe" (
    set "PY_EXE="
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
        if not errorlevel 1 set "PY_EXE=py -3"
    )
    if not defined PY_EXE (
        for /f "delims=" %%I in ('where python 2^>nul') do (
            echo %%I | findstr /i "WindowsApps" >nul
            if errorlevel 1 if not defined PY_EXE (
                "%%I" -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
                if not errorlevel 1 set "PY_EXE=%%I"
            )
        )
    )
    if not defined PY_EXE (
        for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
            if exist "%%D\python.exe" if not defined PY_EXE (
                "%%D\python.exe" -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
                if not errorlevel 1 set "PY_EXE=%%D\python.exe"
            )
        )
    )
    if not defined PY_EXE (
        echo Python 3.10 or newer was not found.
        exit /b 1
    )
    if "!PY_EXE!"=="py -3" (
        py -3 -m venv .venv || exit /b 1
    ) else (
        "!PY_EXE!" -m venv .venv || exit /b 1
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
