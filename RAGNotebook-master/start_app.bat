@echo off
rem ============================================================
rem  YunBiJi - desktop launcher (application mode)
rem
rem  Double-click this file to start the app in ONE process:
rem  backend serves front/dist, then a window (or browser) opens.
rem
rem  vs start_rag.bat:
rem    start_rag.bat  = DEVELOPMENT (redis + backend + vite dev, 3 processes)
rem    start_app.bat  = USE         (single process, serves built dist)
rem
rem  Frontend changes require "npm run build" in front\ before they
rem  show up here. For hot-reload during development, use start_rag.bat.
rem
rem  ASCII-only on purpose: .bat files with non-ASCII text get garbled
rem  under some code pages. Console is switched to UTF-8 instead, so the
rem  Python-side Chinese log still renders correctly.
rem ============================================================

chcp 65001 >nul
title YunBiJi - RAGNotebook
cd /d "%~dp0"

set "PY=backend\.venv\Scripts\python.exe"

if not exist "%PY%" (
    echo [ERR] Python venv not found: %PY%
    echo       Create it first, then re-run this file.
    pause
    exit /b 1
)

if not exist "front\dist\index.html" (
    echo [ERR] front\dist\index.html not found.
    echo       Build the frontend first:  cd front ^&^& npm run build
    pause
    exit /b 1
)

echo Starting YunBiJi...
echo Close this window to stop the app.
echo.

"%PY%" launcher.py %*

rem Keep the window open on failure so the error stays readable.
pause
