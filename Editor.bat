@echo off
rem Drop a ProRes, a Dolby Vision XML, or both onto this file - or just
rem double-click it. The editor opens in your default browser.
rem
rem Change these three in Notepad if you need to (keep them when you update):
rem   DVSHOT_PORT          the page's address, http://127.0.0.1:8765/
rem                        If another program has it, the next free one is used.
rem   DVSHOT_QUIT_MINUTES  quit by itself after this many minutes with no tab
rem                        open (0 = never). Unsaved edits keep it running,
rem                        unless "Auto-save project when idle" is ticked in
rem                        Settings.
rem   DVSHOT_STARTUP_LOG   1 = write start-up problems, port changes and quits
rem                        to %%LOCALAPPDATA%%\dvshot\launch.log (0 = write
rem                        nothing). It can name your files; it stays on this PC.
if not defined DVSHOT_PORT set DVSHOT_PORT=8765
if not defined DVSHOT_QUIT_MINUTES set DVSHOT_QUIT_MINUTES=10
if not defined DVSHOT_STARTUP_LOG set DVSHOT_STARTUP_LOG=0
cd /d "%~dp0"
where pythonw >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3 and tick "Add python.exe to PATH".
  pause
  exit /b 1
)
start "" pythonw -m dvshot.launch %*
