@echo off
setlocal enabledelayedexpansion
title YunBiJi - one-click startup
rem ============================================================
rem  YunBiJi (cloud notebook) one-click startup
rem
rem  Dependency: MySQL on 3306 must already be running (not handled here)
rem  Started by this script: Redis(6379) -> Backend(8000) -> Frontend(3001)
rem  Idempotent: any service already listening on its port is skipped
rem
rem  NOTE frontend port is 3001, NOT 3000.
rem  Port 3000 is often occupied by another local project; binding it
rem  would either fail or silently make this script think the frontend
rem  is "already running" and open the wrong app.
rem ============================================================

set "ROOT=%~dp0"
set "BACKEND_DIR=%ROOT%backend"
set "FRONT_DIR=%ROOT%front"
set "REDIS_DIR=E:\Redis-7.4.3-Windows-x64-msys2\Redis-7.4.3-Windows-x64-msys2"
set "REDIS_BIN=%REDIS_DIR%\redis-server.exe"
set "PY=%BACKEND_DIR%\.venv\Scripts\python.exe"

set "BACKEND_PORT=8000"
set "FRONT_PORT=3001"

rem System32 tools (full path, immune to PATH hijack)
set "TASKLIST=%SystemRoot%\System32\tasklist.exe"
set "FIND=%SystemRoot%\System32\find.exe"
set "NETSTAT=%SystemRoot%\System32\netstat.exe"
set "FINDSTR=%SystemRoot%\System32\findstr.exe"
set "PING=%SystemRoot%\System32\ping.exe"
set "CURL=%SystemRoot%\System32\curl.exe"

echo ==========================================
echo   YunBiJi - one-click startup
echo ==========================================

rem ---- 0) Preflight ----
if not exist "%PY%" (
    echo [ERR] venv python not found: %PY%
    echo       Create it first, then re-run this script.
    pause & exit /b 1
)
if not exist "%FRONT_DIR%\node_modules" (
    echo [ERR] front/node_modules missing. Run "npm install" in front\ first.
    pause & exit /b 1
)

rem ---- 1) Redis (6379) ----
call :check_port 6379
if "!USED!"=="1" (
    echo [1/3] Redis already running on 6379.
) else (
    echo [1/3] Starting Redis on 6379...
    if not exist "%REDIS_BIN%" (
        echo       [WARN] redis-server.exe not found, skipping Redis.
    ) else (
        start "YunBiJi-Redis" /min cmd /c "cd /d "%REDIS_DIR%" && "%REDIS_BIN%" redis.conf"
    )
)

rem ---- 2) Backend (8000) ----
call :check_port %BACKEND_PORT%
if "!USED!"=="1" (
    echo [2/3] Backend already running on %BACKEND_PORT%.
) else (
    echo [2/3] Starting Backend uvicorn on %BACKEND_PORT%...
    start "YunBiJi-Backend" /min cmd /c "cd /d "%BACKEND_DIR%" && "%PY%" -u -m uvicorn main:app --host 127.0.0.1 --port %BACKEND_PORT%"
)

rem ---- 3) Frontend (3001) ----
call :check_port %FRONT_PORT%
if "!USED!"=="1" (
    echo [3/3] Frontend already running on %FRONT_PORT%.
) else (
    echo [3/3] Starting Frontend vite on %FRONT_PORT%...
    start "YunBiJi-Frontend" /min cmd /c "cd /d "%FRONT_DIR%" && npm run dev -- --port %FRONT_PORT% --host 127.0.0.1"
)

rem ---- 4) Wait for backend readiness ----
echo.
echo Waiting for backend /health/ready ...
set /a TRIES=0
:wait_ready
set /a TRIES+=1
"%CURL%" -s -m 3 "http://127.0.0.1:%BACKEND_PORT%/health/ready" >nul 2>&1
if not errorlevel 1 goto :ready
if !TRIES! lss 60 (
    "%PING%" -n 3 127.0.0.1 >nul
    goto :wait_ready
)
echo   [WARN] Backend not ready after ~3min. Check the YunBiJi-Backend window.
goto :open_browser

:ready
echo   Backend is ready -- MySQL / Redis / vector store all OK.

:open_browser
call :check_port %FRONT_PORT%
if "!USED!"=="1" (
    echo.
    echo Frontend : http://localhost:%FRONT_PORT%
    echo API docs : http://127.0.0.1:%BACKEND_PORT%/docs
    start "" http://localhost:%FRONT_PORT%
) else (
    echo   [WARN] Frontend port %FRONT_PORT% is not listening yet -- vite may still be booting.
)
exit /b 0

rem ------------------------------------------------------------
rem check_port <port>  ->  sets USED=1 if something is LISTENING
rem ------------------------------------------------------------
:check_port
set "USED="
"%NETSTAT%" -ano | "%FINDSTR%" ":%~1 " | "%FINDSTR%" /i "LISTENING" >nul 2>&1
if not errorlevel 1 set "USED=1"
exit /b 0
