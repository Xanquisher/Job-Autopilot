@echo off
REM Scheduled auto-apply run (Windows Task Scheduler "JobAutoApply", every 2 hours). See workflows\auto_apply.md
REM Edit REPO and PYTHON for your machine.
set PYTHONIOENCODING=utf-8
set REPO=C:\path\to\job-autopilot
set PYTHON=python
set PATH=%USERPROFILE%\.local\bin;%PATH%
cd /d "%REPO%"
"%PYTHON%" tools\apply_agent\run_apply.py --limit 5 --timeout-min 100 >> "%REPO%\logs\task_output.log" 2>&1
