; Rangvo (formerly Universal Downloader Pro) – installer script for the free Inno Setup 6
; (https://jrsoftware.org/isdl.php). Phase 26. build_exe.bat runs it automatically when Inno Setup is installed and
; writes dist\Rangvo-Setup-<version>.exe.
; * Phase 77: the display name is Rangvo; the AppId and the data folders stay, so an installed copy is upgraded in
;   place (Inno keeps its folder) and nothing is lost. The old "Universal Downloader Pro" shortcuts are removed.
; * 7 Dec 2026: the program file is Rangvo.exe (it was UniversalDownloaderPro.exe – removed on update; the app points
;   its own links at the new file the first time it starts).
;
; * Installs for the current Windows user only (no administrator rights needed), into
;   %LOCALAPPDATA%\Programs\Rangvo (an earlier copy: its own folder) – the same "per user" way the app registers itself
;   with the browsers, "Start with Windows" and the magnet / .torrent links.
; * The uninstaller first runs "Rangvo.exe --cleanup", which removes those registry entries
;   (browser link, start with Windows, magnet / .torrent). Your downloads, settings and library are kept.
; * Phase 74: the feature packs – a preset (Everything, Reader & PDF, Media, Creator) or your own ticks. The choice is
;   written to {app}\packs.ini and applied when the app starts (then renamed packs.ini.applied). The program itself
;   has every pack's code; what a smaller choice saves is the engines it never downloads (FFmpeg ~100 MB, the Player
;   engine ~30 MB, speech models ~145 MB) and the pages you don't use. Change it later in Settings → Features &
;   engines, or by running this installer again.

#define AppName "Rangvo"
#define AppVersion "2.68.0"
#define AppExe "Rangvo.exe"

[Setup]
AppId={{6B8E2A41-3C55-4E8B-9D3A-0F5C2B7D9E11}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Tanmoy Khatua
AppPublisherURL=https://github.com/rangvo/rangvo
AppSupportURL=https://github.com/rangvo/rangvo/issues
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
; (Phase 77: an earlier copy's Start-menu folder was "Universal Downloader Pro" – Inno would reuse it; the new name)
UsePreviousGroup=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; (1 Jan 2027: no question "for me or for all users" at the start – Rangvo is installed for one user)
PrivilegesRequiredOverridesAllowed=commandline
OutputDir=..\dist
; (scripts\make_setup.py gives the file the release's name: Rangvo-0.9.1-preview-setup.exe)
OutputBaseFilename=Rangvo-Setup-{#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoVersion={#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
LZMAUseSeparateProcess=yes
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Types]
Name: "everything"; Description: "Everything"
Name: "readerpdf"; Description: "Reader & PDF (books, PDF tools, OCR)"
Name: "media"; Description: "Media (downloads, player, converter)"
Name: "creator"; Description: "Creator (media + video editor)"
Name: "custom"; Description: "Custom – tick what you want"; Flags: iscustom

[Components]
Name: "core"; Description: "Core (always)"; Types: everything readerpdf media creator custom; Flags: fixed
Name: "downloader"; Description: "Downloader – downloads, Link Grabber, Find Files"; Types: everything media creator
Name: "player"; Description: "Player – videos, music, TV, casting"; Types: everything media creator; ExtraDiskSpaceRequired: 31457280
Name: "reader"; Description: "Reader – books, PDFs, comics"; Types: everything readerpdf
Name: "pdf"; Description: "PDF Tools – edit, convert, OCR, sign, scan"; Types: everything readerpdf
Name: "converter"; Description: "Converter – videos, songs and images in bulk"; Types: everything media creator; ExtraDiskSpaceRequired: 104857600
Name: "editor"; Description: "Video editor"; Types: everything creator; ExtraDiskSpaceRequired: 152043520

[InstallDelete]
; (every run of the installer writes the choice afresh)
Type: files; Name: "{app}\packs.ini"
; (Phase 77: the shortcuts of the old name)
Type: files; Name: "{autodesktop}\Universal Downloader Pro.lnk"
Type: filesandordirs; Name: "{autoprograms}\Universal Downloader Pro"
; (7 Dec 2026: the program file of the old name)
Type: files; Name: "{app}\UniversalDownloaderPro.exe"

[INI]
Filename: "{app}\packs.ini"; Section: "packs"; Key: "core"; String: "1"
Filename: "{app}\packs.ini"; Section: "packs"; Key: "downloader"; String: "1"; Components: downloader
Filename: "{app}\packs.ini"; Section: "packs"; Key: "player"; String: "1"; Components: player
Filename: "{app}\packs.ini"; Section: "packs"; Key: "reader"; String: "1"; Components: reader
Filename: "{app}\packs.ini"; Section: "packs"; Key: "pdf"; String: "1"; Components: pdf
Filename: "{app}\packs.ini"; Section: "packs"; Key: "converter"; String: "1"; Components: converter
Filename: "{app}\packs.ini"; Section: "packs"; Key: "editor"; String: "1"; Components: editor

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\Rangvo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Phase 99: the shortcuts carry the app's Windows ID, so notifications are labelled "Rangvo"
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "UniversalDownloaderPro"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; AppUserModelID: "UniversalDownloaderPro"

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; (removes the app's registry entries before its files go)
Filename: "{app}\{#AppExe}"; Parameters: "--cleanup"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "RangvoCleanup"

[UninstallDelete]
; (Phase 74: the packs chosen in the installer, and the copy the app renamed after applying it)
Type: files; Name: "{app}\packs.ini"
Type: files; Name: "{app}\packs.ini.applied"
Type: filesandordirs; Name: "{app}\engines"
; (31 Dec 2026: "Update Rangvo" changes these folders over by itself – what it brought goes, too)
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\_update"
Type: files; Name: "{app}\files.json"

[Code]
// 1 Jan 2027: removed while Rangvo still runs (often only beside the clock), Windows keeps every file in use and says nothing.
// So the uninstaller asks for it to be closed first; without a window to ask in, it stops and removes nothing.
function StillRunning(): Boolean;
var
  F: TFileStream;
  P: String;
begin
  Result := False;
  P := ExpandConstant('{app}\{#AppExe}');
  if FileExists(P) then
    try
      F := TFileStream.Create(P, fmOpenReadWrite or fmShareExclusive);
      F.Free;
    except
      Result := True;
    end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  while Result and StillRunning() do
    Result := SuppressibleMsgBox('Rangvo is still running.' + #13#10#13#10 + 'Please close it first. If you don''t see its window: right-click its icon beside the clock, then Exit. After that, click Retry.',
      mbInformation, MB_RETRYCANCEL, IDCANCEL) = IDRETRY;
end;
