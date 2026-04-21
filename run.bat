@echo off
REM One-click launcher for FleetMind on Windows.
REM Opens the backend and frontend in two new console windows on port 18080.

cd /d "%~dp0"

if not exist fleetmind.db (
    echo Seeding database...
    python seed_data.py
)

echo Starting FleetMind backend on http://localhost:18080 ...
start "FleetMind Backend" cmd /k python -m uvicorn backend:app --port 18080 --reload

REM Give uvicorn a few seconds to bind before Streamlit checks it.
timeout /t 4 /nobreak >nul

echo Starting FleetMind frontend on http://localhost:8501 ...
start "FleetMind Frontend" cmd /k "set FLEETMIND_API=http://localhost:18080 && streamlit run frontend.py"

echo.
echo Both servers launching in separate windows.
echo Backend:  http://localhost:18080/docs
echo Frontend: http://localhost:8501
echo.
echo Close those windows to stop the servers.
pause
