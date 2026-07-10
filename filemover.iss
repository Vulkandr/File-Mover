; File Mover - Inno Setup installer script
;
; HOW TO USE:
;   Don't compile this by hand - run build.bat (or build.ps1), which builds the
;   PyInstaller --onedir output into dist\installer\FileMover\ and then invokes
;   this script automatically.
;
; RELEASING A NEW VERSION LATER:
;   - Bump the version in version.txt (NOT here - it's read in below automatically).
;   - Never change MyAppId - that's what lets a new installer recognize and cleanly
;     upgrade an existing install instead of creating a duplicate/second copy.
;   - Rerun build.bat. Give the new Setup exe to anyone with an older version
;     installed; running it upgrades them in place, same folder, same Start Menu
;     shortcut - no need to uninstall first.

; Read the version straight out of version.txt so there's one source of truth.
#define MyAppVersion Trim(FileRead(FileOpen("version.txt")))

#define MyAppName "File Mover"
#define MyAppPublisher "Lukas"
#define MyAppExeName "FileMover.exe"
#define MyAppId "{{3F1C9A54-6D2E-4B87-9C31-A5E8D74B0F26}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
UsePreviousAppDir=yes
DisableProgramGroupPage=yes
OutputDir=Installer_Output\v{#MyAppVersion}
OutputBaseFilename=FM_Setup_v{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
ArchitecturesInstallIn64BitMode=x64compatible

; Brand the Setup exe itself (FM_Setup_vX.X.X.exe) with the app icon.
; Guarded so the build still works if app_icon.ico is ever missing.
#if FileExists("app_icon.ico")
SetupIconFile=app_icon.ico
#endif

; Wizard graphics. Inno takes a comma-separated list and picks the closest match
; for the user's DPI scaling, so these stay sharp on high-DPI displays instead of
; being stretched from a single small bitmap. These must be 24-bit BMP, not .ico/.png.
;   Large = the tall panel on the Welcome and Finished pages.
;   Small = the little logo in the header bar on every other page.
;
; NOTE: inside #if / FileExists() the path is an ISPP *string literal*, where the
; backslash is an escape character - so it must be doubled ("wizard\\file.bmp").
; The directive values below are plain text, not string literals, so a single
; backslash is correct there. Getting this wrong makes FileExists silently return
; false and the graphics get skipped without any error.
#if FileExists("wizard\\wizard_large_164x314.bmp")
WizardImageFile=wizard\wizard_large_164x314.bmp,wizard\wizard_large_192x386.bmp,wizard\wizard_large_246x471.bmp,wizard\wizard_large_328x628.bmp
#else
#pragma message "WARNING: wizard large images not found - falling back to stock Inno graphics"
#endif
#if FileExists("wizard\\wizard_small_55x55.bmp")
WizardSmallImageFile=wizard\wizard_small_55x55.bmp,wizard\wizard_small_64x64.bmp,wizard\wizard_small_83x83.bmp,wizard\wizard_small_92x92.bmp,wizard\wizard_small_110x110.bmp,wizard\wizard_small_119x119.bmp,wizard\wizard_small_138x138.bmp,wizard\wizard_small_164x164.bmp,wizard\wizard_small_192x192.bmp
#else
#pragma message "WARNING: wizard small images not found - falling back to stock Inno graphics"
#endif

; Automatically closes the app if it's already running (e.g. during an upgrade),
; since Windows won't let us overwrite a running exe.
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
; Grab the entire --onedir output folder. This is why the installed version is
; immune to PyInstaller's onefile temp-extraction bug: nothing gets unpacked to
; %TEMP% at launch, the DLLs just sit next to the exe like a normal Windows app.
Source: "dist\installer\FileMover\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Profiles in %APPDATA%\File Mover\ are NOT removed here - the [Code] section
; asks the user first. Only the install dir itself is cleaned up automatically.
Type: dirifempty; Name: "{app}"

[Code]
// Ask before deleting the user's saved profiles. Someone uninstalling in order to
// reinstall a newer build shouldn't silently lose their configuration, so this
// defaults to keeping them: a silent uninstall, or closing the dialog, keeps the
// folder. Only an explicit Yes removes it.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ConfigDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    ConfigDir := ExpandConstant('{userappdata}\{#MyAppName}');

    // Nothing saved yet - don't ask a pointless question.
    if not DirExists(ConfigDir) then
      Exit;

    // Never prompt during an unattended/silent uninstall; keep the data.
    if UninstallSilent() then
      Exit;

    if MsgBox('Also remove your saved File Mover profiles?' + #13#10 + #13#10 +
              ConfigDir + #13#10 + #13#10 +
              'Choose No to keep them for a future reinstall.',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      DelTree(ConfigDir, True, True, True);
    end;
  end;
end;
