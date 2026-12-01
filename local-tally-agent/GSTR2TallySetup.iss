; One installer: GSTR2Tally Desktop (WebView2 shell) + the local Tally Connector. No secrets are packaged.
#define MyAppName "GSTR2Tally"
#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif
#ifndef OutputName
  #define OutputName "GSTR2TallySetup"
#endif
#define DesktopExe "GSTR2Tally.exe"
#define ConnectorExe "GSTR2TallyConnector.exe"

[Setup]
AppId={{5D0F6A52-3C1B-4E7B-9B6E-2A7C61E8D9A4}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Sai Infosys
DefaultDirName={autopf}\GSTR2Tally
DefaultGroupName=GSTR2Tally
DisableProgramGroupPage=yes
DisableWelcomePage=yes
DisableReadyPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename={#OutputName}
Compression=lzma
SolidCompression=yes
UninstallDisplayIcon={app}\{#DesktopExe}
UninstallDisplayName={#MyAppName}
CloseApplications=yes

[Files]
Source: "prereq\MicrosoftEdgeWebview2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "dist\GSTR2Tally\*"; DestDir: "{app}"; Excludes: "ui,ui\*,Connector,Connector\*,release.json"; Flags: recursesubdirs ignoreversion
Source: "dist\GSTR2TallyConnector\*"; DestDir: "{app}\Connector"; Flags: recursesubdirs ignoreversion
Source: "release.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "release.json"; DestDir: "{app}\Connector"; Flags: ignoreversion
Source: "desktop-ui\*"; DestDir: "{app}\ui"; Flags: recursesubdirs ignoreversion

[Registry]
; Lets the website's Start Connector button start an installed but stopped Connector. The link carries no data: the
; command line takes no argument from it, and the named mutex keeps one instance.
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector"; ValueType: string; ValueData: "URL:GSTR2Tally Connector"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector\shell\open\command"; ValueType: string; ValueData: """{app}\Connector\{#ConnectorExe}"""

[Icons]
Name: "{autodesktop}\GSTR2Tally"; Filename: "{app}\{#DesktopExe}"
Name: "{autoprograms}\GSTR2Tally\GSTR2Tally"; Filename: "{app}\{#DesktopExe}"
Name: "{autoprograms}\GSTR2Tally\Uninstall GSTR2Tally"; Filename: "{uninstallexe}"
; Connector auto-starts for every Windows user at sign-in (single instance by named mutex).
Name: "{commonstartup}\GSTR2Tally Desktop Connector"; Filename: "{app}\Connector\{#ConnectorExe}"

[Run]
Filename: "{app}\Connector\{#ConnectorExe}"; Flags: nowait runasoriginaluser
Filename: "{app}\{#DesktopExe}"; Description: "Launch GSTR2Tally"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
var
  RemoveUserData: Boolean;

{ Stops only the process whose executable path is exactly this installation's file; never another installation's Connector. }
procedure StopOwnProcess(ProcName, ExePath: String);
var
  Rc: Integer;
  Q: String;
begin
  Q := '$p=''' + ExePath + '''; Get-CimInstance Win32_Process -Filter "Name=''' + ProcName + '''" | Where-Object { $_.ExecutablePath -eq $p } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), '-NoProfile -NonInteractive -WindowStyle Hidden -Command "' + Q + '"', '', SW_HIDE, ewWaitUntilTerminated, Rc);
end;

procedure StopApps();
begin
  StopOwnProcess('{#DesktopExe}', ExpandConstant('{app}\{#DesktopExe}'));
  StopOwnProcess('{#ConnectorExe}', ExpandConstant('{app}\Connector\{#ConnectorExe}'));
end;

function WebView2Installed(): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(HKLM32, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V)
         or RegQueryStringValue(HKLM64, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V)
         or RegQueryStringValue(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', V);
  Result := Result and (V <> '') and (V <> '0.0.0.0');
end;

procedure InstallWebView2();
var
  Rc: Integer;
begin
  if WebView2Installed() then Exit;
  { Microsoft's signed Evergreen bootstrapper (internet needed once); silent; this setup is already elevated. }
  if (not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Rc)) or (not WebView2Installed()) then
  begin
    MsgBox('GSTR2Tally could not install the Microsoft WebView2 runtime it needs (an internet connection is required).' + #13#10 +
           'Connect to the internet and run GSTR2Tally Setup again.', mbError, MB_OK);
    RaiseException('WebView2 prerequisite failed');
  end;
end;

procedure InitializeWizard();
begin
  WizardForm.Caption := 'GSTR2Tally Setup';
  WizardForm.SelectDirLabel.Caption := 'Install GSTR2Tally on your computer.';
  WizardForm.SelectDirBrowseLabel.Caption := 'Installation Location: click Install to continue, or Browse to choose another folder.';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpSelectDir then WizardForm.NextButton.Caption := 'Install';
  if CurPageID = wpInstalling then WizardForm.StatusLabel.Caption := 'Installing GSTR2Tally, please wait...';
  if CurPageID = wpFinished then WizardForm.FinishedHeadingLabel.Caption := 'GSTR2Tally Installed Successfully';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then StopApps();
  if CurStep = ssPostInstall then InstallWebView2();
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  StopApps();
  RemoveUserData := (not UninstallSilent) and
    (MsgBox('Also remove saved GSTR2Tally data (sign-in cache; Connector pairing is shared and kept)?' + #13#10 +
            'Choose No to keep it for a reinstall.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and RemoveUserData then
  begin
    DelTree(ExpandConstant('{localappdata}\GSTR2Tally'), True, True, True);
  end;
end;
