@echo off
setlocal
cd /d "%~dp0"
echo.
echo ================= Diktate setup =================
echo.

rem -- 1. Find Python 3.12+ ---------------------------------------------------
set "PY="
py -3.12 -c "pass" >nul 2>&1 && set "PY=py -3.12"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo Python 3.12 or newer was not found.
    echo Install it first:  winget install Python.Python.3.12
    echo or download from https://www.python.org/downloads/
    pause
    exit /b 1
)
echo [1/6] Python found: %PY%

rem -- 2. Virtual environment and dependencies --------------------------------
if not exist .venv ( %PY% -m venv .venv )
echo [2/6] Installing dependencies (a few minutes the first time)...
.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
.venv\Scripts\python.exe -m pip install --quiet -e ".[local]"
if errorlevel 1 ( echo dependency install failed & pause & exit /b 1 )

rem -- 3. Personal data from OneDrive (settings + vocabulary) -----------------
if not exist "%USERPROFILE%\.diktate" mkdir "%USERPROFILE%\.diktate"
if exist "%OneDrive%\Diktate-Setup\config.toml" (
    if not exist "%USERPROFILE%\.diktate\config.toml" (
        copy /y "%OneDrive%\Diktate-Setup\config.toml" "%USERPROFILE%\.diktate\" >nul
        echo [3/6] Settings copied from OneDrive
    ) else echo [3/6] Settings already present - left untouched
) else echo [3/6] No OneDrive settings found - built-in defaults will be used
if exist "%OneDrive%\Diktate-Setup\glossary.jsonl" (
    if not exist "%USERPROFILE%\.diktate\glossary.jsonl" (
        copy /y "%OneDrive%\Diktate-Setup\glossary.jsonl" "%USERPROFILE%\.diktate\" >nul
        echo       Vocabulary copied from OneDrive
    )
)

rem -- 4. API keys -------------------------------------------------------------
echo [4/6] Checking API keys...
set "MISSING="
reg query HKCU\Environment /v SONIOX_API_KEY >nul 2>&1 || set "MISSING=SONIOX_API_KEY"
reg query HKCU\Environment /v ANTHROPIC_API_KEY >nul 2>&1 || set "MISSING=%MISSING% ANTHROPIC_API_KEY"
if defined MISSING (
    echo.
    echo   Missing key^(s^): %MISSING%
    echo   Open a NEW PowerShell window and set them, e.g.:
    echo       setx SONIOX_API_KEY "paste-the-key-here"
    echo       setx ANTHROPIC_API_KEY "paste-the-key-here"
    echo   Create fresh keys for this PC at console.soniox.com and
    echo   console.anthropic.com - that keeps each machine's spend separate.
    echo.
    echo   When done, come back here and press any key. No window restart needed -
    echo   Diktate reads keys straight from the registry.
    pause
)

rem -- 5. Diagnose -------------------------------------------------------------
echo [5/6] Running diagnostics...
.venv\Scripts\python.exe -m diktate --check
echo.

rem -- 6. Start at login, and start now ----------------------------------------
echo [6/6] Installing the login shortcut and starting Diktate...
.venv\Scripts\python.exe -m diktate --install-startup
start "" .venv\Scripts\pythonw.exe run.pyw
echo.
echo Done. Hold Ctrl+Shift and talk.
pause
