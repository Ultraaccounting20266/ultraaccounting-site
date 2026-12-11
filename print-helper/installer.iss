; UltraAccounting Print Helper - Inno Setup script (1.4: spooler RAW, tray, autostart)
; Built by .github/workflows/print-helper.yml:  ISCC /DAppVer=x.y.z installer.iss
; Needs Inno Setup 6.3+ (x86compatible). The exe is a 32-bit (x86) PyInstaller build.

#ifndef AppVer
  #define AppVer "1.4.0"
#endif

[Setup]
AppId={{CBF8F1EE-AD56-4890-922E-0138DA0E88A8}
AppName=UltraAccounting Print Helper
AppVersion={#AppVer}
AppVerName=UltraAccounting Print Helper {#AppVer}
AppPublisher=UltraAccounting
AppPublisherURL=https://ultraaccounting-software.onrender.com/
AppSupportURL=https://ultraaccounting-software.onrender.com/passbook/
DefaultDirName={localappdata}\Programs\UltraPrintHelper
DefaultGroupName=UltraAccounting Print Helper
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
; keep the old file name: the Passbook page downloads .../print-helper-v1.0/UltraPrintHelper-Setup.exe
OutputDir=dist
OutputBaseFilename=UltraPrintHelper-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=UltraAccounting Print Helper
UninstallDisplayIcon={app}\UltraPrintHelper.exe
; 32-bit exe, per-user install: runs on 32-bit and 64-bit Windows 10/11
ArchitecturesAllowed=x86compatible
CloseApplications=no

[Tasks]
Name: "autostart"; Description: "Start Print Helper automatically when Windows starts (recommended)"; GroupDescription: "Startup:"

[Files]
Source: "dist\UltraPrintHelper.exe"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; 1.0 - 1.3 used a Startup-folder shortcut; 1.4 uses the HKCU Run key instead
Type: files; Name: "{userstartup}\UltraAccounting Print Helper.lnk"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "UltraPrintHelper"; ValueData: """{app}\UltraPrintHelper.exe"" --autostart"; Flags: uninsdeletevalue; Tasks: autostart

[Icons]
Name: "{group}\UltraAccounting Print Helper"; Filename: "{app}\UltraPrintHelper.exe"
Name: "{group}\Uninstall UltraAccounting Print Helper"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\UltraPrintHelper.exe"; Parameters: "--autostart"; Description: "Start UltraAccounting Print Helper now"; Flags: nowait postinstall
Filename: "https://download-center.epson.com/softwares/?device_id=PLQ-20&os=WIN1164&language=en"; Description: "Open Epson PLQ-20 driver download page (needed once, so Windows lists the printer)"; Flags: shellexec postinstall unchecked nowait skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM UltraPrintHelper.exe"; Flags: runhidden; RunOnceId: "StopHelper"

[UninstallDelete]
Type: filesandordirs; Name: "{userappdata}\UltraPrintHelper"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { stop a running helper (any version) so the exe can be replaced }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM UltraPrintHelper.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { upgrade with "autostart" unticked: remove a Run value left by an earlier install }
  if (CurStep = ssPostInstall) and (not WizardIsTaskSelected('autostart')) then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'UltraPrintHelper');
end;
