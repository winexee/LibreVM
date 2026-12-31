; Inno Setup 6 Installer Script for LibreVM (Windows x64)
; Build with: iscc /DMyAppVersion=1.0.0 packaging\windows\librevm.iss

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

#define MyAppName "LibreVM"
#define MyAppPublisher "LibreVM Developers"
#define MyAppURL "https://github.com/winexee/LibreVM"

[Setup]
AppId={{8E9A7B2C-6F41-4D83-9A5D-1B6E2C4F9012}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir=..\..\dist
OutputBaseFilename=LibreVM-{#MyAppVersion}-windows-x64-setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayName={#MyAppName} {#MyAppVersion}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Rust core binary and Windows launcher
Source: "..\..\target\release\librevm-core.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "librevm.cmd"; DestDir: "{app}"; Flags: ignoreversion

; Python GTK4/Libadwaita GUI modules and icon
Source: "..\..\usr\share\librevm\__init__.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm_gui.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm_state.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm.svg"; DestDir: "{app}\share\librevm"; Flags: ignoreversion

; Compiled gettext localization catalogs
Source: "..\..\build\windows\locale\en\LC_MESSAGES\librevm.mo"; DestDir: "{app}\share\locale\en\LC_MESSAGES"; Flags: ignoreversion
Source: "..\..\build\windows\locale\tr\LC_MESSAGES\librevm.mo"; DestDir: "{app}\share\locale\tr\LC_MESSAGES"; Flags: ignoreversion

; Documentation and license
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\README.tr.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\librevm.cmd"; Parameters: "--gui"; WorkingDir: "{app}"
Name: "{group}\{#MyAppName} CLI"; Filename: "{sys}\cmd.exe"; Parameters: "/k """"{app}\librevm.cmd"" --help"""; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\librevm.cmd"; Parameters: "--gui"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\librevm.cmd"; Parameters: "--gui"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent unchecked
