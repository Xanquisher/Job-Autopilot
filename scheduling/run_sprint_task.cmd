@echo off
REM Daily all-day sprint (Task Scheduler "JobAutoApplySprint", 06:30 daily, runs until 23:30).
REM Edit REPO and PYTHON for your machine.
set PYTHONIOENCODING=utf-8
set REPO=C:\path\to\job-autopilot
set PYTHON=python
set PATH=%USERPROFILE%\.local\bin;%PATH%
cd /d "%REPO%"
"%PYTHON%" tools\apply_agent\sprint.py --until 23:30 >> "%REPO%\logs\sprint_task.log" 2>&1
