; Inno Setup script for Summit Form Converter.
; Build (after PyInstaller):  iscc /DAppVersion=1.0.0 packaging\windows\summit.iss
; Output: dist\SummitFormConverter-<version>-setup.exe
;
; Per-user install by default (no admin needed); "Install for all users" is
; offered when run elevated. Content packs are NOT included (separate licence).

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "Summit Form Converter"
#define AppExe "SummitFormConverter.exe"
#define SourceRoot "..\.."

[Setup]
; Fixed AppId: keeps upgrades and uninstall working across versions. Never change it.
AppId={{8C3F2A51-6B7E-4D2C-9A1F-5E0B7C4D2A93}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Constantine Luke Matthew Bubar
AppCopyright=Copyright (C) 2026 Constantine Luke Matthew Bubar
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\Summit Form Converter
DefaultGroupName=Summit Form Converter
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
LicenseFile={#SourceRoot}\LICENSE
SetupIconFile={#SourceRoot}\packaging\summit-form-converter.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#SourceRoot}\dist
OutputBaseFilename=SummitFormConverter-{#AppVersion}-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "openwith"; Description: "Add ""Open with Summit Form Converter"" for PDF and CSV files"; GroupDescription: "File types:"

[Files]
Source: "{#SourceRoot}\dist\SummitFormConverter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceRoot}\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "{#SourceRoot}\NOTICE"; DestDir: "{app}"; DestName: "NOTICE.txt"; Flags: ignoreversion

; No recursive InstallDelete/UninstallDelete: Inno tracks each installed file.
; Unknown user files are never swept up during an update or uninstall.

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; "Open with" entries only; Summit never takes over the default PDF viewer.
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#AppName}"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\SupportedTypes"; ValueType: string; ValueName: ".pdf"; ValueData: ""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\SupportedTypes"; ValueType: string; ValueName: ".csv"; ValueData: ""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\Applications\{#AppExe}\SupportedTypes"; ValueType: string; ValueName: ".summitfc"; ValueData: ""; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.pdf\OpenWithProgids"; ValueType: string; ValueName: "SummitFormConverter.Document"; ValueData: ""; Flags: uninsdeletevalue; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\.csv\OpenWithProgids"; ValueType: string; ValueName: "SummitFormConverter.Document"; ValueData: ""; Flags: uninsdeletevalue; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Document"; ValueType: string; ValueData: "Summit Form Converter document"; Flags: uninsdeletekey; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Document\DefaultIcon"; ValueType: string; ValueData: "{app}\{#AppExe},0"; Tasks: openwith
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Document\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
; .summitfc projects belong to Summit, so it is their default program.
Root: HKA; Subkey: "Software\Classes\.summitfc"; ValueType: string; ValueData: "SummitFormConverter.Project"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Project"; ValueType: string; ValueData: "Summit project"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Project\DefaultIcon"; ValueType: string; ValueData: "{app}\{#AppExe},0"
Root: HKA; Subkey: "Software\Classes\SummitFormConverter.Project\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

; User projects, settings and installed packs in %LOCALAPPDATA% are not removed.
; Inno's normal uninstall log removes only files installed by this installer.
