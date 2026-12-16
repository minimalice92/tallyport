; SPDX-License-Identifier: Apache-2.0
;
; Per-user installer (F16, F26, F30; D3). Build it with
;     python packaging/build.py installer
; which renders build/packaging/defines.iss from the branding module (rule 25) and
; passes it as /DDefinesFile=. Every name, GUID, mutex, credential target and file
; name below comes from those defines; none is written here.
;
; Rule 15: the Plaid API keys page hands the keys to credhelper.dll, which writes
; them straight to Credential Manager. They never go to a file, the registry, a
; command line, an environment variable or the install log: this script never calls
; Log() with them and never passes them to Exec.

#ifndef DefinesFile
  #error Build with packaging/build.py installer (it passes /DDefinesFile=...)
#endif
#include DefinesFile

[Setup]
AppId={#InstallerAppIdSetup}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoCompany={#AppPublisher}
VersionInfoDescription={#AppName} Setup
; Per user, no admin rights (F26): {autopf} is %LOCALAPPDATA%\Programs.
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppIdName}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=no
UsePreviousTasks=yes
UsedUserAreasWarning=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 22H2 (build 19045) or later.
MinVersion=10.0.19045
LicenseFile={#LicensePage}
SetupIconFile={#IconApp}
WizardSmallImageFile={#WizardSmall55},{#WizardSmall110}
WizardStyle=modern
UninstallDisplayIcon={app}\{#ExeTray}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBase}
Compression=lzma2
SolidCompression=yes
; The tray holds this mutex; Setup closes it with the quit switch first (see [Code]).
AppMutex={#MutexApp}
CloseApplications=no
RestartApplications=no
#ifdef UseSignTool
; Only when the release workflow has signing secrets (rule 25).
SignTool=signtool
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel2=This will install [name/ver] on your computer.%n%n{#AppName} keeps an encrypted copy of your bank data on this PC, kept current through Plaid. It only reads your data; it can never move money.%n%n{#NotAffiliated}

[CustomMessages]
TaskDesktop=Create a &desktop shortcut
TaskStartMenu=Add to the &Start menu (notifications need it)
TaskStartup=Start {#AppName} &when I sign in to Windows
TaskGroup=Options:
LaunchApp=Launch {#AppName}
RegisteringTask=Setting up the sync schedule...
KeysCaption=Plaid API keys
KeysDescription=Connect {#AppName} to your own free Plaid account.
KeysIntro={#AppName} talks to your bank through Plaid, using your own Plaid keys. The free Trial plan allows 10 bank connections, ever: removing one does not give a slot back. <a href="https://dashboard.plaid.com/signup">Sign up</a>, read <a href="https://support.plaid.com/hc/en-us/articles/39994173227159-What-is-the-Plaid-Trial-plan">about the Trial plan</a>, then copy your keys from the <a href="https://dashboard.plaid.com/developers/keys">Dashboard</a>.
KeysWarning=Never request Production access in the Plaid Dashboard: it permanently ends the free Trial.
KeysClientId=&Client ID:
KeysSecret=&Secret:
KeysEnvironment=These keys are for:
KeysEnvSandbox=Sandbox (test data only)
KeysEnvProduction=My real banks (Trial)
KeysSkip=S&kip: I'll enter the keys later in {#AppName}
KeysStored=Keys are already stored on this PC. Leave the fields empty to keep them.
KeysMissing=Enter both the client ID and the secret, or tick Skip.
KeysBadFormat=The client ID and secret are letters and digits only, with no spaces. Copy them again from the Plaid Dashboard.
KeysWriteFailed=Windows could not store the Plaid keys (error %1). Setup will continue; enter the keys in {#AppName} under Options, Advanced.
SyncRunning={#AppName} is syncing. Wait a minute for it to finish, then click Back and Next to try again.
UninstallCaption=Uninstall {#AppName}
UninstallIntro={#AppName} will be removed with its sync schedule and startup entry. Choose what else to delete. Leave everything unticked to pick up where you left off after a reinstall.
UninstallData=&Delete my synced data
UninstallDataNote=The encrypted database, logs and settings on this PC.
UninstallBackups=Delete my &backups
UninstallBackupsNote=The backup files in your backup folder.
UninstallSecrets=Delete my Plaid &keys and bank connection tokens
UninstallSecretsNote=Kept data can then be opened only by restoring a backup with its passphrase.
UninstallDisconnect=Dis&connect every bank at Plaid first
UninstallDisconnectNote=This does not give back Trial connection slots.
UninstallCleanupFailed=Some items could not be removed (error %1). Remove them in {#AppName} before uninstalling, or delete them by hand.

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktop}"; GroupDescription: "{cm:TaskGroup}"; Flags: unchecked
Name: "startmenu"; Description: "{cm:TaskStartMenu}"; GroupDescription: "{cm:TaskGroup}"
Name: "startwithwindows"; Description: "{cm:TaskStartup}"; GroupDescription: "{cm:TaskGroup}"

[Files]
Source: "{#BinDir}\{#ExeTray}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BinDir}\{#ExeWorker}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BinDir}\{#ExeCli}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion
; credhelper.dll in both bitnesses: Setup uses whichever loads in its own process.
; The dontcopy copies serve the installer's keys page; the {app} copies the uninstaller.
Source: "{#CredhelperX86}"; DestName: "credhelper-x86.dll"; Flags: dontcopy
Source: "{#CredhelperX64}"; DestName: "credhelper-x64.dll"; Flags: dontcopy
Source: "{#CredhelperX86}"; DestDir: "{app}"; DestName: "credhelper-x86.dll"; Flags: ignoreversion
Source: "{#CredhelperX64}"; DestDir: "{app}"; DestName: "credhelper-x64.dll"; Flags: ignoreversion

[Icons]
; The Start menu shortcut carries the AppUserModelID toasts need.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#ExeTray}"; AppUserModelID: "{#AppUserModelId}"; Tasks: startmenu
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#ExeTray}"; Tasks: desktopicon

[Registry]
; Start with Windows: the same HKCU Run value the Options tab switches. Written on a
; fresh install only, so an upgrade keeps the user's later choice.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppIdName}"; ValueData: """{app}\{#ExeTray}"""; Tasks: startwithwindows; Check: IsFreshInstall

[Run]
; The worker registers its own per-user scheduled task (rule 14: Task Scheduler only
; through the platform module).
Filename: "{app}\{#ExeWorker}"; Parameters: "{#WorkerRegisterTask}"; StatusMsg: "{cm:RegisteringTask}"; Flags: runhidden waituntilterminated
Filename: "{app}\{#ExeTray}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
; A silent upgrade restarts the tray if Setup closed it.
Filename: "{app}\{#ExeTray}"; Flags: nowait skipifnotsilent; Check: TrayWasRunning

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#InstallerAppId}_is1';
  ERROR_SUCCESS = 0;
  ERROR_NOT_FOUND = 1168;
  SyncWaitSeconds = 120;

var
  Upgrading: Boolean;
  TrayClosed: Boolean;
  KeysPage: TWizardPage;
  ClientIdEdit, SecretEdit: TPasswordEdit;
  EnvCombo: TNewComboBox;
  SkipBox: TNewCheckBox;
  KeysAlreadyStored: Boolean;
  DeleteData, DeleteBackups, DeleteSecrets, DisconnectBanks: Boolean;

{ --- credhelper.dll (native/credhelper): both bitnesses, loaded on first use ----- }

function SetupWrite32(Target, Value: String): Cardinal;
  external 'CredhelperWrite@files:credhelper-x86.dll stdcall delayload setuponly';
function SetupWrite64(Target, Value: String): Cardinal;
  external 'CredhelperWrite@files:credhelper-x64.dll stdcall delayload setuponly';
function SetupExists32(Target: String): Cardinal;
  external 'CredhelperExists@files:credhelper-x86.dll stdcall delayload setuponly';
function SetupExists64(Target: String): Cardinal;
  external 'CredhelperExists@files:credhelper-x64.dll stdcall delayload setuponly';
function UninstDeletePrefix32(Prefix: String; var Deleted: Cardinal): Cardinal;
  external 'CredhelperDeletePrefix@{app}\credhelper-x86.dll stdcall delayload uninstallonly';
function UninstDeletePrefix64(Prefix: String; var Deleted: Cardinal): Cardinal;
  external 'CredhelperDeletePrefix@{app}\credhelper-x64.dll stdcall delayload uninstallonly';

function CredWrite(Target, Value: String): Cardinal;
begin
  try
    Result := SetupWrite32(Target, Value);
  except
    Result := SetupWrite64(Target, Value);
  end;
end;

function CredExists(Target: String): Boolean;
var
  Code: Cardinal;
begin
  try
    try
      Code := SetupExists32(Target);
    except
      Code := SetupExists64(Target);
    end;
  except
    Code := ERROR_NOT_FOUND;
  end;
  Result := Code = ERROR_SUCCESS;
end;

function CredDeletePrefix(Prefix: String): Cardinal;
var
  Deleted: Cardinal;
begin
  try
    Result := UninstDeletePrefix32(Prefix, Deleted);
  except
    Result := UninstDeletePrefix64(Prefix, Deleted);
  end;
end;

{ --- Upgrades: close the tray, wait for a running sync ---------------------------- }

function IsFreshInstall: Boolean;
begin
  Result := not Upgrading;
end;

function TrayWasRunning: Boolean;
begin
  Result := TrayClosed;
end;

procedure QuitTray(Dir: String);
var
  Code, Waited: Integer;
begin
  if not CheckForMutexes('{#MutexApp}') then
    exit;
  if not FileExists(Dir + '\{#ExeTray}') then
    exit;
  Exec(Dir + '\{#ExeTray}', '{#TrayQuitSwitch}', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Waited := 0;
  while CheckForMutexes('{#MutexApp}') and (Waited < 20) do
  begin
    Sleep(250);
    Waited := Waited + 1;
  end;
  TrayClosed := True;
end;

function WaitForSync: Boolean;
var
  Waited: Integer;
begin
  Waited := 0;
  while CheckForMutexes('{#MutexSync}') and (Waited < SyncWaitSeconds) do
  begin
    Sleep(1000);
    Waited := Waited + 1;
  end;
  Result := not CheckForMutexes('{#MutexSync}');
end;

function InitializeSetup: Boolean;
var
  Previous: String;
begin
  Upgrading := RegKeyExists(HKCU, UninstallKey);
  { Close the tray before Setup's own AppMutex check, so nobody is asked to. }
  if Upgrading and RegQueryStringValue(HKCU, UninstallKey, 'InstallLocation', Previous) then
    QuitTray(RemoveBackslashUnlessRoot(Previous));
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  QuitTray(ExpandConstant('{app}'));
  if not WaitForSync then
    Result := CustomMessage('SyncRunning');
end;

{ --- Plaid API keys page (F30) ----------------------------------------------------- }

procedure OpenLink(Sender: TObject; const Link: String; LinkType: TSysLinkType);
var
  ErrorCode: Integer;
begin
  if LinkType = sltURL then
    ShellExecAsOriginalUser('open', Link, '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
end;

procedure SkipClicked(Sender: TObject);
begin
  ClientIdEdit.Enabled := not SkipBox.Checked;
  SecretEdit.Enabled := not SkipBox.Checked;
  EnvCombo.Enabled := not SkipBox.Checked;
end;

function AddLabel(Page: TWizardPage; Top: Integer; Caption: String): TNewStaticText;
begin
  Result := TNewStaticText.Create(Page);
  Result.Parent := Page.Surface;
  Result.Top := Top;
  Result.Width := Page.SurfaceWidth;
  Result.WordWrap := True;
  Result.Caption := Caption;
  Result.AdjustHeight;
end;

procedure CreateKeysPage;
var
  Intro: TNewLinkLabel;
  Note, Lbl: TNewStaticText;
  Top, FieldLeft: Integer;
begin
  KeysPage := CreateCustomPage(wpLicense, CustomMessage('KeysCaption'),
    CustomMessage('KeysDescription'));
  FieldLeft := ScaleX(110);

  Intro := TNewLinkLabel.Create(KeysPage);
  Intro.Parent := KeysPage.Surface;
  Intro.AutoSize := False;
  Intro.Width := KeysPage.SurfaceWidth;
  Intro.Caption := CustomMessage('KeysIntro');
  Intro.OnLinkClick := @OpenLink;
  Intro.AdjustHeight;
  Top := Intro.Top + Intro.Height + ScaleY(6);

  Note := AddLabel(KeysPage, Top, CustomMessage('KeysWarning'));
  Note.Font.Style := [fsBold];
  Note.AdjustHeight;
  Top := Note.Top + Note.Height + ScaleY(10);

  Lbl := AddLabel(KeysPage, Top + ScaleY(3), CustomMessage('KeysClientId'));
  Lbl.Width := FieldLeft;
  ClientIdEdit := TPasswordEdit.Create(KeysPage);
  ClientIdEdit.Parent := KeysPage.Surface;
  ClientIdEdit.Left := FieldLeft;
  ClientIdEdit.Top := Top;
  ClientIdEdit.Width := KeysPage.SurfaceWidth - FieldLeft;
  Top := Top + ClientIdEdit.Height + ScaleY(6);

  Lbl := AddLabel(KeysPage, Top + ScaleY(3), CustomMessage('KeysSecret'));
  Lbl.Width := FieldLeft;
  SecretEdit := TPasswordEdit.Create(KeysPage);
  SecretEdit.Parent := KeysPage.Surface;
  SecretEdit.Left := FieldLeft;
  SecretEdit.Top := Top;
  SecretEdit.Width := KeysPage.SurfaceWidth - FieldLeft;
  Top := Top + SecretEdit.Height + ScaleY(6);

  Lbl := AddLabel(KeysPage, Top + ScaleY(3), CustomMessage('KeysEnvironment'));
  Lbl.Width := FieldLeft;
  EnvCombo := TNewComboBox.Create(KeysPage);
  EnvCombo.Parent := KeysPage.Surface;
  EnvCombo.Style := csDropDownList;
  EnvCombo.Left := FieldLeft;
  EnvCombo.Top := Top;
  EnvCombo.Width := KeysPage.SurfaceWidth - FieldLeft;
  EnvCombo.Items.Add(CustomMessage('KeysEnvSandbox'));
  EnvCombo.Items.Add(CustomMessage('KeysEnvProduction'));
  EnvCombo.ItemIndex := 0;
  Top := Top + EnvCombo.Height + ScaleY(10);

  SkipBox := TNewCheckBox.Create(KeysPage);
  SkipBox.Parent := KeysPage.Surface;
  SkipBox.Top := Top;
  SkipBox.Width := KeysPage.SurfaceWidth;
  SkipBox.Caption := CustomMessage('KeysSkip');
  SkipBox.OnClick := @SkipClicked;
  Top := Top + SkipBox.Height + ScaleY(6);

  KeysAlreadyStored := CredExists('{#CredClientId}');
  if KeysAlreadyStored then
    AddLabel(KeysPage, Top, CustomMessage('KeysStored'));
end;

function KeyLooksRight(Value: String): Boolean;
var
  I: Integer;
  C: Char;
begin
  Result := (Length(Value) >= 8) and (Length(Value) <= 128);
  for I := 1 to Length(Value) do
  begin
    C := Value[I];
    if not (((C >= '0') and (C <= '9')) or ((C >= 'a') and (C <= 'z'))
        or ((C >= 'A') and (C <= 'Z')) or (C = '-') or (C = '_')) then
      Result := False;
  end;
end;

function KeysEntered: Boolean;
begin
  Result := (not SkipBox.Checked) and ((Trim(ClientIdEdit.Text) <> '') or (Trim(SecretEdit.Text) <> ''));
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Id, Secret: String;
begin
  Result := True;
  if KeysPage = nil then
    exit;
  if (CurPageID <> KeysPage.ID) or SkipBox.Checked then
    exit;
  Id := Trim(ClientIdEdit.Text);
  Secret := Trim(SecretEdit.Text);
  if (Id = '') and (Secret = '') and KeysAlreadyStored then
    exit;
  if (Id = '') or (Secret = '') then
  begin
    MsgBox(CustomMessage('KeysMissing'), mbError, MB_OK);
    Result := False;
  end
  else if not (KeyLooksRight(Id) and KeyLooksRight(Secret)) then
  begin
    MsgBox(CustomMessage('KeysBadFormat'), mbError, MB_OK);
    Result := False;
  end;
end;

procedure StoreKeys;
var
  SecretTarget: String;
  Code: Cardinal;
begin
  if KeysPage = nil then
    exit;
  if not KeysEntered then
    exit;
  if EnvCombo.ItemIndex = 1 then
    SecretTarget := '{#CredSecretProduction}'
  else
    SecretTarget := '{#CredSecretSandbox}';
  Code := CredWrite('{#CredClientId}', Trim(ClientIdEdit.Text));
  if Code = ERROR_SUCCESS then
    Code := CredWrite(SecretTarget, Trim(SecretEdit.Text));
  { Clear the fields as soon as the keys are stored (or refused). }
  ClientIdEdit.Text := '';
  SecretEdit.Text := '';
  if Code <> ERROR_SUCCESS then
    MsgBox(FmtMessage(CustomMessage('KeysWriteFailed'), [IntToStr(Code)]), mbError, MB_OK);
end;

procedure InitializeWizard;
begin
  if not Upgrading then
    CreateKeysPage;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  { An upgrade shows only Ready and Finish, keeping every earlier choice. }
  Result := Upgrading and ((PageID = wpWelcome) or (PageID = wpLicense)
    or (PageID = wpSelectTasks));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    StoreKeys;
end;

{ --- Uninstaller: one page, keep everything unless ticked -------------------------- }

function AddChoice(Form: TSetupForm; var Top: Integer; Caption, Note: String): TNewCheckBox;
var
  NoteLabel: TNewStaticText;
begin
  Result := TNewCheckBox.Create(Form);
  Result.Parent := Form;
  Result.Left := ScaleX(12);
  Result.Top := Top;
  Result.Width := Form.ClientWidth - ScaleX(24);
  Result.Caption := Caption;
  Top := Top + Result.Height + ScaleY(2);
  NoteLabel := TNewStaticText.Create(Form);
  NoteLabel.Parent := Form;
  NoteLabel.Left := ScaleX(30);
  NoteLabel.Top := Top;
  NoteLabel.Width := Form.ClientWidth - ScaleX(42);
  NoteLabel.WordWrap := True;
  NoteLabel.Caption := Note;
  NoteLabel.AdjustHeight;
  Top := Top + NoteLabel.Height + ScaleY(10);
end;

function AskUninstallChoices: Boolean;
var
  Form: TSetupForm;
  Intro: TNewStaticText;
  Data, Backups, Secrets, Disconnect: TNewCheckBox;
  OkButton, CancelButton: TNewButton;
  Top, W: Integer;
begin
  Form := CreateCustomForm(ScaleX(420), ScaleY(330), False, True);
  try
    Form.Caption := CustomMessage('UninstallCaption');
    Intro := TNewStaticText.Create(Form);
    Intro.Parent := Form;
    Intro.Left := ScaleX(12);
    Intro.Top := ScaleY(12);
    Intro.Width := Form.ClientWidth - ScaleX(24);
    Intro.WordWrap := True;
    Intro.Caption := CustomMessage('UninstallIntro');
    Intro.AdjustHeight;
    Top := Intro.Top + Intro.Height + ScaleY(12);

    Data := AddChoice(Form, Top, CustomMessage('UninstallData'), CustomMessage('UninstallDataNote'));
    Backups := AddChoice(Form, Top, CustomMessage('UninstallBackups'), CustomMessage('UninstallBackupsNote'));
    Secrets := AddChoice(Form, Top, CustomMessage('UninstallSecrets'), CustomMessage('UninstallSecretsNote'));
    Disconnect := AddChoice(Form, Top, CustomMessage('UninstallDisconnect'), CustomMessage('UninstallDisconnectNote'));

    OkButton := TNewButton.Create(Form);
    OkButton.Parent := Form;
    OkButton.Caption := SetupMessage(msgButtonOK);
    OkButton.ModalResult := mrOk;
    OkButton.Default := True;
    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := SetupMessage(msgButtonCancel);
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    W := Form.CalculateButtonWidth([OkButton.Caption, CancelButton.Caption]);
    OkButton.Width := W;
    CancelButton.Width := W;
    OkButton.Height := ScaleY(23);
    CancelButton.Height := ScaleY(23);
    CancelButton.Left := Form.ClientWidth - ScaleX(12) - W;
    OkButton.Left := CancelButton.Left - ScaleX(6) - W;
    OkButton.Top := Form.ClientHeight - ScaleY(23 + 12);
    CancelButton.Top := OkButton.Top;
    Form.ActiveControl := CancelButton;

    Result := Form.ShowModal = mrOk;
    DeleteData := Data.Checked;
    DeleteBackups := Backups.Checked;
    DeleteSecrets := Secrets.Checked;
    DisconnectBanks := Disconnect.Checked;
  finally
    Form.Free;
  end;
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  if not UninstallSilent then
    Result := AskUninstallChoices;
  if Result then
    QuitTray(ExpandConstant('{app}'));
end;

procedure RunWorker(Params: String);
var
  Code: Integer;
  Worker: String;
begin
  Worker := ExpandConstant('{app}\{#ExeWorker}');
  if not FileExists(Worker) then
    exit;
  if not Exec(Worker, Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  if (Code <> 0) and not UninstallSilent and (Params <> '{#WorkerUnregisterTask}') then
    MsgBox(FmtMessage(CustomMessage('UninstallCleanupFailed'), [IntToStr(Code)]), mbError, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Params: String;
  Code: Cardinal;
begin
  if CurUninstallStep = usUninstall then
  begin
    WaitForSync;
    RunWorker('{#WorkerUnregisterTask}');
    { Banks and backups are the worker's business (rule 5: the only door to Plaid;
      the backup folder is a setting in the encrypted database). }
    Params := '';
    if DisconnectBanks then
      Params := Params + ' --disconnect-banks';
    if DeleteBackups then
      Params := Params + ' --delete-backups';
    if Params <> '' then
      RunWorker('{#WorkerUninstallCleanup}' + Params);
    if DeleteSecrets then
    begin
      try
        Code := CredDeletePrefix('{#CredPrefix}');
      except
        Code := 1;
      end;
      if (Code <> ERROR_SUCCESS) and not UninstallSilent then
        MsgBox(FmtMessage(CustomMessage('UninstallCleanupFailed'), [IntToStr(Code)]), mbError, MB_OK);
      UnloadDLL(ExpandConstant('{app}\credhelper-x86.dll'));
      UnloadDLL(ExpandConstant('{app}\credhelper-x64.dll'));
    end;
  end
  else if CurUninstallStep = usPostUninstall then
  begin
    RegDeleteValue(HKCU, RunKey, '{#AppIdName}');
    if DeleteData then
      DelTree(ExpandConstant('{localappdata}\{#AppIdName}'), True, True, True);
  end;
end;
