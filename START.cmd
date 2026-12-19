@echo off
setlocal
cd /d "%~dp0"
docker compose up -d --build --wait --wait-timeout 180
if errorlevel 1 (
  echo Start Docker Desktop and check ports 8000 and 9000. See docker compose logs.
  pause
  exit /b 1
)
start "" "http://127.0.0.1:8000/api/v1/docs"
echo API is ready. Run DEMO.cmd to show bookings, equipment and waitlist.
pause
