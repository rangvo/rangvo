@echo off
setlocal
cd /d "%~dp0"
title Rangvo - Setup
echo.
echo  ==============================================
echo    Rangvo - one-time setup
echo  ==============================================
echo.

set "PY="
rem Prefer Python 3.13 / 3.12 / 3.11: torrents (libtorrent) have no Python 3.14 version yet
for %%V in (3.13 3.12 3.11) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
    )
)
if defined PY goto :havepy
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3"
    goto :havepy
)
python -c "import sys" >nul 2>nul
if not errorlevel 1 (
    set "PY=python"
    goto :havepy
)
echo  [!] Python was not found.
echo      Install Python 3.13 from https://www.python.org/downloads/
echo      and tick "Add python.exe to PATH" during installation.
pause
exit /b 1

:havepy
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo  [!] Python 3.10 or newer is required.
    pause
    exit /b 1
)
set "TORRENT_OK=1"
%PY% -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)"
if errorlevel 1 set "TORRENT_OK="
if not defined TORRENT_OK (
    echo  [i] Torrent downloads need Python 3.11, 3.12 or 3.13 - everything else works.
    echo      To get torrents: install Python 3.13 from https://www.python.org/downloads/
    echo      and run setup.bat again. It switches to it automatically.
    echo.
)

rem An environment made earlier with Python 3.14 can't do torrents: rebuild it with the Python found above
if defined TORRENT_OK if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)"
    if errorlevel 1 (
        echo  [i] The app's environment was made with a Python version that can't do torrents.
        echo      Rebuilding it with the right Python - this takes a few minutes...
        rmdir /s /q ".venv"
        if exist ".venv" (
            echo  [!] Couldn't delete the old environment - close Rangvo and run setup.bat again.
            pause
            exit /b 1
        )
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo  Creating virtual environment...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo  [!] Could not create the virtual environment.
        pause
        exit /b 1
    )
)

echo  Installing / updating packages (first time takes a few minutes)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
rem Phase 26: the tested package versions (constraints.txt) - set UDP_UPGRADE=1 to move to newer ones on purpose
set "PINS=-c constraints.txt"
if defined UDP_UPGRADE set "PINS=--upgrade"
".venv\Scripts\python.exe" -m pip install %PINS% -r requirements.txt
if errorlevel 1 (
    echo  [!] Package installation failed. Check your internet connection and run setup.bat again.
    pause
    exit /b 1
)

rem video and gallery sites change often: these two are always brought up to date
".venv\Scripts\python.exe" -m pip install --upgrade "yt-dlp[default]" gallery-dl

echo.
echo  Installing the handwriting reader for OCR ^(optional, about 60-90 MB, works offline^)...
".venv\Scripts\python.exe" -m pip install %PINS% -r requirements-handwriting.txt
if errorlevel 1 goto :hwskip
".venv\Scripts\python.exe" -m pip install %PINS% --no-deps "rapidocr>=3.4"
if errorlevel 1 goto :hwskip
goto :hwdone
:hwskip
echo  [i] Skipped - printed-text OCR still works. Run setup.bat again later for handwriting.
:hwdone
echo  Installing USB token support for digital signatures ^(optional, small^)...
".venv\Scripts\python.exe" -m pip install %PINS% "python-pkcs11>=0.7"
if errorlevel 1 echo  [i] Skipped - signing with a .pfx file or your own certificate still works.
rem One OpenCV only: an earlier setup also installed "opencv-python" (same cv2 folder as the headless one)
".venv\Scripts\python.exe" -m pip show opencv-python >nul 2>nul
if not errorlevel 1 (
    echo  Removing the duplicate OpenCV package...
    ".venv\Scripts\python.exe" -m pip uninstall -y opencv-python >nul
    ".venv\Scripts\python.exe" -m pip install --force-reinstall --no-deps "opencv-python-headless>=4.8,<5" >nul
)

if not exist "bin\ffmpeg.exe" (
    echo.
    echo  Downloading FFmpeg with NVIDIA / Intel / AMD GPU support ^(optional, about 100 MB^)...
    powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\get_ffmpeg.ps1"
    if errorlevel 1 echo  [i] Skipped - the built-in FFmpeg ^(CPU only^) will be used.
)

if not exist "bin\libmpv-2.dll" (
    echo.
    echo  Downloading the mpv player engine ^(about 30 MB: equalizer, subtitles, DVD, filters^)...
    ".venv\Scripts\python.exe" -m udp.mpv_setup
    if errorlevel 1 echo  [i] Skipped - the Player will use its basic engine. Run setup.bat again later.
)

echo.
echo  Setup complete. Start the app with run.bat
echo  (Optional) build a stand-alone .exe with build_exe.bat
echo.
pause
