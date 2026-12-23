# Build the Windows installer for Summit Form Converter.
#
# Run in PowerShell from the summit_form_converter folder on Windows 10/11 x64:
#     powershell -ExecutionPolicy Bypass -File packaging\windows\build-installer.ps1
#
# Needs: Python 3.12 x64 (python.org or `winget install Python.Python.3.12`)
#        Inno Setup 6     (`winget install JRSoftware.InnoSetup`)
# Output: dist\SummitFormConverter-<version>-setup.exe
param(
    [string]$Python = "py",
    [switch]$SkipTests
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

function Invoke-Checked([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

$Version = (& $Python -3.12 -c "import sys; sys.path.insert(0, 'src'); import appinfo; print(appinfo.__version__)").Trim()
Write-Host "Building Summit Form Converter $Version"

# 1. Clean, isolated build environment (never the user's Python).
$Venv = Join-Path $Root "build\win-venv"
if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
Invoke-Checked $Python @("-3.12", "-m", "venv", $Venv)
$Py = Join-Path $Venv "Scripts\python.exe"
Invoke-Checked $Py @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $Py @("-m", "pip", "install", "-r", "requirements.txt", "opencv-python-headless", "pyinstaller==6.*")

# 2. Tests before packaging.
if (-not $SkipTests) {
    $env:QT_QPA_PLATFORM = "offscreen"
    Invoke-Checked $Py @("-m", "unittest", "discover", "-q")
    Remove-Item Env:QT_QPA_PLATFORM
}

# 3. Version resource from appinfo, then the app bundle.
Invoke-Checked $Py @("packaging\windows\make-version-info.py")
foreach ($dir in @("build\SummitFormConverter", "dist\SummitFormConverter")) {
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
}
Invoke-Checked $Py @("-m", "PyInstaller", "--noconfirm", "--clean", "packaging\windows\summit.spec")

# 4. Smoke-test the frozen app: imports, window, and the extraction worker.
Invoke-Checked $Py @("packaging\windows\frozen_smoke.py", "dist\SummitFormConverter\SummitFormConverter.exe")

# 5. Installer.
$Iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (-not $Iscc) {
    foreach ($candidate in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                             "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $candidate) { $Iscc = $candidate; break }
    }
}
if (-not $Iscc) { throw "Inno Setup 6 not found. Install it with: winget install JRSoftware.InnoSetup" }
Invoke-Checked $Iscc @("/Qp", "/DAppVersion=$Version", "packaging\windows\summit.iss")

$Setup = Join-Path $Root "dist\SummitFormConverter-$Version-setup.exe"
Get-FileHash -Algorithm SHA256 $Setup | Format-List
Write-Host "Installer: $Setup"
