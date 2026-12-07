; GSTR2Tally Desktop: one offline installer (application, local database engine, driver, Connector). No secrets are packaged.
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "GSTR2Tally Desktop"
#define DesktopExe "GSTR2TallyDesktop.exe"
#define BackendExe "GSTR2TallyBackend.exe"
#define ConnectorExe "GSTR2TallyDesktopConnector.exe"

[Setup]
AppId={{8C7B0F0E-52B5-4B0C-9E62-3F7C6D6C1B57}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Sai Infosys
VersionInfoVersion={#AppVersion}
VersionInfoDescription=GSTR2Tally Desktop Setup
DefaultDirName={autopf}\GSTR2Tally Desktop
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=yes
DisableDirPage=yes
DisableReadyPage=yes
UsePreviousAppDir=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=GSTR2Tally_Setup
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\Desktop\{#DesktopExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
SetupLogging=yes
SetupMutex=GSTR2TallyDesktopSetup
; A half-replaced program would not start: once the files are being installed, Setup runs to its end.
AllowCancelDuringInstall=no

[Files]
; Prerequisites stay inside Setup and are unpacked only on a PC that lacks one of them.
Source: "prereq\vc_redist.x64.exe"; Flags: dontcopy nocompression
Source: "prereq\msodbcsql.msi"; Flags: dontcopy nocompression
Source: "prereq\SQLEXPR_x64_ENU.exe"; Flags: dontcopy nocompression
Source: "stage\Backend\*"; DestDir: "{app}\Backend"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "stage\Desktop\*"; DestDir: "{app}\Desktop"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "stage\Connector\*"; DestDir: "{app}\Connector"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "stage\ui\*"; DestDir: "{app}\ui"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; Upgrade: program files of the previous version only (never data).
Type: filesandordirs; Name: "{app}\Backend\_internal"
Type: filesandordirs; Name: "{app}\Desktop\_internal"
Type: filesandordirs; Name: "{app}\Connector\_internal"
Type: filesandordirs; Name: "{app}\ui"

[Registry]
; 'Start Connector' in the local page. The link carries no data; a running window only comes to the front.
Root: HKLM; Subkey: "Software\Classes\gstr2tally-desktop-connector"; ValueType: string; ValueData: "URL:GSTR2Tally Desktop Connector"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Classes\gstr2tally-desktop-connector"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKLM; Subkey: "Software\Classes\gstr2tally-desktop-connector\shell\open\command"; ValueType: string; ValueData: """{app}\Desktop\{#DesktopExe}"""

[Icons]
Name: "{autodesktop}\GSTR2Tally Desktop"; Filename: "{app}\Desktop\{#DesktopExe}"
Name: "{autoprograms}\GSTR2Tally Desktop\GSTR2Tally Desktop"; Filename: "{app}\Desktop\{#DesktopExe}"
Name: "{autoprograms}\GSTR2Tally Desktop\Uninstall GSTR2Tally Desktop"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\Desktop\{#DesktopExe}"; Description: "Open GSTR2Tally Desktop"; Flags: nowait postinstall skipifsilent runasoriginaluser; Check: Succeeded

[UninstallRun]
Filename: "{app}\Backend\{#BackendExe}"; Parameters: "deprovision"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveService"

[Code]
var
  Failed: Boolean;
  RestartWanted: Boolean;

function Succeeded(): Boolean;
begin
  Result := not Failed;
end;

{ Ends only this installation's own processes, identified by their folder. }
procedure StopOwnProcesses(Dir: String);
var
  Rc: Integer;
begin
  StringChangeEx(Dir, '''', '''''', True);
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), '-NoProfile -NonInteractive -WindowStyle Hidden -Command "' +
    'Get-Process GSTR2TallyDesktop,GSTR2TallyDesktopConnector,GSTR2TallyBackend -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith(''' + Dir + '\'') } | Stop-Process -Force"',
    '', SW_HIDE, ewWaitUntilTerminated, Rc);
end;

{ True when the service is stopped or does not exist. }
function ServiceStopped(): Boolean;
var
  Rc: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\sc.exe'), 'query GSTR2TallyDesktopBackend', '', SW_HIDE, ewWaitUntilTerminated, Rc) and (Rc = 1060);
  if not Result then
    Result := Exec(ExpandConstant('{cmd}'), '/C sc.exe query GSTR2TallyDesktopBackend | find "STOPPED"', '', SW_HIDE, ewWaitUntilTerminated, Rc) and (Rc = 0);
end;

{ The service is asked to stop first: it pauses a running import safely. Then the window and the Connector are closed. }
procedure StopApp(Dir: String);
var
  Rc, I: Integer;
begin
  if not DirExists(Dir + '\Backend') then Exit;
  if not ServiceStopped() then
  begin
    Exec(ExpandConstant('{sys}\sc.exe'), 'stop GSTR2TallyDesktopBackend', '', SW_HIDE, ewWaitUntilTerminated, Rc);
    for I := 1 to 130 do
    begin
      if ServiceStopped() then Break;
      Sleep(1000);
    end;
  end;
  StopOwnProcesses(Dir);
end;

{ An older Setup must never replace a newer installation: that silently brings back old screens and old fixes. }
function InitializeSetup(): Boolean;
var
  Current: String;
  Installed, Mine: Int64;
begin
  Result := True;
  if RegQueryStringValue(HKLM64, 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{8C7B0F0E-52B5-4B0C-9E62-3F7C6D6C1B57}_is1', 'DisplayVersion', Current)
     and StrToVersion(Current, Installed) and StrToVersion('{#AppVersion}', Mine) and (ComparePackedVersion(Installed, Mine) > 0) then
  begin
    SuppressibleMsgBox('GSTR2Tally Desktop ' + Current + ' is installed, which is newer than this Setup ({#AppVersion}).' + #13#10#13#10 +
      'Nothing was changed.', mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

procedure InitializeWizard();
begin
  WizardForm.Caption := 'GSTR2Tally Desktop Setup';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { No question is left to ask: the installation starts by itself. }
  if CurPageID = wpReady then WizardForm.NextButton.OnClick(WizardForm.NextButton);
  if CurPageID = wpInstalling then
  begin
    WizardForm.PageNameLabel.Caption := 'Installing';
    WizardForm.PageDescriptionLabel.Caption := 'GSTR2Tally is installing. Please wait...';
  end;
  if (CurPageID = wpFinished) and Failed then
  begin
    WizardForm.FinishedHeadingLabel.Caption := 'GSTR2Tally is not ready yet';
    WizardForm.FinishedLabel.Caption := 'The installation could not be completed. Run GSTR2Tally Setup again after correcting the problem shown.';
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp(ExpandConstant('{app}'));
  Result := '';
end;

function RunProvision(ResultFile: String): Integer;
begin
  if not Exec(ExpandConstant('{app}\Backend\{#BackendExe}'), 'provision --prereq "' + ExpandConstant('{tmp}') + '" --result "' + ResultFile + '"',
              ExpandConstant('{app}\Backend'), SW_HIDE, ewWaitUntilTerminated, Result) then Result := 22;
end;

procedure Provision();
var
  Rc: Integer;
  ResultFile: String;
  Text: AnsiString;
begin
  ResultFile := ExpandConstant('{tmp}\provision-result.txt');
  WizardForm.StatusLabel.Caption := 'GSTR2Tally is installing. Please wait...';
  WizardForm.FilenameLabel.Caption := 'Preparing the local database. This can take several minutes.';
  WizardForm.ProgressGauge.Style := npbstMarquee;
  try
    Rc := RunProvision(ResultFile);
    if Rc = 30 then   { this PC lacks the database engine or its driver }
    begin
      ExtractTemporaryFile('vc_redist.x64.exe');
      ExtractTemporaryFile('msodbcsql.msi');
      ExtractTemporaryFile('SQLEXPR_x64_ENU.exe');
      Rc := RunProvision(ResultFile);
    end;
  finally
    WizardForm.ProgressGauge.Style := npbstNormal;
  end;
  Log(Format('Provision exit code %d', [Rc]));
  RestartWanted := Rc = 3010;
  Failed := (Rc <> 0) and (Rc <> 3010);
  if Failed then
  begin
    Text := '';
    LoadStringFromFile(ResultFile, Text);
    if Text = '' then Text := 'The installation could not be completed.';
    SuppressibleMsgBox(String(Text) + #13#10#13#10 + 'Details for support: ' + ExpandConstant('{commonappdata}\GSTR2TallyDesktop\logs\install.log'), mbError, MB_OK, IDOK);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then Provision();
end;

function NeedRestart(): Boolean;
begin
  Result := RestartWanted;
end;

{ A failed preparation is an error for unattended installations too. }
function GetCustomSetupExitCode(): Integer;
begin
  if Failed then Result := 20 else Result := 0;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  if not UninstallSilent then
    Result := MsgBox('GSTR2Tally Desktop will be removed from this PC.' + #13#10#13#10 +
      'Your data is kept: the local database, its backups, the licence information and the Connector pairing. They are used again when GSTR2Tally Desktop is reinstalled.' + #13#10#13#10 +
      'Continue?', mbConfirmation, MB_YESNO) = IDYES;
  if Result then StopApp(ExpandConstant('{app}'));
end;
