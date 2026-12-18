"""Tools Jarvis can use to act on the laptop.

Safety model:
- Files can be read/listed anywhere under your home folder (minus secret folders).
- Files can only be WRITTEN inside the Jarvis workspace (~/JarvisWorkspace).
- Shell commands and launching unknown programs always ask you to confirm first.
"""
import datetime
import os
import platform
import subprocess
import urllib.parse
import webbrowser
from pathlib import Path

import psutil

from memory import Memory

HOME = Path.home().resolve()
WORKSPACE = Path(os.environ.get("JARVIS_WORKSPACE", HOME / "JarvisWorkspace")).expanduser().resolve()
WORKSPACE.mkdir(parents=True, exist_ok=True)
MEMORY_FILE = WORKSPACE / "jarvis_memory.json"

BLOCKED_PARTS = {".ssh", ".aws", ".gnupg", ".kube", "appdata"}
MAX_READ = 20000
# cmd.exe tools print in the OEM code page (cp437/cp850), not the ANSI one Python assumes.
_CONSOLE_ENCODING = "oem" if os.name == "nt" else None

KNOWN_APPS = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "command prompt": "cmd.exe",
    "terminal": "wt.exe",
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
    "firefox": "firefox.exe",
    "vscode": "code",
    "vs code": "code",
    "spotify": "spotify.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
}

TOOL_SCHEMAS = [
    {
        "name": "get_system_info",
        "description": "Returns the current time, date, CPU, RAM, disk and battery of this laptop. You do not know any of these yourself: ALWAYS call this tool for questions about the time, date, battery, charging, CPU, memory or disk.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "open_app",
        "description": "Open an application on the laptop by name (e.g. 'notepad', 'chrome', 'vscode', 'calculator').",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "open_url",
        "description": "Open a website in the default browser.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "web_search",
        "description": "Open a Google search for a query in the default browser.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "set_volume",
        "description": "Set the system master volume, 0 to 100.",
        "input_schema": {
            "type": "object",
            "properties": {"percent": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["percent"],
        },
    },
    {
        "name": "list_dir",
        "description": "List files in a folder under the user's home directory.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Folder path; relative paths resolve inside the Jarvis workspace."}},
            "required": ["path"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file under the user's home directory (first 20000 characters).",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a text file inside the Jarvis workspace folder. Use for code, notes, scripts.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the workspace."},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "look_at_screen",
        "description": "Your eyes: takes a screenshot of the user's screen right now and answers a question about it. You CAN see the screen through this tool, so never say you can't. Use it for anything about what is on the screen: 'can you see my screen', 'what's on my screen', 'read this error', 'what app is open', 'summarise this page'. Pass the user's question.",
        "input_schema": {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "What to find out from the screenshot."}},
            "required": ["question"],
        },
    },
    {
        "name": "run_command",
        "description": "Run a Windows shell command (cmd). The user must approve every command. Working directory is the Jarvis workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
]


def _resolve(path: str, must_be_in_workspace: bool = False) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = WORKSPACE / p
    p = p.resolve()
    if must_be_in_workspace:
        if p != WORKSPACE and WORKSPACE not in p.parents:
            raise PermissionError(f"Writes are only allowed inside {WORKSPACE}")
    else:
        if p != HOME and HOME not in p.parents:
            raise PermissionError("Only files under your home folder are accessible.")
        if any(part.lower() in BLOCKED_PARTS for part in p.parts):
            raise PermissionError("That location is protected.")
    return p


def get_system_info():
    now = datetime.datetime.now()
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(str(HOME.anchor or "/"))
    bat = psutil.sensors_battery()
    out = {
        "time": now.strftime("%A %d %B %Y, %I:%M %p"),
        "os": f"{platform.system()} {platform.release()}",
        "cpu_percent": psutil.cpu_percent(interval=0.3),
        "ram_percent": mem.percent,
        "disk_percent": disk.percent,
    }
    if bat:
        out["battery_percent"] = round(bat.percent)
        out["charging"] = bat.power_plugged
    return out


def open_app(name, confirm):
    key = name.strip().lower()
    target = KNOWN_APPS.get(key)
    if target is None:
        if not confirm(f"Launch '{name}'?"):
            return "User declined."
        target = name
    try:
        os.startfile(target)  # Windows only
    except AttributeError:
        subprocess.Popen(["xdg-open", target])
    except OSError as e:
        return f"Could not open {name}: {e}"
    return f"Opened {name}."


def open_url(url):
    if not urllib.parse.urlparse(url).scheme:
        url = "https://" + url
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        return "Only http/https links are allowed."
    webbrowser.open(url)
    return f"Opened {url}."


def web_search(query):
    webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(query))
    return f"Searching for {query}."


def set_volume(percent):
    percent = max(0, min(100, percent))
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities
    except ImportError as e:
        return f"Volume control unavailable: {e}"
    # Tools run on the brain's worker thread, which has no COM apartment of its own.
    comtypes.CoInitialize()
    try:
        speakers = AudioUtilities.GetSpeakers()
        if hasattr(speakers, "EndpointVolume"):  # pycaw 2024+
            vol = speakers.EndpointVolume
        else:  # older pycaw returned a raw IMMDevice
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume

            iface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            vol = cast(iface, POINTER(IAudioEndpointVolume))
        vol.SetMasterVolumeLevelScalar(percent / 100.0, None)
        if percent > 0:
            vol.SetMute(0, None)
        return f"Volume set to {percent} percent."
    except Exception as e:
        return f"Volume control unavailable: {e}"
    finally:
        vol = speakers = None  # release COM pointers before uninitialising
        comtypes.CoUninitialize()


def list_dir(path):
    p = _resolve(path)
    if not p.is_dir():
        return "Not a folder."
    items = []
    for child in sorted(p.iterdir())[:200]:
        items.append(("[dir] " if child.is_dir() else "") + child.name)
    return "\n".join(items) or "(empty)"


def read_file(path):
    p = _resolve(path)
    if not p.is_file():
        return "Not a file."
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:MAX_READ]
    except OSError as e:
        return f"Read failed: {e}"


def write_file(path, content):
    p = _resolve(path, must_be_in_workspace=True)
    if p.parent == MEMORY_FILE.parent and p.name.lower().startswith(MEMORY_FILE.stem.lower()):
        return "Denied: memory is changed only with the remember and forget tools."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} characters to {p}"


def run_command(command, confirm):
    if not confirm(f"Run command: {command}"):
        return "User declined."
    try:
        r = subprocess.run(
            command, shell=True, cwd=WORKSPACE, capture_output=True, timeout=60,
            stdin=subprocess.DEVNULL,  # a command waiting for input must not hang Jarvis
            text=True, encoding=_CONSOLE_ENCODING, errors="replace",
        )
    except subprocess.TimeoutExpired:
        return "Command timed out after 60 seconds."
    out = (r.stdout + r.stderr).strip()
    return f"exit code {r.returncode}\n{out[:4000]}"


MEMORY = Memory(MEMORY_FILE)


def run_tool(name, args, confirm):
    """Dispatch a tool call; always returns a string."""
    try:
        if name == "get_system_info":
            return str(get_system_info())
        if name == "open_app":
            return open_app(args["name"], confirm)
        if name == "open_url":
            return open_url(args["url"])
        if name == "web_search":
            return web_search(args["query"])
        if name == "set_volume":
            return set_volume(int(args["percent"]))
        if name == "list_dir":
            return list_dir(args["path"])
        if name == "read_file":
            return read_file(args["path"])
        if name == "write_file":
            return write_file(args["path"], args["content"])
        if name == "run_command":
            return run_command(args["command"], confirm)
        if name == "look_at_screen":
            from vision import ask_local_vision, capture_screen

            return ask_local_vision(capture_screen(), args.get("question") or "What is on the screen?")
        return f"Unknown tool {name}"
    except PermissionError as e:
        return f"Denied: {e}"
    except Exception as e:
        return f"Tool error: {e}"
