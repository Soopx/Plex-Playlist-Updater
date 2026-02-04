@echo off
setlocal enabledelayedexpansion

REM --- Change these to match your setup
set "PROJECT_DIR=C:\Users\Admin\Music\playlists"
set "VENV_PY=%PROJECT_DIR%\.venv\Scripts\python.exe"
set "SCRIPT=%PROJECT_DIR%\playlist_gen.py"
set "CONFIG_DIR=%PROJECT_DIR%\config"


REM =========================
REM Spotify / Spotipy env vars (required)
REM =========================
set "SPOTIPY_CLIENT_ID=[SPOTIFY_CLIENT_ID]"
set "SPOTIPY_CLIENT_SECRET=[SPOTIFY_CLIENT_SECRET]"
set "SPOTIPY_REDIRECT_URI=http://127.0.0.1:8888/callback"

cd /d "%PROJECT_DIR%"

REM Run each YAML config
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-ChildItem -LiteralPath '%CONFIG_DIR%' -Filter *.yml | ForEach-Object { & '%VENV_PY%' '%SCRIPT%' -c $_.FullName }"

REM Propagate last errorlevel (note: only last run’s exit code)
exit /b %errorlevel%
