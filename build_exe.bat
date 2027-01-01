@echo off
setlocal
cd /d "%~dp0"
title Rangvo - Build EXE
if not exist ".venv\Scripts\python.exe" (
    echo Please run setup.bat first.
    pause
    exit /b 1
)
set "VPY=.venv\Scripts\python.exe"
rem 7 Dec 2026: the program is Rangvo.exe in dist\Rangvo (until then UniversalDownloaderPro) - the app moves
rem its own "start with Windows", torrent and browser links to the new name the first time it starts
set "NAME=Rangvo"
rem 9 Dec 2026: the name of the release on GitHub - the zip to attach is dist\Rangvo-%RELEASE%-windows.zip
rem 31 Dec 2026: taken from RELEASE in udp\__init__.py ("0.9.1 Preview" - 0.9.1-preview), so the two always agree
set "RELEASE="
for /f "delims=" %%v in ('%VPY% scripts\release_name.py') do set "RELEASE=%%v"
if not defined RELEASE goto :fail
rem 9 Dec 2026: a public build leaves out udp\finder_personal.py (the owner's personal-use web sources - DuckDuckGo,
rem open folders, SourceForge) and the ddgs / primp packages only it uses; Find Files then works with the free, legal
rem sources only, exactly like the GitHub copy. "build_exe.bat personal" builds the owner's own copy with them.
rem 31 Dec 2026: and the modules named in private_modules.txt, if there is such a file (pages that stay private).
rem 10 Dec 2026 (Phase 113): it also leaves out udp\photo_private.py (CodeFormer faces - non-commercial licence).
set "PERSONAL=--exclude-module udp.finder_personal --exclude-module udp.photo_private --exclude-module ddgs --exclude-module primp"
set "KIND=public build (no personal-use sources)"
if /i "%~1"=="personal" (
    set "PERSONAL=--collect-all ddgs --collect-all primp"
    set "KIND=PERSONAL build - do not share this one"
)
if exist private_modules.txt (
    if /i "%~1"=="personal" (
        for /f "eol=# usebackq" %%m in ("private_modules.txt") do call set "PERSONAL=%%PERSONAL%% --hidden-import %%m"
    ) else (
        for /f "eol=# usebackq" %%m in ("private_modules.txt") do call set "PERSONAL=%%PERSONAL%% --exclude-module %%m"
    )
)
echo Rangvo build: %KIND%
echo Installing build tools...
rem Phase 26: the tested versions from constraints.txt (no silent upgrades between builds); only yt-dlp and
rem gallery-dl are brought up to date, because the sites they read change every few weeks
rem (Phase 37: run scripts\check_components.py before a release - newer versions and known security problems)
%VPY% -m pip install -q -r requirements-dev.txt -c constraints.txt
if errorlevel 1 goto :fail
%VPY% -m pip install -q --upgrade yt-dlp gallery-dl
%VPY% -m pip install -q -r requirements-handwriting.txt -c constraints.txt
if not errorlevel 1 %VPY% -m pip install -q --no-deps "rapidocr>=3.4" -c constraints.txt
if errorlevel 1 echo [i] Handwriting OCR packages missing - the .exe will be built without it.
%VPY% -m pip install -q "python-pkcs11>=0.7" -c constraints.txt
if errorlevel 1 echo [i] python-pkcs11 missing - the .exe signs with .pfx files only (no USB tokens).

rem Phase 27: refresh the rebuild set (rebuild\*.md, MODULES.md) so the documents always match this build
%VPY% scripts\make_rebuild_docs.py
if errorlevel 1 echo [i] The rebuild documents could not be refreshed - the build continues.

rem Phase 99: the .exe's file details say "Rangvo" (Windows shows them in notifications and Task Manager)
%VPY% scripts\make_version_info.py build\version_info.txt
if errorlevel 1 echo [i] The file details could not be written - the build continues without them.

echo Building (takes 1-3 minutes)...
rem --noupx: UPX-packed programs are often flagged by antivirus programs (Phase 26)
%VPY% -m PyInstaller --noconfirm --clean --windowed --optimize 1 --noupx ^
  --name %NAME% ^
  --icon assets\icon.ico ^
  --version-file build\version_info.txt ^
  --add-data "assets;assets" ^
  --collect-all qtawesome ^
  --collect-all imageio_ffmpeg ^
  --collect-all yt_dlp ^
  --collect-all yt_dlp_ejs ^
  --collect-all py7zr ^
  --collect-all libtorrent ^
  --collect-all pymupdf ^
  --collect-all pillow_heif ^
  --collect-all rawpy ^
  --collect-all pychromecast ^
  --collect-all zeroconf ^
  --collect-all pdf2docx ^
  --collect-all docx ^
  --collect-all pptx ^
  --collect-all av ^
  --collect-all faster_whisper ^
  --collect-all ctranslate2 ^
  --collect-all tokenizers ^
  --collect-submodules fontTools ^
  --collect-all rapidocr ^
  --exclude-module tkinter --exclude-module matplotlib --exclude-module pandas --exclude-module scipy ^
  --exclude-module IPython --exclude-module pytest --exclude-module sklearn --exclude-module skimage ^
  --exclude-module gallery_dl ^
  --collect-all onnxruntime ^
  --collect-all spellchecker ^
  --collect-all kokoro_onnx ^
  --collect-all espeakng_loader ^
  --collect-all phonemizer ^
  %PERSONAL% ^
  --hidden-import openpyxl ^
  --hidden-import mpv ^
  --hidden-import qrcode ^
  --hidden-import pyzipper ^
  --hidden-import PySide6.QtPrintSupport ^
  --hidden-import readability --hidden-import lxml_html_clean ^
  --collect-submodules comtypes ^
  main.py
if errorlevel 1 goto :fail

rem Phase 37: gallery-dl (GPL-2.0 only) is its own program next to the app - never inside it (licences: PHASES.md)
echo Building the separate gallery-dl program...
%VPY% -m PyInstaller --noconfirm --clean --console --optimize 1 --noupx ^
  --name gallery-dl --distpath build\gdl\dist --workpath build\gdl\work --specpath build\gdl ^
  --collect-all gallery_dl ^
  gallery_runner\gdl_main.py
if errorlevel 1 goto :fail
xcopy /E /I /Y /Q "build\gdl\dist\gallery-dl" "dist\%NAME%\gallery-dl" >nul

rem Phase 37: the licence of the app, every third-party notice and the complete source code go with every copy
copy /Y LICENSE "dist\%NAME%\LICENSE.txt" >nul
%VPY% scripts\collect_licenses.py "dist\%NAME%\licenses"
if errorlevel 1 echo [!] The licence notices could not be collected - do not share this build before fixing it.
%VPY% scripts\make_source_zip.py "dist\%NAME%\source"
if errorlevel 1 (
    echo [!] The source package could not be made - do not share this build before fixing it.
    set "NOSHARE=1"
)

xcopy /E /I /Y /Q browser_extension "dist\%NAME%\browser_extension" >nul
copy /Y udp.bat "dist\%NAME%\udp.bat" >nul
copy /Y API.md "dist\%NAME%\API.md" >nul
%VPY% scripts\build_firefox_extension.py >nul
xcopy /E /I /Y /Q browser_extension_firefox "dist\%NAME%\browser_extension_firefox" >nul
if exist bin xcopy /E /I /Y /Q bin "dist\%NAME%\bin" >nul
if exist constraints.txt copy /Y constraints.txt "dist\%NAME%\constraints.txt" >nul
rem Phase 77: what the app keeps and sends (privacy), and the guide for testers of the 0.9 Preview
copy /Y PRIVACY.md "dist\%NAME%\PRIVACY.md" >nul
copy /Y TESTERS.md "dist\%NAME%\TESTERS.md" >nul

rem Phase 77: code signing – only when a certificate is set up (RANGVO_SIGN_PFX = the .pfx file, RANGVO_SIGN_PASS =
rem its password) and signtool.exe (Windows SDK) is found. A certificate costs money; without one this is skipped.
set "SIGNTOOL="
for /f "delims=" %%s in ('where signtool 2^>nul') do if not defined SIGNTOOL set "SIGNTOOL=%%s"
if defined RANGVO_SIGN_PFX if defined SIGNTOOL (
    echo Signing the program...
    "%SIGNTOOL%" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f "%RANGVO_SIGN_PFX%" /p "%RANGVO_SIGN_PASS%" "dist\%NAME%\%NAME%.exe"
    if errorlevel 1 echo [!] Signing failed - the program is not signed.
)

rem Phase 26: publish the SHA-256 of the program, so a copy can be checked (signed or not)
powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 'dist\%NAME%\%NAME%.exe').Hash | Out-File -Encoding ascii 'dist\%NAME%\SHA256.txt'"

rem Phase 26: an installer, if the free Inno Setup 6 is installed (https://jrsoftware.org/isdl.php)
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if defined ISCC (
    echo Building the installer...
    "%ISCC%" /Q installer\UniversalDownloaderPro.iss
    if errorlevel 1 echo [i] The installer could not be built - the program folder in dist\ still works.
    if defined RANGVO_SIGN_PFX if defined SIGNTOOL for %%f in (dist\Rangvo-Setup-*.exe) do "%SIGNTOOL%" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f "%RANGVO_SIGN_PFX%" /p "%RANGVO_SIGN_PASS%" "%%f"
    %VPY% scripts\make_winget_manifest.py
) else (
    echo [i] No installer built: install the free Inno Setup 6 to get dist\Rangvo-Setup-^<version^>.exe
)

rem 9 Dec 2026: the zip to attach to the GitHub release (the whole dist\Rangvo folder - Rangvo.exe alone does not run).
rem Only for a public build whose source package was made.
if exist "dist\%NAME%-%RELEASE%-windows.zip" del /q "dist\%NAME%-%RELEASE%-windows.zip"
if /i not "%~1"=="personal" if not defined NOSHARE (
    echo Making the release zip, this takes a few minutes...
    %VPY% scripts\make_release_zip.py "dist\%NAME%" "dist\%NAME%-%RELEASE%-windows.zip"
    if errorlevel 1 echo [!] The release zip could not be made.
)

echo Creating desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Rangvo.lnk');" ^
  "$s.TargetPath='%~dp0dist\%NAME%\%NAME%.exe';" ^
  "$s.WorkingDirectory='%~dp0dist\%NAME%';$s.Save()"

echo.
echo Done:  dist\%NAME%\%NAME%.exe   (%KIND%)
if exist "dist\%NAME%-%RELEASE%-windows.zip" echo Release zip:  dist\%NAME%-%RELEASE%-windows.zip
echo A shortcut was placed on your desktop. You can copy the whole
echo dist\%NAME% folder anywhere (e.g. C:\Program Files).
pause
exit /b 0

:fail
echo.
echo [!] Build failed - see the messages above.
pause
exit /b 1
