; git-relay installer for Windows (Inno Setup 6).
;
; Build with script\build-setup.ps1 (or script\build-exe.ps1 -Setup). The script
; runs the compiler with this directory as the working directory, so every path
; below is relative to packaging\. The version is passed in with /DVersion=...
;
; Keep this file plain ASCII: the compiler reads an .iss without a byte-order
; mark as ANSI, and user-facing text is taken from the language files anyway.

#ifndef Version
  #error Define Version on the compiler command line (/DVersion=x.y)
#endif

#define AppName "git-relay"
#define AppExe "git-relay.exe"
#define RepoRoot ".."
#define RepoUrl "https://github.com/sunbines/git-relay"

; Identity of this application: upgrades and "Programs and Features" find
; earlier installs by it, so it must never change. A test build may override
; it (to install side by side with a real install), as well as the output name.
#ifndef AppIdGuid
  #define AppIdGuid "{9EDFF3CA-2A44-56FB-AC64-6E825A189532}"
#endif
#ifndef OutputName
  #define OutputName AppName + "-setup-" + Version
#endif

[Setup]
; The double brace escapes the leading brace of the GUID.
AppId={{#AppIdGuid}
AppName={#AppName}
AppVersion={#Version}
AppVerName={#AppName} {#Version}
AppPublisher=git-relay contributors
AppPublisherURL={#RepoUrl}
AppSupportURL={#RepoUrl}
AppUpdatesURL={#RepoUrl}/releases
VersionInfoVersion={#Version}
VersionInfoProductName={#AppName}
VersionInfoProductTextVersion={#Version}
VersionInfoProductVersion={#Version}
UsePreviousAppDir=yes

; Like Git for Windows: the wizard offers "all users" or "me only", and
; defaults to the current user, which needs no administrator rights.
; {autopf} then resolves to %LOCALAPPDATA%\Programs in "me only" mode and to
; Program Files in "all users" mode.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}

UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}

OutputDir={#RepoRoot}\dist
OutputBaseFilename={#OutputName}
SetupIconFile=git-relay.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Never let the Restart Manager close git-relay: the app is a single-file exe
; that runs as a launcher process plus a child, and the Restart Manager only
; manages to kill the child, leaving the launcher alive on the locked exe. The
; [Code] section below closes the app itself, by asking its window to close.
CloseApplications=no
RestartApplications=no
ArchitecturesAllowed=x86compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
; Simplified Chinese is not shipped with the Inno Setup compiler; the copy in
; isl\ comes from the official repository (Files/Languages/ChineseSimplified.isl),
; with this setup's own two messages appended at its end.
Name: "chinesesimplified"; MessagesFile: "isl\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
english.CloseAppFailed=git-relay is still running and could not be closed automatically.%n%nClose it, then try again.
english.ShellMenuGroup=Explorer context menu:
english.ShellMenuTask=Add "Open Git-relay Bash here" to the Explorer context menu
english.ShellMenuOpen=Open Git-relay Bash here

[Tasks]
; Off by default: the Start Menu entry is always created, the desktop icon is opt-in.
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
; On by default, like Git for Windows: right-click a folder (or the desktop or
; the background of an open folder) and open git-relay right there.
Name: "shellmenu"; Description: "{cm:ShellMenuTask}"; GroupDescription: "{cm:ShellMenuGroup}"

[Files]
Source: "{#RepoRoot}\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\conf\git-relay.toml.example"; DestDir: "{app}"; Flags: ignoreversion

[UninstallDelete]
; Written by CurStepChanged below, so Setup does not know about it on its own.
Type: files; Name: "{app}\git-relay.language"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Offered on the last wizard page; skipped in silent mode so scripted installs
; never leave a window behind. runasoriginaluser: an "all users" install runs
; elevated, and the app started from it must still run with normal rights.
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Registry]
; Explorer context menu "Open Git-relay Bash here": on a folder, and on the
; background of an open folder or the desktop (Directory\Background). %V is the
; folder that was right-clicked. A trailing backslash is appended inside the
; quotes ("%V\") because a drive root such as %V = F:\ would otherwise end the
; argument as "F:\" + quote, and Windows reads the backslash as escaping the
; closing quote, leaving the app with F:" instead of F:\. For an ordinary
; folder the extra separator is harmless ("...\repo\" is still that folder).
; The entries go next to the install: HKLM for
; "all users", HKCU for "me only". The deletekey lines remove the entries of
; the other scope, so switching scope never leaves two identical menu items
; pointing at different (or removed) installs. Each verb key is removed whole
; on uninstall.
; Windows 11 shows such classic entries under "Show more options" (Shift+F10).

; Folder icon: right-click a folder
Root: HKLM; Subkey: "Software\Classes\Directory\shell\git-relay"; ValueType: string; ValueData: "{cm:ShellMenuOpen}"; Flags: uninsdeletekey; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKLM; Subkey: "Software\Classes\Directory\shell\git-relay"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\{#AppExe}"; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKLM; Subkey: "Software\Classes\Directory\shell\git-relay\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%V\"""; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\shell\git-relay"; ValueType: string; ValueData: "{cm:ShellMenuOpen}"; Flags: uninsdeletekey; Tasks: shellmenu; Check: not IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\shell\git-relay"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\{#AppExe}"; Tasks: shellmenu; Check: not IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\shell\git-relay\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%V\"""; Tasks: shellmenu; Check: not IsAdminInstallMode

; Background: right-click the empty area of an open folder or the desktop
Root: HKLM; Subkey: "Software\Classes\Directory\Background\shell\git-relay"; ValueType: string; ValueData: "{cm:ShellMenuOpen}"; Flags: uninsdeletekey; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKLM; Subkey: "Software\Classes\Directory\Background\shell\git-relay"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\{#AppExe}"; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKLM; Subkey: "Software\Classes\Directory\Background\shell\git-relay\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%V\"""; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\git-relay"; ValueType: string; ValueData: "{cm:ShellMenuOpen}"; Flags: uninsdeletekey; Tasks: shellmenu; Check: not IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\git-relay"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\{#AppExe}"; Tasks: shellmenu; Check: not IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\git-relay\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%V\"""; Tasks: shellmenu; Check: not IsAdminInstallMode

; An "all users" install also clears entries left in HKCU by an earlier
; "me only" install, so both never show at once. (The reverse is not done: a
; "me only" install has no right to touch HKLM.)
Root: HKCU; Subkey: "Software\Classes\Directory\shell\git-relay"; Flags: deletekey noerror; Tasks: shellmenu; Check: IsAdminInstallMode
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\git-relay"; Flags: deletekey noerror; Tasks: shellmenu; Check: IsAdminInstallMode

; The configuration lives in %APPDATA%\git-relay and is deliberately not
; removed on uninstall: it belongs to the user, not to this install.

[Code]
const
  AppExeName = 'git-relay.exe';
  // How long to wait for the app to close after asking it to.
  CloseWaitMs = 30000;

var
  AppPids: array of Integer;
  AppParents: array of Integer;

// Milliseconds since Windows started; Inno's script language has no clock of its own.
function GetTickCount(): LongWord; external 'GetTickCount@kernel32.dll stdcall';

// Fills AppPids / AppParents with every process running {app}\git-relay.exe.
// Returns how many there are, or zero if the query itself fails: the install
// then simply falls back to Inno's own "file is in use" handling.
function FindAppProcesses(): Integer;
var
  Locator, Wmi, Items, Item: Variant;
  I: Integer;
  Target, Path: String;
begin
  Result := 0;
  SetArrayLength(AppPids, 0);
  SetArrayLength(AppParents, 0);
  Target := Lowercase(ExpandConstant('{app}\' + AppExeName));
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Wmi := Locator.ConnectServer('localhost', 'root\cimv2', '', '', '', '', 0, Null);
    Items := Wmi.ExecQuery(
      'SELECT ProcessId, ParentProcessId, ExecutablePath FROM Win32_Process WHERE Name="' + AppExeName + '"',
      'WQL', 0, Null);
    for I := 0 to Items.Count - 1 do begin
      Item := Items.ItemIndex(I);
      Path := '';
      try
        if not VarIsNull(Item.ExecutablePath) then
          Path := Lowercase(Trim(String(Item.ExecutablePath)));
      except
        Path := '';
      end;
      if Path = Target then begin
        SetArrayLength(AppPids, Result + 1);
        SetArrayLength(AppParents, Result + 1);
        AppPids[Result] := Item.ProcessId;
        AppParents[Result] := Item.ParentProcessId;
        Result := Result + 1;
      end;
    end;
    Log('git-relay: ' + IntToStr(Result) + ' process(es) running from ' + Target);
  except
    Log('git-relay: could not list running processes; leaving any running copy alone');
    Result := 0;
    SetArrayLength(AppPids, 0);
    SetArrayLength(AppParents, 0);
  end;
end;

// Asks a running git-relay to close the way its own Close button does, then
// waits for it. Returns True once nothing from {app} is running any more.
// The app is a launcher process that starts the window in a child process;
// closing the window ends both, so only processes that are not the parent of
// another one are asked, and nothing is ever killed.
function CloseApp(): Boolean;
var
  I, J, Code, Started: Integer;
  IsLauncher: Boolean;
begin
  Result := True;
  if FindAppProcesses() = 0 then
    Exit;
  for I := 0 to GetArrayLength(AppPids) - 1 do begin
    IsLauncher := False;
    for J := 0 to GetArrayLength(AppPids) - 1 do
      if (AppPids[J] <> AppPids[I]) and (AppParents[J] = AppPids[I]) then
        IsLauncher := True;
    if not IsLauncher then
      Exec(ExpandConstant('{sys}\taskkill.exe'), '/PID ' + IntToStr(AppPids[I]), '',
        SW_HIDE, ewWaitUntilTerminated, Code);
  end;
  Started := GetTickCount;
  while FindAppProcesses() > 0 do begin
    if GetTickCount - Started > CloseWaitMs then begin
      Result := False;
      Exit;
    end;
    Sleep(300);
  end;
end;

// Runs when the user clicks Install, and once more as the last check right
// before files are copied. Staying on the page lets the user close the app and
// simply click Install again.
function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if ((CurPageID = wpSelectDir) or (CurPageID = wpPreparing)) and not CloseApp() then begin
    MsgBox(ExpandConstant('{cm:CloseAppFailed}'), mbError, MB_OK);
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not CloseApp() then
    Result := ExpandConstant('{cm:CloseAppFailed}');
end;

// Records the language picked in the wizard so the app shows its interface in
// the same language: "zh" for Simplified Chinese, "en" for anything else. The
// file sits next to git-relay.exe, which is where the app looks for it (see
// src\git_relay_i18n.py); the environment variable GIT_RELAY_LANG overrides it.
procedure CurStepChanged(CurStep: TSetupStep);
var
  LanguageCode: String;
begin
  if CurStep = ssPostInstall then begin
    if ActiveLanguage = 'chinesesimplified' then
      LanguageCode := 'zh'
    else
      LanguageCode := 'en';
    if not SaveStringToFile(ExpandConstant('{app}\git-relay.language'), LanguageCode, False) then
      Log('git-relay: could not write the interface language file');
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  if not CloseApp() then begin
    MsgBox(ExpandConstant('{cm:CloseAppFailed}'), mbError, MB_OK);
    Result := False;
  end;
end;
