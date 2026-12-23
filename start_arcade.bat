
@echo off
setlocal

title ARCADE - Windows Launcher

set "ROOT=C:\Users\Administrator\Desktop\arcade"
set "BACKEND=%ROOT%\backend"
set "PYTHON=%BACKEND%\.venv_windows\Scripts\python.exe"
set "FRONTEND=%ROOT%\frontend"
set "MOUSE=%ROOT%\windows_detector\mouse_event_bridge.py"

echo ==========================================
echo          ARCADE WINDOWS STARTUP
echo ==========================================
echo.

if not exist "%PYTHON%" (
    echo ERROR: Windows Python environment not found.
    pause
    exit /b 1
)

if not exist "%BACKEND%\manage.py" (
    echo ERROR: Django manage.py not found.
    pause
    exit /b 1
)

if not exist "%MOUSE%" (
    echo ERROR: Mouse bridge not found.
    pause
    exit /b 1
)

if not exist "%FRONTEND%\node_modules" (
    echo ERROR: Frontend dependencies missing.
    pause
    exit /b 1
)

where pnpm >nul 2>&1
if errorlevel 1 (
    echo ERROR: pnpm is not available in PATH.
    pause
    exit /b 1
)

echo Starting Django backend...
start "ARCADE BACKEND" cmd /k "cd /d "%BACKEND%" && "%PYTHON%" manage.py runserver 0.0.0.0:8000"

timeout /t 3 /nobreak >nul

echo Starting Mouse Bridge...
start "ARCADE MOUSE BRIDGE" cmd /k "cd /d "%ROOT%\windows_detector" && "%PYTHON%" "%MOUSE%""

timeout /t 3 /nobreak >nul

echo Starting Game Engine...
start "ARCADE GAME ENGINE" cmd /k "cd /d "%BACKEND%" && "%PYTHON%" manage.py run_game"

timeout /t 3 /nobreak >nul

echo Starting React Frontend...
start "ARCADE FRONTEND" cmd /k "cd /d "%FRONTEND%" && pnpm run dev -- --host 0.0.0.0"

echo.
echo Startup commands have been issued.
echo.
echo Backend:     http://localhost:8000
echo Frontend:    http://localhost:5173
echo Mouse Bridge: http://localhost:8765/health
echo.
echo Check each service window for startup errors.
echo.
pause

endlocal
