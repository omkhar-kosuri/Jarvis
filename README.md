# J.A.R.V.I.S. for Windows

A voice assistant with an arc-reactor dashboard. By default it is **free and fully local**:
the brain is an open model running in [Ollama](https://ollama.com), speech recognition is
offline Whisper, and the voice is Windows' built-in speech. The Claude API is an optional upgrade.

## Setup

1. Install Python 3.10+ from python.org (tick "Add to PATH"). Tested on Python 3.14.
2. Install Ollama: `winget install Ollama.Ollama`, then open a new terminal.
3. Double-click `run.bat`. The first run installs the Python packages, downloads the default
   model `qwen2.5:3b` (about 2 GB), and opens the dashboard. On first use of the mic it also
   downloads the Whisper `base.en` speech model (about 145 MB).
4. Say **"Jarvis, what's my system status?"**, or type in the command box.

Options: `run.bat --no-voice` (typing only), `--classic` (the old tkinter HUD),
`--no-window` (prints the dashboard's private link instead of opening a window).
Closing the dashboard window quits Jarvis.

Try: "open chrome", "set volume to 40", "write a python script that renames files by date and save it",
"list my Documents folder", "run ipconfig" (asks approval), "search for GATE syllabus".

## Settings (`.env`, all optional)

| Setting | Default | Meaning |
|---|---|---|
| `JARVIS_BRAIN` | `ollama` | `ollama` (free, local) or `claude` (paid Claude API, needs `ANTHROPIC_API_KEY`) |
| `JARVIS_MODEL` | `qwen2.5:3b` / `claude-sonnet-5-5` | Model name. For Ollama, `ollama pull <name>` first |
| `JARVIS_WHISPER_MODEL` | `base.en` | Speech model: `tiny.en` is faster, `small.en` more accurate |
| `JARVIS_USER_TITLE` | `sir` | How Jarvis addresses you |
| `JARVIS_WORKSPACE` | `~/JarvisWorkspace` | The only folder Jarvis may write to |
| `JARVIS_DEBUG` | off | Set to `1` to print everything the microphone transcribes |

Both brains go through the same Anthropic Messages API code: Ollama serves that API locally
(the same mechanism as `ollama launch claude`), so switching is just a setting.

## Safety

- Reads files under your home folder only (`.ssh`, `.aws`, `.gnupg`, `.kube` and `AppData` are blocked).
- Writes only inside `~/JarvisWorkspace`.
- Shell commands and unknown programs wait for your approval: the dashboard's APPROVE button,
  typing "yes", or saying "yes". No answer in 45 seconds means no. Any negative word wins
  ("no, don't do it" is a no), and speech that overlaps Jarvis's own voice is ignored, so it
  cannot approve itself.
- The dashboard server listens on 127.0.0.1 only and every request needs a random per-launch
  token, so other web pages cannot send commands or approvals.

## Files

- `main.py` wires everything; its `Confirmer` pauses the brain until you approve risky actions.
- `brain.py` is the tool-use loop (local Ollama or the Claude API).
- `tools.py` holds the laptop abilities and the file-safety rules.
- `voice.py` is the mouth (Windows SAPI) and ears (sounddevice mic, Whisper, "Jarvis" wake word).
- `webui.py` + `ui/index.html` are the dashboard: a local page in a borderless Edge window.
- `hud.py` is the classic tkinter HUD (`--classic`).
