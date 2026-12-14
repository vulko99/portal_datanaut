@echo off
REM DataNaut portal - start on this computer (Windows).
REM Double-click this file, or run start_local.bat in the VS Code terminal.
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
  echo Creating the Python environment ^(first time only^)...
  py -3 -m venv .venv 2>nul || python -m venv .venv
  if not exist .venv\Scripts\python.exe (
    echo.
    echo Python was not found. Install Python 3.12 from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during the installation. Then run this file again.
    pause
    exit /b 1
  )
)
call .venv\Scripts\activate.bat

echo Installing / updating packages...
python -m pip install -q --upgrade pip
pip install -q -r requirements.txt || (echo Package installation failed. & pause & exit /b 1)

if not exist .env (
  > .env echo DJANGO_DEBUG=1
  >> .env echo ADMIN_REQUIRE_2FA=0
  echo Created .env with local settings.
)

python manage.py migrate || (echo Database update failed. & pause & exit /b 1)
python manage.py setup_local || (pause & exit /b 1)

echo.
echo The portal opens in your browser. Keep this window open; close it to stop the portal.
start "" cmd /c "timeout /t 4 >nul & start http://127.0.0.1:8000/en/portal/login/"
python manage.py runserver 127.0.0.1:8000
pause
