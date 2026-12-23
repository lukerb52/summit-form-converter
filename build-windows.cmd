@echo off
rem Build the Windows installer on Windows (delegates to build-installer.ps1).
rem Options: --skip-tests
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 packaging\build.py windows %*
exit /b %ERRORLEVEL%
:use_python
python packaging\build.py windows %*
exit /b %ERRORLEVEL%
