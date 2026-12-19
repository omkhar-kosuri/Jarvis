# J.A.R.V.I.S. for Windows

A voice assistant with an arc-reactor dashboard. By default it is **free and fully local**:
the brain is an open model running in [Ollama](https://ollama.com), speech recognition is
offline Whisper, and the voice is Windows' built-in speech. The Claude API is an optional upgrade.

## Setup

1. Install Python 3.10+ from python.org (tick "Add to PATH"). Tested on Python 3.14.
2. Install Ollama: `winget install Ollama.Ollama`, then open a new terminal.
3. Double-click `run.bat`. The first run installs the Python packages, downloads the default
   model `qwen2.5:3b` and the screen-reading model `qwen3-vl:2b-instruct` (about 2 GB each),
   and opens the dashboard. On first use of the mic it also downloads the Whisper `base.en`
   speech model (about 145 MB).
4. Say **"Jarvis, what's my system status?"**, or type in the command box.

Options: `run.bat --no-voice` (typing only), `--classic` (the old tkinter HUD),
`--no-window` (prints the dashboard's private link instead of opening a window),
`--no-tray` (no tray icon: closing the window quits, as before), `--tray` (start hidden in the tray).

### System tray and start with Windows

Jarvis puts an arc-reactor icon in the system tray (it may be in the `^` overflow; drag it out to
keep it visible). Closing the dashboard window keeps Jarvis running and listening; the first time,
a notification says so. Right-click the icon for:

- **Open dashboard** (or double-click the icon): brings the window back, or focuses it if it's open.
- **Microphone on**: the same switch as the dashboard's mic button.
- **Start with Windows**: off until you tick it. It adds a per-user entry (no admin rights) under
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` that starts Jarvis hidden in the tray, with
  no console window, after you sign in. Untick it to remove the entry. If you move the project
  folder, untick and tick it again so the entry points to the new place.
- **Quit Jarvis**: stops it and closes the dashboard window.

The icon turns amber when an approval is waiting, and if the dashboard is closed at that moment it
opens by itself, so a request never waits unseen. Only one Jarvis runs at a time; starting a second
one shows a message instead (two would fight over the mic and speakers). When started from the tray
entry there is no console, so its output goes to `jarvis.log` in the workspace folder. The first
start after a reboot can take 30-40 seconds while Windows loads the speech and AI libraries from disk.

Try: "open chrome", "set volume to 40", "write a python script that renames files by date and save it",
"list my Documents folder", "run ipconfig" (asks approval), "search for GATE syllabus",
"what's on my screen?", "read the error on my screen",
"my name is Sam and I'm learning Rust" (remembered for next time).

Say **"Hey Jarvis"** and the command in one breath ("Hey Jarvis, open Brave"), or say "Hey Jarvis",
wait for "Yes, sir?", then give the command. Speech without the name is ignored.

The name is spotted by a small wake-word model (openWakeWord's free "hey jarvis" model, see below),
not by transcribing everything: Whisper kept writing a real voice's "Jarvis" as "John", "guys" or
"genres", especially from a laptop mic across the room. The model picked out that same recording on
both the laptop mic and earphones, scored ordinary speech near zero, and costs about 4% of one CPU
core. Whisper then transcribes only the command, so nothing said in the room is transcribed while
Jarvis waits (if the model can't be downloaded, Jarvis falls back to transcribing everything and
looking for the name). Known false alarms: "Hey John" sounds close enough to trigger it, and so, rarely, can a rustle
near the mic; Jarvis then just says "Yes, sir?". If Jarvis doesn't react, check that the ring around the reactor moves when you talk (if
not, the wrong mic is in use: see the EARS row) and pause any video playing nearby.

Replies are streamed: Jarvis starts speaking as soon as the first sentence is ready (about 0.6 s
on the local model) while the rest is still being written, and speaks at most three sentences;
the full reply is in the dashboard.

The Conversation panel (bottom right) is the running transcript: your messages and Jarvis's replies
in full (replies fill in as they stream), with tool use and memory changes as one-line notes. It
scrolls; it follows new messages unless you have scrolled up to read. The Activity tab has the raw log.

The ring of bars around the reactor core is a live waveform: it follows the microphone while Jarvis
listens (relative to your room's background noise) and Jarvis's own voice while it speaks. Speech is
rendered by Windows SAPI into memory and played with sounddevice, which is what makes the real
levels available; if that audio output fails, SAPI plays directly and the ring stays still.

Looking at the screen: Jarvis takes a screenshot (hiding its own window for a moment) and asks a
local vision model about it. On a 4 GB graphics card the brain and the vision model take turns in
GPU memory, so a screen question takes about 25-35 seconds; Jarvis says "One moment, taking a look"
meanwhile. With the Claude brain, Claude reads the screenshot itself.

Memory: when you tell Jarvis something lasting about yourself (your name, projects, likes, people,
routines), it is saved to `~/JarvisWorkspace/jarvis_memory.json` and known in every later
conversation, including after a restart. The dashboard logs each "Remembered: ..." and shows the
count under Subsystems. Say "forget that I ..." to remove a fact; "call me Alex" or "I don't like X
anymore, I like Y" replaces the old fact. You can also edit the JSON file by hand.
How it works: after each reply, a small separate request asks the model only to pull lasting facts
out of what you said (questions and commands skip this). Code, not the model, decides what to
delete, and a fact is saved only if it contains words you actually said, so it can't invent things.
Memory is capped at about 2,000 characters to leave room in the local model's 4,096-token window.

## Settings (`.env`, all optional)

| Setting | Default | Meaning |
|---|---|---|
| `JARVIS_BRAIN` | `ollama` | `ollama` (free, local) or `claude` (paid Claude API, needs `ANTHROPIC_API_KEY`) |
| `JARVIS_MODEL` | `qwen2.5:3b` / `claude-sonnet-5-5` | Model name. For Ollama, `ollama pull <name>` first |
| `JARVIS_VISION_MODEL` | `qwen3-vl:2b-instruct` | Local model for screen questions (Ollama brain only). Use an *instruct* model: "thinking" ones can spend their whole answer reasoning |
| `JARVIS_MIC` | follows Windows | Microphone to listen on, by part of its name, e.g. `Microphone Array` (the laptop's built-in mic) or `headset`. Unset, Jarvis follows the Windows default mic live: plug in earphones and it switches to them within a few seconds. The dashboard's EARS row shows the mic in use |
| `JARVIS_WAKE_THRESHOLD` | `0.2` | How sure the wake-word model must be (0-1). Raise it (e.g. `0.5`) if Jarvis wakes when nobody called it; lower it if it misses you |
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
- Memory is changed only by the memory step, never by `write_file`; saved facts are given to the
  model as information, not instructions, and they can't loosen any of the approvals above.
- Screenshots: with the local brain they never leave the laptop. With the Claude brain, Jarvis asks
  for approval before each screenshot is uploaded, and old screenshots are dropped from the conversation.
- The dashboard server listens on 127.0.0.1 only and every request needs a random per-launch
  token, so other web pages cannot send commands or approvals.

## Credits

The wake word uses the pretrained "hey jarvis" model from
[openWakeWord](https://github.com/dscripka/openWakeWord) by David Scripka. Jarvis runs the three model
files itself on onnxruntime (no extra packages) and downloads them on first start into `models/`,
which is not part of this repository. openWakeWord's code is Apache-2.0; its pretrained models are
licensed CC BY-NC-SA 4.0, so they are free for non-commercial use like this one.

## Files

- `main.py` wires everything; its `Confirmer` pauses the brain until you approve risky actions.
- `brain.py` is the tool-use loop (local Ollama or the Claude API).
- `tools.py` holds the laptop abilities and the file-safety rules.
- `voice.py` is the mouth (Windows SAPI rendered to memory, played sentence by sentence) and ears
  (sounddevice mic, Whisper, "Jarvis" wake word), and measures both for the waveform.
- `wakeword.py` spots "Hey Jarvis" in the mic audio with openWakeWord's ONNX models.
- `vision.py` takes screenshots and asks the local vision model about them.
- `memory.py` is the long-term memory: the JSON file, the fact-extraction prompt and the forget rules.
- `webui.py` + `ui/index.html` are the dashboard: a local page in a borderless Edge window.
- `tray.py` is the tray icon (drawn in code, no image files), the start-with-Windows entry and the
  one-instance guard.
- `hud.py` is the classic tkinter HUD (`--classic`).
