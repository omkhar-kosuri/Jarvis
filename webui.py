"""Dashboard HUD: a local web page (ui/index.html) shown in a borderless Edge app window.

Same interface as hud.HUD (log / set_state / show_confirm / run), plus live telemetry.
No extra dependencies: the server is the standard library, the window is Microsoft Edge
(preinstalled on Windows 10/11); without Edge the default browser is used.

Security: the server listens on 127.0.0.1 only, checks the Host header (DNS rebinding),
and every API/event request must carry a random token created at launch. Without the
token, a web page in your normal browser cannot send commands or approve anything.
"""
import collections
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psutil

UI_FILE = Path(__file__).with_name("ui") / "index.html"
PROFILE_DIR = Path(__file__).with_name(".hud-profile")  # separate Edge profile, so its window is ours

TOOL_INFO = {  # display name, needs approval
    "get_system_info": ("System status", "AUTO"),
    "open_app": ("Open app", "ASK*"),
    "open_url": ("Open website", "AUTO"),
    "web_search": ("Web search", "AUTO"),
    "set_volume": ("Set volume", "AUTO"),
    "list_dir": ("List folder", "READ"),
    "read_file": ("Read file", "READ"),
    "write_file": ("Write file", "SANDBOX"),
    "look_at_screen": ("Look at screen", "SCREEN"),
    "run_command": ("Run command", "ASK"),
}


def _jarvis_windows():
    """Top-level windows showing the dashboard (its page title), including minimised ones."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, buf, 64)
            if buf.value == "J.A.R.V.I.S.":
                found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    return found


def _find_edge():
    candidates = [
        shutil.which("msedge"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe"),
    ]
    return next((c for c in candidates if c and os.path.isfile(c)), None)


class WebHUD:
    def __init__(self, on_text, on_confirm_click, on_mic_toggle, title_name="J.A.R.V.I.S."):
        self.on_text = on_text
        self.on_confirm_click = on_confirm_click
        self.on_mic_toggle = on_mic_toggle
        self.title_name = title_name
        self.token = secrets.token_urlsafe(24)
        self.cond = threading.Condition()
        self.version = 0
        self.state = "STANDBY"
        self.mic_on = True
        self.started = time.time()
        self.log_entries = collections.deque(maxlen=200)
        self.pending = None
        self.approvals = collections.deque(maxlen=50)
        self.tool_stats = {name: {"uses": 0, "last": None} for name in TOOL_INFO}
        self.last_tool = None
        self.system = {}
        self.cpu_series = collections.deque(maxlen=40)
        self.brain = self.speaker = self.listener = None
        self.voice_enabled = False
        self.clients = 0
        self.ever_connected = False
        self.last_client_change = time.time()
        self.tray = None  # set by main.py when the tray icon is on
        self._edge_proc = None
        self._stop = threading.Event()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"

    # ----- wiring -----
    def attach(self, brain=None, speaker=None, listener=None, voice_enabled=False):
        self.brain, self.speaker, self.listener = brain, speaker, listener
        self.voice_enabled = voice_enabled
        self._changed()

    def _changed(self):
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    # ----- HUD API (thread-safe) -----
    def log(self, who, text):
        self.log_entries.append({"ts": time.time(), "who": who, "text": str(text)})
        self._changed()

    def begin_reply(self):
        """Start a JARVIS log entry that fills in while the reply streams."""
        entry = {"ts": time.time(), "who": "JARVIS", "text": "\u2026"}
        self.log_entries.append(entry)
        self._changed()
        return entry

    def update_reply(self, entry, text):
        entry["text"] = text or "\u2026"
        self._changed()

    def set_state(self, state):
        self.state = state
        if self.tray:
            self.tray.set_state("CONFIRM" if self.pending else state)
        self._changed()

    def set_mic(self, on):
        self.mic_on = bool(on)
        self.on_mic_toggle(self.mic_on)
        self._changed()

    def show_confirm(self, show, prompt=None, timeout=45):
        if show:
            kind = "COMMAND" if str(prompt).startswith("Run command") else "LAUNCH"
            self.pending = {"id": secrets.token_hex(4), "prompt": prompt or "Approve this action?",
                            "kind": kind, "since": time.time(), "timeout": timeout}
        else:
            self.pending = None
        if self.tray:
            self.tray.set_state("CONFIRM" if show else self.state)
            if show and not _jarvis_windows():  # an approval must never wait unseen in the background
                self.open_window()
                self.tray.notify(f"Approval needed: {self.pending['prompt']}")
        self._changed()

    def record_approval(self, prompt, result):
        self.approvals.appendleft({"prompt": prompt, "result": result, "ts": time.time()})
        self._changed()

    def tool_used(self, name, args, out):
        st = self.tool_stats.setdefault(name, {"uses": 0, "last": None})
        st["uses"] += 1
        st["last"] = time.time()
        self.last_tool = {"name": name, "result": str(out)[:160], "ts": time.time()}
        self.log_entries.append({"ts": time.time(), "who": "TOOL", "text": f"{name}: {str(out)[:120]}"})
        self._changed()

    # ----- snapshot sent to the page -----
    def _sample_system(self):
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(str(Path.home().anchor or "/"))
        bat = psutil.sensors_battery()
        cpu = psutil.cpu_percent(interval=None)
        self.cpu_series.append(cpu)
        freq = psutil.cpu_freq()
        self.system = {
            "cpu": cpu, "cores": psutil.cpu_count(), "ghz": round(freq.current / 1000, 1) if freq else None,
            "ram": mem.percent, "ram_used": round(mem.used / 2**30, 1), "ram_total": round(mem.total / 2**30, 1),
            "disk": disk.percent, "disk_free": round(disk.free / 2**30),
            "battery": round(bat.percent) if bat else None, "plugged": bat.power_plugged if bat else None,
            "cpu_series": list(self.cpu_series),
        }

    def _subsystems(self):
        b, sp, li = self.brain, self.speaker, self.listener
        out = []
        if b:
            bs = b.stats
            st = "THINKING" if self.state == "THINKING" else ("ONLINE" if bs.get("online") else
                                                                ("OFFLINE" if bs.get("online") is False else "STARTING"))
            out.append({"name": "BRAIN", "role": f"{b.model}", "status": st,
                        "detail": "local" if b.local else "cloud"})
        if li:
            ls = li.status
            st = ("MUTED" if not self.mic_on else "LISTENING" if ls == "ready" else
                  "LOADING" if "loading" in ls or ls == "starting" else "OFFLINE")
            mic = getattr(li, "mic_name", "") or "Whisper, offline"
            out.append({"name": "EARS", "role": mic, "status": st, "detail": "mic", "title": mic})
            model = getattr(li, "wake", None) is not None
            out.append({"name": "WAKE", "role": "Say \u201cHey Jarvis\u201d" if model else "Say \u201cJarvis\u201d",
                        "status": "ARMED" if st == "LISTENING" else "OFF", "detail": "model" if model else "word"})
        else:
            out.append({"name": "EARS", "role": "Voice input", "status": "OFF" if not self.voice_enabled else "OFFLINE",
                        "detail": "typing"})
        if sp:
            out.append({"name": "VOICE", "role": f"SAPI \u00b7 {sp.voice_name or 'default'}",
                        "status": "SPEAKING" if sp.speaking.is_set() else ("READY" if sp.ok else "OFFLINE"),
                        "detail": "tts"})
        from tools import MEMORY

        n = len(MEMORY)
        out.append({"name": "MEMORY", "role": f"{n} saved fact{'s' if n != 1 else ''}" if n else "Nothing saved yet",
                    "status": "SAVED" if n else "EMPTY", "detail": "json"})
        out.append({"name": "SAFETY", "role": "Asks before shell",
                    "status": "NEEDS YOU" if self.pending else "ARMED", "detail": "gate"})
        out.append({"name": "SANDBOX", "role": "Workspace only", "status": "LOCKED", "detail": "fs"})
        return out

    def snapshot(self):
        b = self.brain
        brain = None
        if b:
            s = b.stats
            brain = {
                "backend": b.backend, "model": b.model, "local": b.local,
                "requests": s["requests"], "errors": s["errors"], "tool_calls": s["tool_calls"],
                "latencies": list(s["latencies"]), "tokens_in": s["tokens_in"], "tokens_out": s["tokens_out"],
                "token_series": list(s["token_series"]), "history": len(b.history), "history_max": 40,
                "online": s["online"], "last_error": s["last_error"],
            }
        from tools import WORKSPACE
        return {
            "v": self.version, "now": time.time(), "started": self.started,
            "state": "CONFIRM" if self.pending else self.state,
            "mic_on": self.mic_on, "voice": bool(self.listener), "title": os.environ.get("JARVIS_USER_TITLE", "sir"),
            "brain": brain, "system": self.system,
            "tools": [{"name": n, "label": TOOL_INFO.get(n, (n, ""))[0], "gate": TOOL_INFO.get(n, ("", "AUTO"))[1],
                       **st} for n, st in self.tool_stats.items()],
            "last_tool": self.last_tool, "pending": self.pending, "approvals": list(self.approvals),
            "log": list(self.log_entries)[-150:], "subsystems": self._subsystems(), "workspace": str(WORKSPACE),
        }

    # ----- HTTP -----
    def _handler_class(hud):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _host_ok(self):
                return self.headers.get("Host", "") in (f"127.0.0.1:{hud.port}", f"localhost:{hud.port}")

            def _token_ok(self, given):
                return bool(given) and hmac.compare_digest(str(given), hud.token)

            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._host_ok():
                    return self._send(403, b"forbidden")
                url = urlsplit(self.path)
                if url.path == "/":
                    return self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/events":
                    if not self._token_ok(parse_qs(url.query).get("t", [""])[0]):
                        return self._send(403, b"bad token")
                    return self._events()
                if url.path == "/levels":
                    if not self._token_ok(parse_qs(url.query).get("t", [""])[0]):
                        return self._send(403, b"bad token")
                    return self._levels()
                return self._send(404, b"not found")

            def _levels(self):
                """Mic and voice loudness ~30 times a second, for the waveform (kept apart from /events,
                which sends the whole dashboard state)."""
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    last, idle = None, 0
                    while not hud._stop.is_set():
                        li, sp = hud.listener, hud.speaker
                        # While Jarvis talks the mic mostly hears Jarvis (and the listener ignores it anyway).
                        talking = bool(sp and sp.speaking.is_set())
                        mic = li.current_level() if li and hud.mic_on and not talking else 0.0
                        voice = sp.current_level() if sp else 0.0
                        cur = (round(mic, 2), round(voice, 2))
                        idle = idle + 1 if cur == last else 0
                        if idle == 0 or idle % 60 == 0:  # on change, plus a heartbeat every ~2 s
                            self.wfile.write(f'data: {{"m":{cur[0]},"s":{cur[1]}}}\n\n'.encode())
                            self.wfile.flush()
                        last = cur
                        time.sleep(1 / 30)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def _events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                hud._client(+1)
                try:
                    sent = -1
                    while not hud._stop.is_set():
                        with hud.cond:
                            if hud.version == sent:
                                hud.cond.wait(timeout=1.0)
                            sent = hud.version
                        data = json.dumps(hud.snapshot(), separators=(",", ":"))
                        self.wfile.write(f"data: {data}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(0.05)  # coalesce bursts of updates
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    hud._client(-1)

            def do_POST(self):
                if not self._host_ok() or not self._token_ok(self.headers.get("X-Jarvis-Token")):
                    return self._send(403, b"forbidden")
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    return self._send(415, b"json only")
                try:
                    n = min(int(self.headers.get("Content-Length", 0)), 20000)
                    body = json.loads(self.rfile.read(n) or b"{}")
                except (ValueError, json.JSONDecodeError):
                    return self._send(400, b"bad json")
                path = urlsplit(self.path).path
                if path == "/api/command":
                    text = str(body.get("text", "")).strip()[:2000]
                    if text:
                        hud.on_text(text)
                elif path == "/api/confirm":
                    pend = hud.pending
                    if pend and body.get("id") == pend["id"]:  # answer only the request on screen
                        hud.on_confirm_click(bool(body.get("yes")))
                elif path == "/api/mic":
                    hud.set_mic(body.get("on"))
                    hud._changed()
                else:
                    return self._send(404, b"not found")
                return self._send(200, b"ok")

        return Handler

    def _client(self, delta):
        self.clients += delta
        self.ever_connected = True
        self.last_client_change = time.time()

    # ----- lifecycle -----
    def _stats_loop(self):
        psutil.cpu_percent(interval=None)
        while not self._stop.is_set():
            self._sample_system()
            self._changed()
            self._stop.wait(1.0)

    def open_window(self):
        """Show the dashboard: bring an existing window to the front, or open a new one."""
        wins = _jarvis_windows()
        if wins:
            import ctypes

            ctypes.windll.user32.ShowWindow(wins[0], 9)  # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(wins[0])
            return
        edge = _find_edge()
        if edge:
            self._edge_proc = subprocess.Popen([
                edge, f"--app={self.url}", f"--user-data-dir={PROFILE_DIR}",
                "--window-size=1500,920", "--window-position=10,10",
                "--no-first-run", "--no-default-browser-check", "--disable-features=Translate",
            ])
        else:
            webbrowser.open(self.url)

    def quit(self):
        self._stop.set()

    def run(self, open_window=True, start_hidden=False):
        """Serve the dashboard until quit. Without a tray icon, closing the window quits;
        with one, Jarvis keeps running in the background until "Quit" in the tray menu."""
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._stats_loop, daemon=True).start()
        if self.tray:
            self.tray.start()
        if open_window and not (start_hidden and self.tray):
            self.open_window()
        how = "use Quit in the tray icon's menu" if self.tray else "close the window"
        print(f"HUD: {self.url.split('?')[0]}  ({how} or press Ctrl+C to quit)")
        window_was_open = False
        try:
            while not self._stop.wait(0.5):
                if not open_window:
                    continue
                idle = time.time() - self.last_client_change
                edge_alive = self._edge_proc is not None and self._edge_proc.poll() is None
                closed = not edge_alive and self.clients == 0 and ((self.ever_connected and idle > 4) or idle > 60)
                if not self.tray:
                    if closed:
                        break
                    continue
                if self.clients:
                    window_was_open = True
                elif closed and window_was_open:
                    window_was_open = False
                    self.tray.window_closed()
        except KeyboardInterrupt:
            pass
        finally:
            self.close()

    def close(self):
        self._stop.set()
        self._changed()
        if self.tray:
            self.tray.stop()
        for hwnd in _jarvis_windows():  # quitting from the tray also closes the dashboard window
            import ctypes

            ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        self.httpd.shutdown()
