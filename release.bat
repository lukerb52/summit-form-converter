@echo off
rem Make a GitHub release of the version in src\appinfo.py (maintainers only).
rem Checks, builds what dist\ lacks, shows what it will publish, asks, then tags,
rem pushes and runs "gh release create". Try --dry-run first; --help lists options.
rem On a second machine, "release.bat --append" adds its builds to the release.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" packaging\release.py %*
    exit /b %ERRORLEVEL%
)
where py >nul 2>nul
if errorlevel 1 goto use_python
py -3 packaging\release.py %*
exit /b %ERRORLEVEL%
:use_python
python packaging\release.py %*
exit /b %ERRORLEVEL%
