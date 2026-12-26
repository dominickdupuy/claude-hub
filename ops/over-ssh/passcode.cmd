@echo off
rem Sets the passcode of the web app. You type it; nothing shows it or keeps it in plain text.
cd /d "%USERPROFILE%\services\claude-hub" && ".venv\Scripts\python.exe" -m hub passcode
