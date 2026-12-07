@echo off
rem Started by the browser (native messaging) when the extension talks to the app - see udp\native_host.py
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" %*
