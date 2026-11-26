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
; Settings and log live in %APPDATA%\CleanMyMic and are kept on purpose (remove the folder by hand for a clean slate).
Type: filesandordirs; Name: "{app}"
