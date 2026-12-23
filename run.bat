@echo off
rem Start Summit Form Converter from a source checkout.
rem
rem   run.bat               normal start
rem   run.bat --first-run   show the first-start choice again (system libraries or venv)
rem   run.bat --debug       print startup/runtime decisions and keep this window open
rem   run.bat --help        list all options
rem
rem Options can be combined, e.g. run.bat --first-run --debug
setlocal
cd /d "%~dp0"

set "PYTHON="
set "SUMMIT_PAUSE="
for %%A in (%*) do (
  if /i "%%~A"=="--debug" (
    set "SUMMIT_DEBUG=1"
    set "PYTHONFAULTHANDLER=1"
    set "SUMMIT_PAUSE=1"
  )
)

if exist ".venv\Scripts\python.exe" (
  set "PYTHON=.venv\Scripts\python.exe"
) else if exist "venv\Scripts\python.exe" (
  set "PYTHON=venv\Scripts\python.exe"
) else (
  py -3 --version >nul 2>&1
  if not errorlevel 1 (
    set "PYTHON=py -3"
  ) else (
    python.exe --version >nul 2>&1
    if not errorlevel 1 set "PYTHON=python.exe"
  )
)
if not defined PYTHON (
  echo Summit could not find Python for Windows.
  echo For normal use, run SummitFormConverter-...-setup.exe instead. It already includes Python.
  echo.
  echo To run from source, install 64-bit Python for Windows from:
  echo https://www.python.org/downloads/windows/
  echo Enable "Add python.exe to PATH" during installation, then reopen this launcher.
  echo Under Wine, run the Python installer in the same Wine prefix.
  echo.
  choice /c YN /n /m "Open the official Python downloads page now? [Y/N] "
  if errorlevel 1 if not errorlevel 2 start "" "https://www.python.org/downloads/windows/"
  exit /b 1
)
if defined SUMMIT_DEBUG echo [run.bat] using %PYTHON%

%PYTHON% src\main.py %*
set "CODE=%errorlevel%"
if not "%CODE%"=="0" set "SUMMIT_PAUSE=1"
if defined SUMMIT_PAUSE pause
exit /b %CODE%
