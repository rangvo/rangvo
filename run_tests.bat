@echo off
rem On the owner's PC this starts the script in the folder above: one test file at a time, with a report.
rem (Run in one single program, one stuck test stopped everything on 25 Dec 2026.)
if exist "%~dp0..\run_tests.bat" (
    call "%~dp0..\run_tests.bat"
    exit /b
)
rem The public copy has no script above - there the tests run here, as before.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Please run setup.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -r requirements-dev.txt
".venv\Scripts\python.exe" -m pytest tests -q
pause
