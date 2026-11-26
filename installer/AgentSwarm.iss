; Agent Swarm installer (Inno Setup 6). Built by scripts/build-installer.ps1, which passes
; /DAppVersion=... /DStageDir=... /DOutputDir=... to ISCC.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef StageDir
  #define StageDir "..\build\installer\stage"
#endif
#ifndef OutputDir
  #define OutputDir "..\build\installer\out"
#endif

#define AppName "Agent Swarm"
#define AppExeArgs "-m engine.desktop"

[Setup]
AppId={{6F1C2B7E-4A1D-4E5B-9C3E-8D2A7B1F0A51}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Agent Swarm
AppPublisherURL=https://github.com/koezyrs/agent-swarm-kanban
AppSupportURL=https://github.com/koezyrs/agent-swarm-kanban/issues
AppUpdatesURL=https://github.com/koezyrs/agent-swarm-kanban/releases
DefaultDirName={localappdata}\Programs\AgentSwarm
DisableDirPage=auto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=AgentSwarm-Setup-{#AppVersion}
SetupIconFile={#StageDir}\app\assets\agent-swarm.ico
UninstallDisplayIcon={app}\app\assets\agent-swarm.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; The desktop app holds this mutex: Setup asks to quit it before replacing files.
AppMutex=AgentSwarmDesktop
CloseApplications=yes
ChangesEnvironment=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
en.DesktopIcon=Tạo biểu tượng trên Desktop
en.AddToPath=Thêm lệnh hq vào PATH (dùng trong terminal)
en.AutoStart=Khởi động Agent Swarm cùng Windows
en.OpenApp=Mở Agent Swarm
en.DeleteData=Xóa cả dữ liệu của Agent Swarm (config, task, lịch sử chạy) trong %1?%n%nChọn No để giữ lại, cài lại sau sẽ dùng tiếp.

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"
Name: "addtopath"; Description: "{cm:AddToPath}"
Name: "autostart"; Description: "{cm:AutoStart}"; Flags: unchecked

[InstallDelete]
; Remove the previous version's code so deleted modules do not linger. Data lives elsewhere.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#StageDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppExeArgs}"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\agent-swarm.ico"; AppUserModelID: "AgentSwarm.Desktop"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppExeArgs}"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\assets\agent-swarm.ico"; AppUserModelID: "AgentSwarm.Desktop"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}"; Tasks: addtopath; Check: NeedsAddPath(ExpandConstant('{app}'))
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "AgentSwarm"; ValueData: """{app}\python\pythonw.exe"" {#AppExeArgs} --minimized"; Tasks: autostart

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppExeArgs}"; WorkingDir: "{app}\app"; Description: "{cm:OpenApp}"; Flags: postinstall nowait skipifsilent
; An update from inside the app runs Setup silently with /RELAUNCH=1: open the app again.
Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppExeArgs} {code:RelaunchArgs}"; WorkingDir: "{app}\app"; Flags: nowait; Check: IsRelaunch

[UninstallDelete]
; Byte-code caches written at run time.
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Code]
function IsRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

{ Keeps a custom home folder (AGENT_SWARM_HOME) when Setup reopens the app. }
function RelaunchArgs(Param: string): string;
var
  Home: string;
begin
  Home := ExpandConstant('{param:RELAUNCHHOME|}');
  if Home = '' then
    Result := ''
  else
    Result := '--home "' + Home + '"';
end;

function NeedsAddPath(Dir: string): Boolean;
var
  Paths: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
  begin
    Result := True;
    exit;
  end;
  Result := Pos(';' + Uppercase(Dir) + ';', ';' + Uppercase(Paths) + ';') = 0;
end;

procedure RemoveFromPath(Dir: string);
var
  Paths: string;
  P: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths) then
    exit;
  P := Pos(';' + Uppercase(Dir), Uppercase(Paths));
  if P > 0 then
  begin
    Delete(Paths, P, Length(Dir) + 1);
    RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Paths);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep = usUninstall then
  begin
    RemoveFromPath(ExpandConstant('{app}'));
    { The app writes this value itself when "Khởi động cùng Windows" is turned on. }
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'AgentSwarm');
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\AgentSwarm');
    if DirExists(DataDir) and (not UninstallSilent) then
      if MsgBox(FmtMessage(CustomMessage('DeleteData'), [DataDir]), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
