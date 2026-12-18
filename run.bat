@echo off
setlocal
cd /d "%~dp0"

rem ---- 1. Python environment (installs again whenever requirements.txt changes, or after a failed install) ----
if not exist .venv\Scripts\python.exe (
  echo First run: creating the Python environment...
  python -m venv .venv || (echo Python 3.10+ is required. Install it from python.org and tick "Add to PATH". & pause & exit /b 1)
)
fc /b requirements.txt .venv\.installed >nul 2>&1 || (
  echo Installing requirements...
  .venv\Scripts\python.exe -m pip install --upgrade pip >nul
  .venv\Scripts\python.exe -m pip install -r requirements.txt || (echo. & echo Installing requirements failed - see the error above. & pause & exit /b 1)
  copy /y requirements.txt .venv\.installed >nul
)

rem ---- 2. Settings (optional: the free local brain needs no key) ----
if not exist .env copy .env.example .env >nul

rem ---- 3. Free local brain: make sure Ollama and the default model are there ----
findstr /r /c:"^ *JARVIS_BRAIN *= *claude" .env >nul && goto run
where ollama >nul 2>&1 || (
  echo.
  echo Ollama ^(the free local AI^) is not installed. Install it with:
  echo     winget install Ollama.Ollama
  echo then open a new terminal and run this again. Or set JARVIS_BRAIN=claude in .env to use the Claude API.
  pause & exit /b 1
)
findstr /r /c:"^ *JARVIS_MODEL" .env >nul && goto vision
ollama list | findstr /i /c:"qwen2.5:3b" >nul || (
  echo Downloading the default local model qwen2.5:3b ^(about 2 GB, one time only^)...
  ollama pull qwen2.5:3b || (echo Model download failed. & pause & exit /b 1)
)

:vision
rem The screen-reading model is optional: without it Jarvis runs, it just can't look at the screen.
findstr /r /c:"^ *JARVIS_VISION_MODEL" .env >nul && goto run
ollama list | findstr /i /c:"qwen3-vl:2b-instruct" >nul || (
  echo Downloading the screen-reading model qwen3-vl:2b-instruct ^(about 2 GB, one time only^)...
  ollama pull qwen3-vl:2b-instruct || echo Could not download it. Jarvis will run but cannot look at the screen until you run: ollama pull qwen3-vl:2b-instruct
)

:run
.venv\Scripts\python.exe main.py %*
