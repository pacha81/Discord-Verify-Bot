@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PY=.venv-win\Scripts\python.exe"
if exist "%PY%" goto deps
for %%V in (12 11) do (
  py -3.%%V -V >nul 2>&1
  if not errorlevel 1 (
    py -3.%%V -m venv .venv-win
    if errorlevel 1 goto fail
    goto deps
  )
  for %%D in ("%LocalAppData%\Programs\Python\Python3%%V" "%ProgramFiles%\Python3%%V" "%SystemDrive%\Python3%%V") do (
    if exist "%%~D\python.exe" (
      "%%~D\python.exe" -m venv .venv-win
      if errorlevel 1 goto fail
      goto deps
    )
  )
)
python -c "import sys; sys.exit(sys.version_info[:2] not in [(3,11),(3,12)])" >nul 2>&1
if errorlevel 1 goto missing
python -m venv .venv-win
if errorlevel 1 goto fail
goto deps
:missing
echo Python 3.11/3.12 не найден. Диагностика:
where.exe python
py -0p
echo https://www.python.org/downloads/release/python-31210/
goto fail
:deps
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 goto fail
"%PY%" -c "import panel, bot, win32crypt, sqlcipher3, pyotp"
if errorlevel 1 goto fail
if not exist ".env" (
  copy /-Y ".env.example" ".env" >nul
  if errorlevel 1 goto fail
  echo Заполните настройки и сохраните файл .env
  notepad.exe ".env"
)
echo Установка завершена. Откройте 2-start.bat
pause
exit /b 0
:fail
echo Ошибка установки. Проверьте сообщения выше.
pause
exit /b 1
