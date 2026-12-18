"""Tony Stark style heads-up display (tkinter, no extra dependencies)."""
import ctypes
import datetime
import math
import queue
import sys
import time
import tkinter as tk

import psutil

BG = "#02080f"
CYAN = "#19d3ff"
DIM = "#0b4a63"
AMBER = "#ffb02e"
RED = "#ff4d4d"
GREEN = "#37ffa0"

STATE_COLORS = {
    "STANDBY": CYAN,
    "LISTENING": GREEN,
    "THINKING": AMBER,
    "SPEAKING": "#ffffff",
    "CONFIRM": RED,
}

# Layout in logical (96-dpi) pixels; multiplied by the screen scale at draw time.
W, H = 1100, 680
CANVAS_H = 470
CX, CY = 550, 240
FRAME_MS = 33


def _enable_dpi_awareness():
    """Without this, Windows bitmap-stretches the window at 125%/150% scaling and it looks blurry."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class HUD:
    def __init__(self, on_text, on_confirm_click, on_mic_toggle, title_name="J.A.R.V.I.S."):
        self.on_text = on_text
        self.on_confirm_click = on_confirm_click
        self.on_mic_toggle = on_mic_toggle
        self.q = queue.Queue()
        self.state = "STANDBY"
        self.angle = 0.0
        self.mic_on = True
        self._stats = []
        self._stats_at = 0.0
        self._last_frame = time.perf_counter()
        self._closed = False

        _enable_dpi_awareness()
        self.root = tk.Tk()
        self.s = s = self.root.winfo_fpixels("1i") / 96.0  # 1.25 at 125% scaling
        self.root.title(title_name)
        self.root.configure(bg=BG)
        self.root.geometry(f"{int(W * s)}x{int(H * s)}")
        self.root.minsize(int(W * s), int(H * s))

        self.cv = tk.Canvas(self.root, width=int(W * s), height=int(CANVAS_H * s), bg=BG, highlightthickness=0)
        self.cv.pack(fill="x")

        self.log_box = tk.Text(
            self.root, height=7, bg="#04121c", fg=CYAN, insertbackground=CYAN,
            font=("Consolas", 10), bd=0, wrap="word", state="disabled",
        )
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(2, 4))
        self.log_box.tag_config("you", foreground="#9fe9ff")
        self.log_box.tag_config("jarvis", foreground=CYAN)
        self.log_box.tag_config("sys", foreground=AMBER)

        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 10))
        self.entry = tk.Entry(
            bar, bg="#04121c", fg="white", insertbackground=CYAN,
            font=("Consolas", 12), bd=0, relief="flat",
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
        self.entry.bind("<Return>", self._submit)
        self.entry.focus_set()

        self.btn_mic = tk.Button(
            bar, text="MIC: ON", bg=DIM, fg="white", bd=0, width=9, command=self._toggle_mic
        )
        self.btn_mic.pack(side="left", padx=2)
        self.btn_yes = tk.Button(bar, text="APPROVE", bg="#145a3a", fg="white", bd=0, width=9,
                                 command=lambda: self.on_confirm_click(True))
        self.btn_no = tk.Button(bar, text="DENY", bg="#6a1f1f", fg="white", bd=0, width=9,
                                command=lambda: self.on_confirm_click(False))

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(FRAME_MS, self._tick)

    # ----- thread-safe API -----
    def post(self, fn, *a):
        self.q.put((fn, a))

    def set_state(self, state):
        self.post(self._set_state, state)

    def log(self, who, text):
        self.post(self._log, who, text)

    def show_confirm(self, show, prompt=None):
        self.post(self._show_confirm, show)

    # ----- internals -----
    def _set_state(self, state):
        if state in STATE_COLORS:
            self.state = state

    def _log(self, who, text):
        tag = {"YOU": "you", "JARVIS": "jarvis"}.get(who, "sys")
        self.log_box.config(state="normal")
        self.log_box.insert("end", f"{who}: {text}\n", tag)
        self.log_box.see("end")
        self.log_box.config(state="disabled")

    def _show_confirm(self, show):
        if show:
            self.btn_yes.pack(side="left", padx=2)
            self.btn_no.pack(side="left", padx=2)
            self.state = "CONFIRM"
        else:
            self.btn_yes.pack_forget()
            self.btn_no.pack_forget()
            if self.state == "CONFIRM":
                self.state = "STANDBY"

    def _submit(self, _e):
        text = self.entry.get().strip()
        if text:
            self.entry.delete(0, "end")
            self.on_text(text)

    def _toggle_mic(self):
        self.mic_on = not self.mic_on
        self.btn_mic.config(text="MIC: ON" if self.mic_on else "MIC: OFF")
        self.on_mic_toggle(self.mic_on)

    def close(self):
        """Stop the animation and close the window (call on the Tk thread, or via post())."""
        self._closed = True
        self.root.destroy()

    def _tick(self):
        if self._closed:
            return
        while True:
            try:
                fn, a = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*a)
            except Exception as e:  # one bad update must not kill the animation loop
                print("HUD update error:", e)
            if self._closed:
                return
        now = time.perf_counter()
        dt = min(now - self._last_frame, 0.1)
        self._last_frame = now
        self._draw(dt)
        # Windows timers tick every ~15.6 ms, so after(33) really waits ~47 ms (21 fps).
        # Subtract the draw time so the wait rounds to two ticks instead (~31 ms, ~32 fps).
        spent_ms = (time.perf_counter() - now) * 1000
        self.root.after(max(1, int(FRAME_MS - 3 - spent_ms)), self._tick)

    def _sys_stats(self):
        # psutil.cpu_percent() over a 33 ms window is noise; sample once a second instead.
        now = time.time()
        if now - self._stats_at >= 1.0:
            self._stats_at = now
            stats = [("CPU", psutil.cpu_percent()), ("RAM", psutil.virtual_memory().percent)]
            bat = psutil.sensors_battery()
            if bat:
                stats.append(("PWR", bat.percent))
            self._stats = stats
        return self._stats

    def _draw(self, dt):
        c = self.cv
        s = self.s
        c.delete("all")
        col = STATE_COLORS.get(self.state, CYAN)
        speed = {"STANDBY": 0.6, "LISTENING": 1.2, "THINKING": 3.5, "SPEAKING": 2.0, "CONFIRM": 1.0}[self.state]
        # Advance by real elapsed time so the spin speed is the same even if a frame is late.
        self.angle = (self.angle + speed * dt * 30) % 360
        a = self.angle
        pulse = 1 + 0.06 * math.sin(a / 10)
        cw = c.winfo_width() / s if c.winfo_width() > 1 else W
        cx, cy = cw / 2, CY

        def arc(r, start, extent, color, width=2):
            c.create_arc((cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s, start=start, extent=extent,
                         style="arc", outline=color, width=width * s)

        def oval(x0, y0, x1, y1, **kw):
            c.create_oval(x0 * s, y0 * s, x1 * s, y1 * s, **kw)

        def line(x0, y0, x1, y1, **kw):
            c.create_line(x0 * s, y0 * s, x1 * s, y1 * s, **kw)

        def text(x, y, **kw):
            c.create_text(x * s, y * s, **kw)

        # Grid
        for x in range(0, int(cw), 50):
            line(x, 0, x, CANVAS_H, fill="#06151f")
        for y in range(0, CANVAS_H, 50):
            line(0, y, cw, y, fill="#06151f")

        # Arc reactor
        for r, width, speedmul, parts in ((190, 2, 1, 6), (155, 3, -1.6, 4), (120, 5, 2.2, 3)):
            seg = 360 / parts
            for i in range(parts):
                arc(r * pulse if r == 120 else r, a * speedmul + i * seg, seg * 0.62, col, width)
        oval(cx - 82, cy - 82, cx + 82, cy + 82, outline=col, width=2 * s)
        for i in range(10):
            ang = math.radians(i * 36 + a * 0.5)
            line(cx + 40 * math.cos(ang), cy + 40 * math.sin(ang),
                 cx + 80 * math.cos(ang), cy + 80 * math.sin(ang), fill=col, width=2 * s)
        glow = 28 * pulse
        oval(cx - glow, cy - glow, cx + glow, cy + glow, fill=col, outline="")
        oval(cx - 14, cy - 14, cx + 14, cy + 14, fill="#ffffff", outline="")
        text(cx, cy + 207, text=self.state, fill=col, font=("Consolas", 16, "bold"))
        text(cx, 28, text="J . A . R . V . I . S .", fill=CYAN, font=("Consolas", 20, "bold"))

        # Left: system stats
        now = datetime.datetime.now()
        text(30, 70, anchor="w", text=now.strftime("%H:%M:%S"), fill=CYAN, font=("Consolas", 28, "bold"))
        text(30, 104, anchor="w", text=now.strftime("%A, %d %B %Y").upper(), fill=DIM, font=("Consolas", 11))
        for i, (name, val) in enumerate(self._sys_stats()):
            y = 160 + i * 52
            text(30, y, anchor="w", text=f"{name}  {val:4.0f}%", fill=CYAN, font=("Consolas", 12))
            c.create_rectangle(30 * s, (y + 14) * s, 250 * s, (y + 24) * s, outline=DIM)
            barcol = RED if val > 85 and name != "PWR" else CYAN
            c.create_rectangle(31 * s, (y + 15) * s, (31 + 218 * min(val, 100) / 100) * s, (y + 23) * s,
                               fill=barcol, outline="")

        # Right: decorative radar
        rx, ry = cw - 150, 150
        for r in (90, 60, 30):
            oval(rx - r, ry - r, rx + r, ry + r, outline=DIM)
        sweep = math.radians(a * 2)
        line(rx, ry, rx + 90 * math.cos(sweep), ry + 90 * math.sin(sweep), fill=col, width=2 * s)
        text(rx, ry + 112, text="SCANNING", fill=DIM, font=("Consolas", 10))

    def run(self):
        self.root.mainloop()
