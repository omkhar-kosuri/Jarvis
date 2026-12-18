@echo off
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up...
  python -m venv .venv || (echo Python 3.10+ is required. Install from python.org & pause & exit /b 1)
  call .venv\Scripts\activate
  python -m pip install --upgrade pip
  pip install -r requirements.txt
) else (
  call .venv\Scripts\activate
)
if not exist .env (
  copy .env.example .env >nul
  echo Edit .env and paste your ANTHROPIC_API_KEY, then run this again.
  notepad .env
  exit /b
)
python main.py %*
