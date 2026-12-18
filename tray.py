"""System tray icon, start-with-Windows, and the one-Jarvis-at-a-time guard.

With the tray running, closing the dashboard window keeps Jarvis listening in the background;
quit from the tray menu. The icon turns amber whenever an approval is waiting.
"""
import ctypes
import sys
import threading
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # per-user: no admin rights needed
RUN_VALUE = "J.A.R.V.I.S."
COLORS = {  # tray icon colour per state
    "STANDBY": (63, 208, 255), "LISTENING": (63, 208, 255), "THINKING": (150, 220, 255),
    "SPEAKING": (235, 250, 255), "CONFIRM": (255, 176, 32),
}


# ----- start with Windows -----
def startup_command():
    """Start hidden in the tray, without a console window."""
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    main = Path(__file__).resolve().with_name("main.py")
    return f'"{pythonw if pythonw.exists() else exe}" "{main}" --tray'


def startup_enabled(key=RUN_KEY, value=RUN_VALUE):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return bool(winreg.QueryValueEx(k, value)[0])
    except OSError:
        return False


def set_startup(enabled, key=RUN_KEY, value=RUN_VALUE):
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
        if enabled:
            winreg.SetValueEx(k, value, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(k, value)
            except FileNotFoundError:
                pass


# ----- only one Jarvis at a time (two would fight over the mic and speakers) -----
_mutex = None


def already_running(name="Local\\JARVIS-single-instance"):
    global _mutex
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _mutex = kernel32.CreateMutexW(None, False, name)  # held until this process exits
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def tell_user(text, title="J.A.R.V.I.S."):
    ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION


# ----- the tray icon -----
def make_icon(color, size=64):
    """A small arc-reactor: dark disc, coloured ring and core. Drawn in code, no image files."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    d.ellipse([2 * s, 2 * s, 62 * s, 62 * s], fill=(6, 18, 26, 255))
    d.ellipse([6 * s, 6 * s, 58 * s, 58 * s], outline=color + (255,), width=round(5 * s))
    for i in range(10):  # segment gaps, like the dashboard's reactor ring
        import math

        a = i / 10 * 2 * math.pi
        x, y = 32 * s + math.cos(a) * 26 * s, 32 * s + math.sin(a) * 26 * s
        d.ellipse([x - 2.2 * s, y - 2.2 * s, x + 2.2 * s, y + 2.2 * s], fill=(6, 18, 26, 255))
    d.ellipse([20 * s, 20 * s, 44 * s, 44 * s], fill=color + (255,))
    d.ellipse([26 * s, 26 * s, 38 * s, 38 * s], fill=(255, 255, 255, 230))
    return img


class Tray:
    def __init__(self, on_open, on_quit, mic_state=None, on_mic=None):
        """on_open(): show the dashboard. on_quit(): stop Jarvis.
        mic_state() -> True/False/None (None hides the menu item); on_mic(on) switches it."""
        import pystray

        self.pystray = pystray
        self.on_open, self.on_quit = on_open, on_quit
        self.mic_state, self.on_mic = mic_state, on_mic
        self.state = "STANDBY"
        self._icons = {}
        self._told_still_running = False
        item = pystray.MenuItem
        self.icon = pystray.Icon(
            "jarvis", self._image("STANDBY"), "J.A.R.V.I.S.",
            menu=pystray.Menu(
                item("Open dashboard", lambda: self.on_open(), default=True),
                item("Microphone on", self._toggle_mic, checked=lambda _: bool(self.mic_state and self.mic_state()),
                     visible=bool(mic_state and on_mic)),
                item("Start with Windows", self._toggle_startup, checked=lambda _: startup_enabled()),
                pystray.Menu.SEPARATOR,
                item("Quit Jarvis", lambda: self.on_quit()),
            ),
        )

    def _image(self, state):
        key = state if state in COLORS else "STANDBY"
        if key not in self._icons:
            self._icons[key] = make_icon(COLORS[key])
        return self._icons[key]

    def _toggle_mic(self, icon, item):
        self.on_mic(not self.mic_state())

    def _toggle_startup(self, icon, item):
        try:
            set_startup(not startup_enabled())
        except OSError as e:
            self.notify(f"Couldn't change the startup setting: {e}")

    def start(self):
        threading.Thread(target=self.icon.run, daemon=True).start()

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass

    def set_state(self, state):
        if state == self.state:
            return
        self.state = state
        try:
            self.icon.icon = self._image(state)
            self.icon.title = f"J.A.R.V.I.S. \u00b7 {state.title()}"
        except Exception:
            pass  # the icon may not be up yet

    def notify(self, text):
        try:
            self.icon.notify(text, "J.A.R.V.I.S.")
        except Exception:
            pass

    def window_closed(self):
        if not self._told_still_running:
            self._told_still_running = True
            self.notify("Still running and listening here. Right-click the icon to quit.")
