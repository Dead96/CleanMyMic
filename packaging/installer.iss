; Inno Setup 6 script for CleanMyMic. Build the app first (see packaging/cleanmymic.spec), then:
;   "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\installer.iss
; Output: build\installer\CleanMyMic-Setup-<version>.exe  (per-user install by default, no administrator rights needed)

#define MyAppName "CleanMyMic"
#define MyAppVersion GetEnv("CLEANMYMIC_VERSION")
#if MyAppVersion == ""
  #define MyAppVersion "0.1.0"
#endif
#define MyAppPublisher "CleanMyMic contributors"
#define MyAppExeName "CleanMyMic.exe"
#define MyAppURL "https://github.com/"

[Setup]
AppId={{6F0B8E1A-6C27-4C7B-9B0E-3A5D3D2C9A11}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
LicenseFile=..\LICENSE
SetupIconFile=cleanmymic.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputDir=..\build\installer
OutputBaseFilename=CleanMyMic-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
LanguageDetectionMethod=uilanguage
; The app holds this named mutex while it runs: Setup/Uninstall ask the user to close it first.
AppMutex=Local\CleanMyMic.SingleInstance
CloseApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"; InfoBeforeFile: "installer_info.txt"
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"; InfoBeforeFile: "installer_info.it.txt"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"; InfoBeforeFile: "installer_info.de.txt"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"; InfoBeforeFile: "installer_info.fr.txt"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"; InfoBeforeFile: "installer_info.es.txt"

[CustomMessages]
english.TaskStartup=Start CleanMyMic when I sign in to Windows
italian.TaskStartup=Avvia CleanMyMic all'accesso a Windows
german.TaskStartup=CleanMyMic beim Anmelden bei Windows starten
french.TaskStartup=Lancer CleanMyMic à l'ouverture de session Windows
spanish.TaskStartup=Iniciar CleanMyMic al iniciar sesión en Windows

english.DeleteUserDataPrompt=Also delete your CleanMyMic settings, log and voiceprint (AppData\Roaming\CleanMyMic)?%n%nChoose No to keep them for a future installation.
italian.DeleteUserDataPrompt=Vuoi eliminare anche le impostazioni, il registro e l'impronta vocale di CleanMyMic (AppData\Roaming\CleanMyMic)?%n%nScegli No per conservarli per una futura installazione.
german.DeleteUserDataPrompt=Auch Ihre CleanMyMic-Einstellungen, das Protokoll und den Stimmabdruck löschen (AppData\Roaming\CleanMyMic)?%n%nWählen Sie Nein, um sie für eine spätere Installation zu behalten.
french.DeleteUserDataPrompt=Supprimer aussi vos paramètres CleanMyMic, le journal et l'empreinte vocale (AppData\Roaming\CleanMyMic) ?%n%nChoisissez Non pour les conserver pour une future installation.
spanish.DeleteUserDataPrompt=¿Eliminar también la configuración, el registro y la huella de voz de CleanMyMic (AppData\Roaming\CleanMyMic)?%n%nElige No para conservarlos para una instalación futura.

[Tasks]
Name: "startup"; Description: "{cm:TaskStartup}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\build\dist\CleanMyMic\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: startup

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
// User data (settings, log, voiceprint, downloaded speaker model) lives in %APPDATA%\CleanMyMic, outside the install folder, and is
// kept by default so a reinstall finds it again. It is deleted when:
//   * the uninstaller is run with /DELETEUSERDATA (also works together with /VERYSILENT), or
//   * the user answers Yes to the question an interactive uninstall asks.
function DeleteUserDataRequested(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/DELETEUSERDATA') = 0 then
      Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Dir: String;
  Delete: Boolean;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Dir := ExpandConstant('{userappdata}\{#MyAppName}');
  if not DirExists(Dir) then
    Exit;
  Delete := DeleteUserDataRequested();
  if (not Delete) and (not UninstallSilent()) then
    Delete := MsgBox(CustomMessage('DeleteUserDataPrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  if Delete then
    DelTree(Dir, True, True, True);
end;
