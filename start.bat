@echo off
setlocal
title Doomscroller - Slim Start
cd /d "%~dp0"
echo ========================================================
echo   Doomscroller - Slim One Click Start
echo ========================================================
echo.

where python >nul 2>&1
if %errorlevel% neq 0 (
  echo [ERROR] python not found. Install Python 3.10+ from python.org
  pause
  exit /b 1
)

if not exist "%~dp0venv\Scripts\python.exe" (
  echo [1/3] Creating venv...
  python -m venv "%~dp0venv"
  if errorlevel 1 (
    echo venv failed
    pause
    exit /b 1
  )
) else (
  echo [1/3] venv found.
)

REM C14 (2026-12-25 audit): the marker stores a hash of requirements.txt + constraints.txt,
REM so a dependency change reinstalls instead of silently running the old venv forever.
set "REQ_HASH_FILE=%~dp0venv\.installed-requirements"
"%~dp0venv\Scripts\python.exe" -c "import hashlib,pathlib; p=pathlib.Path(r'%~dp0requirements.txt'); q=pathlib.Path(r'%~dp0constraints.txt'); print(hashlib.sha256((p.read_bytes() if p.exists() else b'')+(q.read_bytes() if q.exists() else b'')).hexdigest())" > "%REQ_HASH_FILE%.new" 2>nul
set "REQ_HASH_NEW="
if exist "%REQ_HASH_FILE%.new" set /p REQ_HASH_NEW=<"%REQ_HASH_FILE%.new"
set "REQ_HASH_OLD="
if exist "%REQ_HASH_FILE%" set /p REQ_HASH_OLD=<"%REQ_HASH_FILE%"
if not "%REQ_HASH_NEW%"=="%REQ_HASH_OLD%" (
  echo [2/3] Installing deps...
  "%~dp0venv\Scripts\python.exe" -m pip install -q -c "%~dp0constraints.txt" -r "%~dp0requirements.txt"
  if errorlevel 1 (
    echo dependency install failed
    pause
    exit /b 1
  )
  if defined REQ_HASH_NEW >"%REQ_HASH_FILE%" echo %REQ_HASH_NEW%
) else (
  echo [2/3] Deps ready.
)

if not exist "%~dp0doomscroller.db" (
  echo [3/3] Initializing DB...
  "%~dp0venv\Scripts\python.exe" "%~dp0scripts\init_db.py"
) else (
  echo [3/3] DB exists.
)

echo.
echo Starting slim API port 8000 + Control Panel port 8600...
for /f "usebackq delims=" %%U in (`""%~dp0venv\Scripts\python.exe" "%~dp0scripts\run.py" --panel-url"`) do set "PANEL_URL=%%U"
if not defined PANEL_URL set "PANEL_URL=http://localhost:8600"
start /b powershell -NoProfile -Command "Start-Sleep 3; Start-Process -FilePath $env:PANEL_URL" >nul 2>&1

"%~dp0venv\Scripts\python.exe" "%~dp0scripts\run.py" --slim
pause
