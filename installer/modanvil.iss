; Inno Setup script for ModAnvil Windows Setup Installer
; Compile with: ISCC.exe installer\modanvil.iss (after building dist\ModAnvil.exe via PyInstaller)

#define MyAppName "ModAnvil"
#define MyAppVersion "0.1.3"
#define MyAppPublisher "NikzByte"
#define MyAppURL "https://github.com/NikzByte/modanvil"
#define MyAppExeName "ModAnvil.exe"
#define MyTermsVersion "1.0"

[Setup]
AppId={{B4A8D9E2-5C31-4F7A-9E62-8C1F4A2D9B3E}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
LicenseFile=..\resources\TERMS.txt
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=ModAnvil-Setup-{#MyAppVersion}
SetupIconFile=..\resources\modanvil.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WizardLicense=Terms & Conditions
LicenseLabel=Please read the following Terms & Conditions before continuing.
LicenseLabel3=Please read the following Terms & Conditions. You must accept these terms before installing {#MyAppName}.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\resources\TERMS.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; Record accepted Terms version so users who accept during setup are not prompted again on launch
Root: HKA; Subkey: "Software\NikzByte\ModAnvil"; ValueType: string; ValueName: "TermsAcceptedVersion"; ValueData: "{#MyTermsVersion}"; Flags: uninsdeletekey

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
