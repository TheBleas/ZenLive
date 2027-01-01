; ZenLive Windows Installer Script (Inno Setup 6)
; release_build\dist\ZenLive\ZenLive.exe and release_build\streamlink\ must be prepared before compiling.

#define MyAppName "ZenLive"
#define MyAppVersion "1.0.5"
#define MyAppPublisher "ZenLive"
#define MyAppExeName "ZenLive.exe"
; Same object as the "Local\" mutex created in main.py
#define MyAppMutex "ZenLive_SingleInstance_Mutex"

[Setup]
AppId={{7D5E8B3A-4C91-4E2A-9B7F-3A61E2C49D10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoDescription={#MyAppName} Setup
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\release
OutputBaseFilename=ZenLive_Setup
LicenseFile=..\LICENSE
SetupIconFile=..\assets\zenlive.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
#ifdef SignCommand
SignTool=zenlive_sign
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\release_build\dist\ZenLive\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\release_build\streamlink\*"; DestDir: "{app}\streamlink"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\.env.example"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExeName}"; Flags: nowait runasoriginaluser; Check: IsInAppUpdate

[Code]
{ core/updater.py passes /RELAUNCH=1 when ZenLive updates itself. }
function IsInAppUpdate: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

{ ZenLive starts Setup and then closes, so wait for it before touching its files. }
function InitializeSetup: Boolean;
var
  Waited: Integer;
begin
  Waited := 0;
  if ExpandConstant('{param:RELAUNCH|0}') = '1' then
    while CheckForMutexes('{#MyAppMutex}') and (Waited < 30000) do
    begin
      Sleep(250);
      Waited := Waited + 250;
    end;
  Result := True;
end;
