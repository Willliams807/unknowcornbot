@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title UnknowCornbot launcher

set "BOT_PORT=8000"
if not exist ".env" (
    echo .env was not found. Creating it from .env.example.
    copy /y ".env.example" ".env" >nul
    start "" notepad.exe ".env"
    echo Fill in your existing BotFather token, admin ID, and dashboard password, then run this file again.
    pause
    exit /b 1
)

for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"PORT=" ".env" 2^>nul') do set "BOT_PORT=%%B"
echo(%BOT_PORT%| findstr /r /c:"^[0-9][0-9]*$" >nul || set "BOT_PORT=8000"

if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>&1
    if errorlevel 1 (
        echo Python was not found. Install Python 3.10 or newer, then run this file again.
        pause
        exit /b 1
    )
    echo Creating the project virtual environment...
    py -3 -m venv .venv
    if errorlevel 1 goto setup_failed
)

".venv\Scripts\python.exe" -c "import dotenv, fastapi, telegram, uvicorn" >nul 2>&1
if errorlevel 1 (
    echo Installing project dependencies. This requires an internet connection.
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto setup_failed
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { $null = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2; exit 0 } catch { exit 1 }" >nul 2>&1
if errorlevel 1 (
    where ollama >nul 2>&1
    if not errorlevel 1 (
        echo Starting the installed Ollama service...
        start "Ollama service" /min ollama serve
        timeout /t 3 /nobreak >nul
    ) else (
        echo Ollama is not installed or not on PATH. Telegram clown features can still run; LLM replies need Ollama.
    )
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:%BOT_PORT%/healthz' -TimeoutSec 2; if ($r.status -eq 'ok') { exit 0 } } catch {}; exit 1" >nul 2>&1
if not errorlevel 1 (
    echo The bot dashboard is already running. Opening it without starting a second polling process.
    start "" "http://127.0.0.1:%BOT_PORT%/"
    echo To load code or prompt-file changes, close the existing bot window and run this launcher again.
    timeout /t 5
    exit /b 0
)

echo Starting Telegram bot and dashboard...
start "UnknowCornbot" /D "%~dp0" "%~dp0.venv\Scripts\python.exe" "%~dp0bot.py"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$u = 'http://127.0.0.1:%BOT_PORT%/healthz'; for ($i = 0; $i -lt 45; $i++) { try { $r = Invoke-RestMethod -Uri $u -TimeoutSec 1; if ($r.status -eq 'ok') { Start-Process 'http://127.0.0.1:%BOT_PORT%/'; exit 0 } } catch {}; Start-Sleep -Seconds 1 }; exit 1"
if errorlevel 1 (
    echo The dashboard did not become ready. Check the UnknowCornbot window and the .env settings.
    pause
    exit /b 1
)
echo The control panel is open. Keep the UnknowCornbot window running.
timeout /t 5
exit /b 0

:setup_failed
echo Setup failed. Check the message above, then run START_BOT.bat again.
pause
exit /b 1
