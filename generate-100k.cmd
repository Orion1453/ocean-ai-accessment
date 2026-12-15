@echo off
setlocal
cd /d "%~dp0"

set "VENV=%~dp0back-end\.venv"
set "PY=%VENV%\Scripts\python.exe"

if not exist "%PY%" (
  py -3 -m venv "%VENV%" >nul 2>nul
  if errorlevel 1 (
    python -m venv "%VENV%" || goto :fail
  )
)

"%PY%" -c "import flask, waitress, tzdata" >nul 2>nul
if errorlevel 1 (
  "%PY%" -m pip install -r "%~dp0back-end\requirements.txt" || goto :fail
)

"%PY%" "%~dp0back-end\generate_100k.py" %*
exit /b %errorlevel%

:fail
echo Failed to prepare the backend virtual environment. See README.md.
exit /b 1
