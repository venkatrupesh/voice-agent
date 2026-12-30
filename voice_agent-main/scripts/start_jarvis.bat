@echo off
title Jarvis Voice Agent
cd /d "%~dp0.."

REM Check if port 8000 is already listening; if not, start the server in a minimized window.
netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
    start "Jarvis Server" /min cmd /c ".venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000"
    REM Wait briefly for the server to come up
    timeout /t 4 /nobreak >nul
)

REM Open as a clean desktop app window in Edge or Chrome, or fall back to default browser.
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" --app=http://127.0.0.1:8000
    exit /b 0
)
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --app=http://127.0.0.1:8000
    exit /b 0
)
start "" http://127.0.0.1:8000
