@echo off
setlocal
cd /d "%~dp0"
if not exist "data\llm_system_prompt.txt" (
    echo The prompt file is created when the bot starts for the first time.
    echo Start the bot once, then run this file again.
    pause
    exit /b 1
)
start "Edit LLM system prompt" notepad.exe "%~dp0data\llm_system_prompt.txt"
exit /b 0
