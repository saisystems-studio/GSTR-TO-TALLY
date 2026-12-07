#define MyAppName "GSTR2Tally Connector"
#ifndef OutputName
  #define OutputName "GSTR2Tally_Connector_Setup"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppPublisher "Sai Infosys"
#define MyAppExeName "GSTR2TallyConnector.exe"
#define UninstallKey "Software\Microsoft\Windows\CurrentVersion\Uninstall\{A34F75D7-9B47-4C85-A293-2DD3B9F47D6F}_is1"

[Setup]
AppId={{A34F75D7-9B47-4C85-A293-2DD3B9F47D6F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; First installation: this folder is offered and the user may Browse elsewhere. Upgrade/repair: the folder already in use.
DefaultDirName={autopf}\Sai Infosys\GSTR2Tally Connector
DefaultGroupName=GSTR2Tally Connector
UsePreviousAppDir=yes
DisableWelcomePage=yes
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename={#OutputName}
VersionInfoVersion={#MyAppVersion}
AllowCancelDuringInstall=no
SetupMutex=GSTR2TallyConnectorSetup
PrivilegesRequiredOverridesAllowed=commandline
Compression=lzma
SolidCompression=yes
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}

[Files]
Source: "dist\GSTR2TallyConnector\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "release.json"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
; Selected installation path, removed on uninstall.
Root: HKLM; Subkey: "Software\GSTR2TallyConnector"; ValueType: string; ValueName: "InstallPath"; ValueData: "{app}"; Flags: uninsdeletekey
; Lets the website's Start Connector button start an installed but stopped Connector. The link carries no data: the
; command line takes no argument from it, and the named mutex keeps one instance.
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector"; ValueType: string; ValueData: "URL:GSTR2Tally Connector"; Flags: uninsdeletekey
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKLM; Subkey: "Software\Classes\gstr2tally-connector\shell\open\command"; ValueType: string; ValueData: """{app}\{#MyAppExeName}"""

[Icons]
; Auto-start for EVERY Windows user at sign-in. An admin install (possibly by a different administrator account than
; the person who uses the PC) must not write the per-user HKCU Run key, which would land in the admin's profile.
; The Connector's named mutex keeps it to one instance per user session.
Name: "{commonstartup}\GSTR2Tally Connector"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\GSTR2Tally Connector"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\GSTR2Tally Connector"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\Uninstall GSTR2Tally Connector"; Filename: "{uninstallexe}"

; Start immediately after the one normal installation. The executable is
; windowless and also starts automatically at each subsequent Windows sign-in.
[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Start GSTR2Tally Connector"; Flags: nowait runasoriginaluser

[Code]
var
  RemoveUserData: Boolean;

{ Folder and version of the installed Connector; '' when it is not installed (or its program file is gone). }
function InstalledValue(Name: String): String;
var
  Dir: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM64, '{#UninstallKey}', 'InstallLocation', Dir) and FileExists(AddBackslash(Dir) + '{#MyAppExeName}') then
    if not RegQueryStringValue(HKLM64, '{#UninstallKey}', Name, Result) then Result := '';
end;

procedure StopConnector();
var
  Rc, I: Integer;
  Q: String;
begin
  { 1) Exact-path match first. 2) Then a fallback by image name: for elevated / other-session processes ExecutablePath reads
    back empty, which left the executable locked and made the upgrade fail. The installer is elevated, so taskkill can end
    them; a machine install has one Connector. }
  Q := '$p=''' + ExpandConstant('{app}\{#MyAppExeName}') + '''; Get-CimInstance Win32_Process -Filter "Name=''{#MyAppExeName}''" | Where-Object { $_.ExecutablePath -eq $p } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), '-NoProfile -NonInteractive -WindowStyle Hidden -Command "' + Q + '"', '', SW_HIDE, ewWaitUntilTerminated, Rc);
  for I := 1 to 10 do
  begin
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /T /IM {#MyAppExeName}', '', SW_HIDE, ewWaitUntilTerminated, Rc);
    { taskkill exit 128 = no such process: nothing is holding the file any more. }
    if Rc = 128 then Break;
    Sleep(500);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  { Stop before any file is copied so the replace never hits a locked executable. }
  StopConnector();
  Result := '';
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  { Upgrade/repair has no folder to ask for and starts by itself. }
  if (CurPageID = wpReady) and (InstalledValue('DisplayVersion') <> '') then WizardForm.NextButton.OnClick(WizardForm.NextButton);
  if CurPageID = wpFinished then
  begin
    WizardForm.FinishedHeadingLabel.Caption := 'GSTR2Tally Connector installed successfully';
    WizardForm.FinishedLabel.Caption := 'The connector has been started and will start automatically at each sign-in.';
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { Stop a running (e.g. repair/upgrade) instance so files can be replaced. }
  if CurStep = ssInstall then StopConnector();
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  StopConnector();
  { Pairing credentials/config live in %LOCALAPPDATA%\GSTR2TallyConnector and
    are kept unless the user explicitly agrees to remove them. }
  RemoveUserData := (not UninstallSilent) and
    (MsgBox('Also remove your saved GSTR2Tally configuration and pairing credentials?' + #13#10 +
            'Choose No to keep them for a future reinstall.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and RemoveUserData then
    DelTree(ExpandConstant('{localappdata}\GSTR2TallyConnector'), True, True, True);
end;

function InitializeSetup(): Boolean;
var
  Version: String;
  Installed, Mine: Int64;
begin
  { Same AppId: running the installer again upgrades or repairs in place (files replaced, %LOCALAPPDATA% pairing state untouched). }
  Result := True;
  Version := InstalledValue('DisplayVersion');
  if (Version = '') or not StrToVersion(Version, Installed) or not StrToVersion('{#MyAppVersion}', Mine) then Exit;
  if ComparePackedVersion(Installed, Mine) > 0 then
  begin
    SuppressibleMsgBox('A newer GSTR2Tally Connector (' + Version + ') is already installed. Nothing was changed.', mbInformation, MB_OK, IDOK);
    Result := False;
  end
  else if ComparePackedVersion(Installed, Mine) = 0 then
    Result := SuppressibleMsgBox('GSTR2Tally Connector ' + Version + ' is already installed.' + #13#10#13#10 +
      'Do you want to repair it? Your pairing is kept.', mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { An installed Connector is upgraded where it is: another folder would leave a second copy behind. }
  Result := (PageID = wpSelectDir) and (InstalledValue('DisplayVersion') <> '');
end;
