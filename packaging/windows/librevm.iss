; Inno Setup 6 Installer Script for LibreVM (Windows x64)
; Build with: iscc /DMyAppVersion=1.4.0 packaging\windows\librevm.iss

#ifndef MyAppVersion
  #define MyAppVersion "1.4.0"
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
WizardImageFile=wizard_logo_box.bmp
WizardSmallImageFile=wizard_small_logo.bmp
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
SetupIconFile=librevm-setup.ico
ChangesAssociations=yes
UninstallDisplayName={#MyAppName} {#MyAppVersion}
UninstallDisplayIcon={app}\librevm.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[CustomMessages]
english.RemoveUserDataPrompt=Do you also want to delete your LibreVM virtual machines, disk images, and saved settings?%n%nClick NO (recommended) to keep all virtual machines and settings.
turkish.RemoveUserDataPrompt=LibreVM sanal makinelerinizi, disk görüntülerinizi ve kayıtlı ayarlarınızı da silmek istiyor musunuz?%n%nTüm sanal makinelerinizi ve ayarlarınızı korumak için HAYIR (önerilen) seçeneğini tıklayın.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Rust core binary, windowless Windows GUI launcher, icon, and CLI launcher
Source: "..\..\target\release\librevm-core.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\target\release\librevm.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "librevm.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "librevm.cmd"; DestDir: "{app}"; Flags: ignoreversion

; Python GTK4/Libadwaita GUI modules and icon
Source: "..\..\usr\share\librevm\__init__.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm_gui.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm_state.py"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm.svg"; DestDir: "{app}\share\librevm"; Flags: ignoreversion
Source: "..\..\usr\share\librevm\librevm.png"; DestDir: "{app}\share\librevm"; Flags: ignoreversion

; Compiled gettext localization catalogs
Source: "..\..\build\windows\locale\en\LC_MESSAGES\librevm.mo"; DestDir: "{app}\share\locale\en\LC_MESSAGES"; Flags: ignoreversion
Source: "..\..\build\windows\locale\tr\LC_MESSAGES\librevm.mo"; DestDir: "{app}\share\locale\tr\LC_MESSAGES"; Flags: ignoreversion

; Self-contained MSYS2 UCRT64 Python + GTK4/Libadwaita + QEMU x86_64/UEFI runtime
Source: "..\..\build\windows\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs

; Documentation and license
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\README.tr.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\librevm.exe"; WorkingDir: "{app}"; IconFilename: "{app}\librevm.exe"
Name: "{group}\{#MyAppName} CLI"; Filename: "{sys}\cmd.exe"; Parameters: "/k """"{app}\librevm.cmd"" --help"""; WorkingDir: "{app}"; IconFilename: "{app}\librevm.ico"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\librevm.exe"; WorkingDir: "{app}"; IconFilename: "{app}\librevm.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\librevm.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent unchecked

[Code]
procedure SHChangeNotify(wEventId: LongInt; uFlags: Cardinal; dwItem1: LongInt; dwItem2: LongInt);
  external 'SHChangeNotify@shell32.dll stdcall';

const
  SHCNE_ASSOCCHANGED = $08000000;
  SHCNF_IDLIST = $0000;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, 0, 0);
  end;
end;

function HasGtk4Runtime(): Boolean;
begin
  Result :=
    FileExists(ExpandConstant('{app}\runtime\bin\python.exe')) or
    (FileExists('C:\msys64\ucrt64\bin\python.exe') and
     FileExists('C:\msys64\ucrt64\lib\girepository-1.0\Adw-1.typelib')) or
    (FileExists('C:\msys64\mingw64\bin\python.exe') and
     FileExists('C:\msys64\mingw64\lib\girepository-1.0\Adw-1.typelib'));
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and (not HasGtk4Runtime()) then
  begin
    WizardForm.FinishedLabel.Caption :=
      WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      'Note: GTK4/Libadwaita (PyGObject) was not detected in the installation ' +
      'bundle or under C:\msys64. CLI mode ("LibreVM CLI") works immediately. ' +
      'To launch the graphical UI, install MSYS2 (https://www.msys2.org/) and ' +
      'run in MSYS2 UCRT64:' + #13#10 +
      'pacman -S --needed mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita';
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  VmDataDir: string;
  SettingsDir: string;
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent()) then
  begin
    VmDataDir := ExpandConstant('{localappdata}\librevm');
    SettingsDir := ExpandConstant('{userappdata}\LibreVM');
    if DirExists(VmDataDir) or DirExists(SettingsDir) then
    begin
      if MsgBox(
        ExpandConstant('{cm:RemoveUserDataPrompt}'),
        mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2
      ) = IDYES then
      begin
        if DirExists(VmDataDir) then
          DelTree(VmDataDir, True, True, True);
        if DirExists(SettingsDir) then
          DelTree(SettingsDir, True, True, True);
      end;
    end;
  end;
end;
