@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
docker compose exec -T app python - < demo.py
if errorlevel 1 (
  echo Demo failed. Check the message above and run START.cmd first.
  pause
  exit /b 1
)
pause
