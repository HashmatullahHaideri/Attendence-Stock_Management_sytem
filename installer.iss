; Inno Setup 6 script for Attendance Manager
; Build the PyInstaller output first (build.bat does both steps), then:
;   ISCC.exe /DMyAppVersion=1.0.0 installer.iss
; Output: installer_output\AttendanceManager_Setup_<version>.exe

#define MyAppName "Attendance Manager"
#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif
#define MyAppPublisher "Attendance Manager"
#define MyAppExeName "AttendanceManager.exe"
#define MyBuildDir "dist\AttendanceManager"

[Setup]
; Keep this AppId constant between versions so upgrades replace the old install.
AppId={{8F6A2C1E-4B7D-4E8A-9C3F-2D5B7A1E6F40}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Installs for all users by default; the user may choose "only for me" (no admin needed).
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=installer_output
OutputBaseFilename=AttendanceManager_Setup_{#MyAppVersion}
SetupIconFile=app\resources\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; 64-bit Python build -> 64-bit install (requires Inno Setup 6.3 or newer)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Python 3.11 needs Windows 8.1 or newer
MinVersion=6.3
CloseApplications=yes
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#MyBuildDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

; NOTE: user data in %APPDATA%\AttendanceManager (database, backups, logs) is
; intentionally NOT removed on uninstall, so re-installing keeps all records.
