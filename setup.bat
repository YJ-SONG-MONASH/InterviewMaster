@echo off
chcp 65001 >nul
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo Please install uv and run setup.bat again.
  pause
  exit /b 1
)
uv sync --locked --python 3.13
if errorlevel 1 goto failed
.venv\Scripts\python.exe -X utf8 -m interviewmaster --download-model
if errorlevel 1 goto failed
echo Setup complete. Run start.bat to open InterviewMaster.
exit /b 0

:failed
echo Setup failed. See the error above, then run setup.bat again.
pause
exit /b 1
