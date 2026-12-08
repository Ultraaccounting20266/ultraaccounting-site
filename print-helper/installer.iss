; UltraAccounting Print Helper - Inno Setup script
; Built by .github/workflows/print-helper.yml (ISCC /DAppVer=x.y.z)

#ifndef AppVer
  #define AppVer "1.0.0"
#endif

[Setup]
AppId={{CBF8F1EE-AD56-4890-922E-0138DA0E88A8}
AppName=UltraAccounting Print Helper
AppVersion={#AppVer}
AppPublisher=UltraAccounting
AppPublisherURL=https://ultraaccounting-software.onrender.com/
AppSupportURL=https://ultraaccounting-software.onrender.com/passbook/
DefaultDirName={localappdata}\Programs\UltraPrintHelper
DefaultGroupName=UltraAccounting Print Helper
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=UltraPrintHelper-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=UltraAccounting Print Helper
UninstallDisplayIcon={app}\UltraPrintHelper.exe
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no

[Files]
Source: "dist\UltraPrintHelper.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userstartup}\UltraAccounting Print Helper"; Filename: "{app}\UltraPrintHelper.exe"
Name: "{group}\UltraAccounting Print Helper"; Filename: "{app}\UltraPrintHelper.exe"
Name: "{group}\Uninstall UltraAccounting Print Helper"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\UltraPrintHelper.exe"; Description: "Start UltraAccounting Print Helper now"; Flags: nowait postinstall
Filename: "https://download-center.epson.com/softwares/?device_id=PLQ-20&os=WIN1164&language=en"; Description: "Open Epson PLQ-20 driver download page (optional, only for Browser Print)"; Flags: shellexec postinstall unchecked nowait skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM UltraPrintHelper.exe"; Flags: runhidden; RunOnceId: "StopHelper"

[UninstallDelete]
Type: filesandordirs; Name: "{userappdata}\UltraPrintHelper"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM UltraPrintHelper.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := '';
end;
