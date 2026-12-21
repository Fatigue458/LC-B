; LegendaryCard-Bridge.iss - Inno Setup script for LegendaryCard-Bridge-Setup.exe (the download for other people).
; Build: run "Build installer.bat" next to this file (it rebuilds nothing else: build LegendaryCard-Bridge.exe first with
; "..\Build LegendaryCard-Bridge.exe.bat" after code changes).
;
; - Installs per user into %LOCALAPPDATA%\Programs\LegendaryCard - Bridge: no administrator rights, and the folder stays
;   writable, which the bridge needs (it keeps moza_bridge_config.json next to LegendaryCard-Bridge.exe).
; - Ships NO config: each person binds their own wheel and pedals on the Controls tab the first time.
; - Uninstall removes the program and shortcuts but keeps the person's moza_bridge_config.json, so a reinstall or
;   upgrade keeps their calibration.

#define AppName "LegendaryCard - Bridge"
#ifndef AppVersion
  #define AppVersion "1.6.4"
#endif
#define AppExe "LegendaryCard-Bridge.exe"

[Setup]
; fixed id: upgrades replace the same install (never change it)
AppId={{6C3F2A91-5B7E-4D2C-9E1A-8F4B3D2C7A15}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Laguna Seca VRChat world
AppComments=Drive the Laguna Seca VRChat world's cars with a racing wheel and pedals (VRChat OSC + force feedback)
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=LegendaryCard-Bridge-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\LegendaryCard-Bridge.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
CloseApplications=yes
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.txt"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autoprograms}\{#AppName} - read me"; Filename: "{app}\README.txt"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[InstallDelete]
; 1.4.0 renamed the app from "Moza Bridge": an upgrade over an old install removes the old exe and shortcuts
; (the install folder and moza_bridge_config.json stay, so the calibration is kept)
Type: files; Name: "{app}\MozaBridge.exe"
Type: files; Name: "{autoprograms}\Moza Bridge.lnk"
Type: files; Name: "{autoprograms}\Moza Bridge - read me.lnk"
Type: files; Name: "{autodesktop}\Moza Bridge.lnk"

[UninstallDelete]
; the bridge's own temp file (a half-written save); the config itself is kept on purpose
Type: files; Name: "{app}\moza_bridge_config.json.tmp"
