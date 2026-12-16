@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PY=.venv-win\Scripts\python.exe"
if not exist "%PY%" (
  echo Сначала запустите 1-install.bat
  pause
  exit /b 1
)
"%PY%" protect.py 
if errorlevel 1 goto done
"%PY%" -u panel.py
:done
pause
