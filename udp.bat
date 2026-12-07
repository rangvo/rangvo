@echo off
rem Rangvo from the command line - see API.md.  Example:  udp add https://example.com/file.zip --folder D:\Downloads
setlocal
if exist "%~dp0Rangvo.exe" goto exe
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" --cli %*
exit /b %errorlevel%
:exe
"%~dp0Rangvo.exe" --cli %*
exit /b %errorlevel%
