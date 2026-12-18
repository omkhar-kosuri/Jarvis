# J.A.R.V.I.S. for Windows

1. Install Python 3.10+ from python.org (tick "Add to PATH").
2. Double-click `run.bat`. First run installs everything and opens `.env`: paste your Anthropic API key, save, run again.
3. Say **"Jarvis, what's my system status?"** or type in the box. `run.bat --no-voice` for typing only.

Try: "open chrome", "set volume to 40", "write a python script that renames files by date and save it",
"list my Documents folder", "run ipconfig" (asks approval), "search for GATE syllabus".

Safety: reads files under your home folder only; writes only to `~/JarvisWorkspace`; shell commands and unknown programs need your approval (button, typing yes, or saying yes).
Voice recognition uses Google's free web recognizer (audio snippets go online); replies use offline Windows voices. For a British voice install "Microsoft George" in Windows Settings > Time & language > Speech.

Files: main.py (wiring), brain.py (Claude + tool loop), tools.py (laptop abilities), voice.py (wake word + speech), hud.py (interface).
