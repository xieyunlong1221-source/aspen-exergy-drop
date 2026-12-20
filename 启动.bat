@echo off
setlocal
cd /d "%~dp0"
set "PY="
set "PY_ARGS="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY (
  for %%V in (313 312 311) do (
    if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
    if not defined PY if exist "C:\Program Files\Python%%V\python.exe" set "PY=C:\Program Files\Python%%V\python.exe"
    if not defined PY if exist "C:\Python%%V\python.exe" set "PY=C:\Python%%V\python.exe"
  )
)
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY ( where py >nul 2>nul && (set "PY=py" & set "PY_ARGS=-3") )
if not defined PY (
  echo.
  echo [!] Python 3.11-3.13 not found. Please install from https://www.python.org/downloads/
  echo     and tick "Add python.exe to PATH", then run this file again.
  echo.
  pause
  exit /b 1
)
"%PY%" %PY_ARGS% "%~dp0app\bootstrap.py"
if errorlevel 1 pause
