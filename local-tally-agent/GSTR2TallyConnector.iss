#define MyAppName "GSTR2Tally Connector"
#ifndef OutputName
  #define OutputName "SaiInfosys-GSTR2Tally-Setup"
#endif
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppPublisher "GSTR2Tally"
#define MyAppExeName "GSTR2TallyConnector.exe"

[Setup]
AppId={{A34F75D7-9B47-4C85-A293-2DD3B9F47D6F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Default: C:\Program Files\GSTR2TallyConnector (user may Browse elsewhere).
DefaultDirName={autopf}\GSTR2TallyConnector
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
Name: "{autoprograms}\Uninstall GSTR2Tally Connector"; Filename: "{uninstallexe}"

; Start immediately after the one normal installation. The executable is
; windowless and also starts automatically at each subsequent Windows sign-in.
[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Start GSTR2Tally Connector"; Flags: nowait runasoriginaluser

[Code]
var
  RemoveUserData: Boolean;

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
begin
  { Same AppId: running the installer again upgrades in place (files replaced, %LOCALAPPDATA% pairing state untouched). }
  Result := True;
end;
