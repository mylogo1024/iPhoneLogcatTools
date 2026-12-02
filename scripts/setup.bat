@echo off
set "ROOT=%~dp0.."
where python >nul 2>nul
if %errorlevel%==0 (
  python "%ROOT%\scripts\bootstrap.py" --install-only
) else (
  py -3 "%ROOT%\scripts\bootstrap.py" --install-only
)
