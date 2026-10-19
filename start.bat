@echo off
rem Margin Mate - Windows launcher. Double-click it.
rem The first run builds a private Python environment and installs what the app
rem needs (a few minutes); every run after that just opens the app.
title Margin Mate
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo First run - setting up Margin Mate...
  rem 3.13 specifically: some dependencies have no wheels for newer versions yet.
  py -3.13 -m venv .venv
  if errorlevel 1 (
    echo.
    echo Python 3.13 is needed. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" in the installer, then run this again.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Installing failed - the messages above say why.
    pause
    exit /b 1
  )
)

echo Starting Margin Mate...
".venv\Scripts\python.exe" app.py
if errorlevel 1 pause
