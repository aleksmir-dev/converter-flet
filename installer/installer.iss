; Inno Setup script для Video Converter.
;
; Собирает установщик из готовой сборки flet build windows.
; Запуск (в GitHub Actions или локально):
;   iscc /DAppVersion=1.0.0 /DSourceDir="build\windows\x64\runner\Release" installer\installer.iss
;
; Результат: dist\VideoConverter-Setup-<версия>.exe

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

#ifndef SourceDir
  #define SourceDir "..\build\windows\x64\runner\Release"
#endif

#define AppName "Video Converter"
#define AppPublisher "Aleks"
#define AppExeName "video-converter.exe"

[Setup]
; Уникальный идентификатор приложения; НЕ менять между версиями
AppId={{A7E2C4D1-5B8F-4E6A-9D3C-1F8B2E7A6C50}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
OutputBaseFilename=VideoConverter-Setup-{#AppVersion}
OutputDir=..\dist
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Обычный пользователь может ставить без прав администратора в свою папку
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
; Только 64-бит Windows (как и сборка flet — x64)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExeName}
; Иконка установщика
SetupIconFile=..\assets\icon.ico
; Мин. ОС — Windows 10 (сборка flet/Flutter требует 10+)
MinVersion=10.0

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Вся сборка целиком: exe, data\, app\, DLL и т.д.
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
