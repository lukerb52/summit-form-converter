@echo off
rem Build the Linux portable installer from Windows (runs inside WSL).
rem Options: --skip-tests, --overwrite
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 packaging\build.py linux %*
exit /b %ERRORLEVEL%
:use_python
python packaging\build.py linux %*
exit /b %ERRORLEVEL%
