# Native Windows CI only: never uninstall or alter an existing user's installation.
[CmdletBinding()]
param(
    [string]$Installer = '',
    [string]$Python = '',
    [int]$TimeoutSeconds = 420
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($env:OS -ne 'Windows_NT' -or $env:GITHUB_ACTIONS -ne 'true' -or -not $env:RUNNER_TEMP) {
    throw 'Run only on an ephemeral Windows GitHub Actions runner.'
}
$Root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if (-not $Python) { $Python = Join-Path $Root 'build/win-venv/Scripts/python.exe' }
if (-not $Installer) {
    $setups = @(Get-ChildItem (Join-Path $Root 'dist/SummitFormConverter-*-setup.exe'))
    if ($setups.Count -ne 1) { throw 'Expected exactly one installer' }
    $Installer = $setups[0].FullName
}
$Installer = (Resolve-Path $Installer).Path
$Python = (Resolve-Path $Python).Path
$classes = 'HKCU:\Software\Classes'
$appKey = "$classes\Applications\SummitFormConverter.exe"
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8C3F2A51-6B7E-4D2C-9A1F-5E0B7C4D2A93}_is1'
foreach ($key in @($appKey, $uninstallKey, "$classes\SummitFormConverter.Document", "$classes\SummitFormConverter.Project", 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8C3F2A51-6B7E-4D2C-9A1F-5E0B7C4D2A93}_is1')) {
    if (Test-Path $key) { throw "Existing installation/association detected; refusing to touch $key" }
}

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function Read-Value([string]$Path, [string]$Name = '') {
    if (-not (Test-Path $Path)) { return $null }
    return (Get-Item $Path).GetValue($Name)
}
function Pdf-Defaults {
    # Read only: do not forge UserChoice hashes or write a PDF default.
    $values = [ordered]@{}
    foreach ($hive in @('HKCU:', 'HKLM:')) {
        $values[$hive] = Read-Value "$hive\Software\Classes\.pdf"
    }
    $choice = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice'
    $values['ProgId'] = Read-Value $choice 'ProgId'
    $values['Hash'] = Read-Value $choice 'Hash'
    return ($values | ConvertTo-Json -Compress)
}
function Run-Checked([string]$File, [string[]]$Arguments, [string]$Label) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -PassThru `
        -RedirectStandardOutput (Join-Path $logs "$Label.stdout.txt") `
        -RedirectStandardError (Join-Path $logs "$Label.stderr.txt")
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        throw "$Label timed out"
    }
    $process.WaitForExit()
    Assert-True ($process.ExitCode -eq 0) "$Label failed with exit code $($process.ExitCode); see validation logs"
}

$work = Join-Path $env:RUNNER_TEMP ('summit-installer-validation-' + [guid]::NewGuid().ToString('N'))
$logs = (New-Item -ItemType Directory -Path (Join-Path $work 'logs') -Force).FullName
$installDir = Join-Path $work 'Installed Summit'
$exe = Join-Path $installDir 'SummitFormConverter.exe'
$uninstaller = Join-Path $installDir 'unins000.exe'
$group = 'Summit CI ' + [guid]::NewGuid().ToString('N')
$shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) "$group\Summit Form Converter.lnk"
# A customRoot sentinel is deliberately outside {app}. No real QSettings or
# user preferences are written/deleted. This checks safe uninstall containment,
# not full migration/preservation of every existing user's settings.
$customRoot = (New-Item -ItemType Directory (Join-Path $work 'settings/customRoot') -Force).FullName
$sentinel = Join-Path $customRoot 'keep-user-data.txt'
$token = [guid]::NewGuid().ToString()
Set-Content $sentinel $token -Encoding utf8
$beforePdf = Pdf-Defaults
$oldQt = $env:QT_QPA_PLATFORM
$env:QT_QPA_PLATFORM = 'offscreen'
try {
    Run-Checked $Installer @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/CURRENTUSER', '/TASKS="openwith"', "/DIR=`"$installDir`"", "/GROUP=`"$group`"", "/LOG=`"$logs/install.log`"") 'install'
    foreach ($file in @($exe, $uninstaller, (Join-Path $installDir 'LICENSE.txt'), (Join-Path $installDir 'NOTICE.txt'), (Join-Path $installDir '_internal/LICENSE'), (Join-Path $installDir '_internal/NOTICE'), (Join-Path $installDir '_internal/TRADEMARKS.md'))) {
        Assert-True (Test-Path $file -PathType Leaf) "Missing installed file: $file"
    }
    Assert-True (Test-Path $shortcut) 'Start menu shortcut missing'
    $shell = New-Object -ComObject WScript.Shell
    Assert-True ($shell.CreateShortcut($shortcut).TargetPath -eq $exe) 'Shortcut targets wrong executable'
    $command = '"' + $exe + '" "%1"'
    Assert-True ((Read-Value "$appKey\shell\open\command") -eq $command) 'Application open command incorrect'
    Assert-True ((Read-Value "$classes\SummitFormConverter.Project\shell\open\command") -eq $command) 'Project open command incorrect'
    Assert-True ((Read-Value "$classes\.summitfc") -eq 'SummitFormConverter.Project') 'Project association missing'
    foreach ($extension in @('.pdf', '.csv')) {
        $key = Get-Item "$classes\$extension\OpenWithProgids"
        Assert-True ($key.GetValueNames() -contains 'SummitFormConverter.Document') "Open With association missing: $extension"
    }
    Assert-True ((Pdf-Defaults) -ceq $beforePdf) 'Installer changed existing PDF default'
    Assert-True (Test-Path $uninstallKey) 'Per-user uninstall registration missing'
    Run-Checked $exe @('--summit-selftest') 'installed-selftest'
    Run-Checked $Python @(('"' + (Join-Path $PSScriptRoot 'frozen_smoke.py') + '"'), ('"' + $exe + '"')) 'installed-frozen-smoke'
}
finally {
    try {
        if (Test-Path $uninstaller) {
            Run-Checked $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$logs/uninstall.log`"") 'uninstall'
            # Inno's uninstaller normally delegates to a temporary child; allow
            # its final cleanup to finish before asserting removal.
            $deadline = [DateTime]::UtcNow.AddSeconds(30)
            while ((Test-Path $exe) -and [DateTime]::UtcNow -lt $deadline) { Start-Sleep -Milliseconds 250 }
            Assert-True (-not (Test-Path $exe)) 'Uninstall left the application executable'
            Assert-True (-not (Test-Path $shortcut)) 'Uninstall left Start menu shortcut'
            Assert-True (-not (Test-Path $uninstallKey)) 'Uninstall left per-user registration'
            Assert-True (-not (Test-Path $appKey)) 'Uninstall left application Open With registration'
        }
        Assert-True ((Get-Content $sentinel -Raw).Trim() -eq $token) 'Uninstall removed/changed customRoot sentinel'
        Assert-True ((Pdf-Defaults) -ceq $beforePdf) 'Uninstall changed existing PDF default'
    }
    finally { $env:QT_QPA_PLATFORM = $oldQt }
}
Write-Host "Installed smoke checks and uninstall containment passed. Logs: $logs"
