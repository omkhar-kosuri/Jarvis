"""Tony Stark style heads-up display (tkinter, no extra dependencies)."""
import datetime
import math
import queue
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

W, H = 1100, 680
CX, CY = 550, 300


class HUD:
    def __init__(self, on_text, on_confirm_click, on_mic_toggle, title_name="J.A.R.V.I.S."):
        self.on_text = on_text
        self.on_confirm_click = on_confirm_click
        self.on_mic_toggle = on_mic_toggle
        self.q = queue.Queue()
        self.state = "STANDBY"
        self.angle = 0.0
        self.mic_on = True

        self.root = tk.Tk()
        self.root.title(title_name)
        self.root.configure(bg=BG)
        self.root.geometry(f"{W}x{H}")
        self.root.minsize(W, H)

        self.cv = tk.Canvas(self.root, width=W, height=470, bg=BG, highlightthickness=0)
        self.cv.pack(fill="x")

        self.log_box = tk.Text(
            self.root, height=7, bg="#04121c", fg=CYAN, insertbackground=CYAN,
            font=("Consolas", 10), bd=0, wrap="word", state="disabled",
        )
        self.log_box.pack(fill="x", padx=14, pady=(2, 4))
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

        self.root.after(33, self._tick)

    # ----- thread-safe API -----
    def post(self, fn, *a):
        self.q.put((fn, a))

    def set_state(self, state):
        self.post(self._set_state, state)

    def log(self, who, text):
        self.post(self._log, who, text)

    def show_confirm(self, show):
        self.post(self._show_confirm, show)

    # ----- internals -----
    def _set_state(self, state):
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

    def _tick(self):
        while True:
            try:
                fn, a = self.q.get_nowait()
            except queue.Empty:
                break
            fn(*a)
        self._draw()
        self.root.after(33, self._tick)

    def _arc(self, r, start, extent, color, width=2):
        self.cv.create_arc(CX - r, CY - r, CX + r, CY + r, start=start, extent=extent,
                           style="arc", outline=color, width=width)

    def _draw(self):
        c = self.cv
        c.delete("all")
        col = STATE_COLORS.get(self.state, CYAN)
        speed = {"STANDBY": 0.6, "LISTENING": 1.2, "THINKING": 3.5, "SPEAKING": 2.0, "CONFIRM": 1.0}[self.state]
        self.angle = (self.angle + speed) % 360
        a = self.angle
        pulse = 1 + 0.06 * math.sin(a / 10)

        # Grid and corner brackets
        for x in range(0, W, 50):
            c.create_line(x, 0, x, 470, fill="#06151f")
        for y in range(0, 470, 50):
            c.create_line(0, y, W, y, fill="#06151f")

        # Arc reactor
        for r, width, speedmul, parts in ((190, 2, 1, 6), (155, 3, -1.6, 4), (120, 5, 2.2, 3)):
            seg = 360 / parts
            for i in range(parts):
                self._arc(r * pulse if r == 120 else r, a * speedmul + i * seg, seg * 0.62, col, width)
        c.create_oval(CX - 82, CY - 82, CX + 82, CY + 82, outline=col, width=2)
        for i in range(10):
            ang = math.radians(i * 36 + a * 0.5)
            x1, y1 = CX + 40 * math.cos(ang), CY + 40 * math.sin(ang)
            x2, y2 = CX + 80 * math.cos(ang), CY + 80 * math.sin(ang)
            c.create_line(x1, y1, x2, y2, fill=col, width=2)
        glow = 28 * pulse
        c.create_oval(CX - glow, CY - glow, CX + glow, CY + glow, fill=col, outline="")
        c.create_oval(CX - 14, CY - 14, CX + 14, CY + 14, fill="#ffffff", outline="")
        c.create_text(CX, CY + 215, text=self.state, fill=col, font=("Consolas", 16, "bold"))
        c.create_text(CX, 28, text="J . A . R . V . I . S .", fill=CYAN, font=("Consolas", 20, "bold"))

        # Left: system stats
        now = datetime.datetime.now()
        c.create_text(30, 70, anchor="w", text=now.strftime("%H:%M:%S"), fill=CYAN, font=("Consolas", 28, "bold"))
        c.create_text(30, 104, anchor="w", text=now.strftime("%A, %d %B %Y").upper(), fill=DIM, font=("Consolas", 11))
        stats = [("CPU", psutil.cpu_percent()), ("RAM", psutil.virtual_memory().percent)]
        bat = psutil.sensors_battery()
        if bat:
            stats.append(("PWR", bat.percent))
        for i, (name, val) in enumerate(stats):
            y = 160 + i * 52
            c.create_text(30, y, anchor="w", text=f"{name}  {val:4.0f}%", fill=CYAN, font=("Consolas", 12))
            c.create_rectangle(30, y + 14, 250, y + 24, outline=DIM)
            barcol = RED if val > 85 and name != "PWR" else CYAN
            c.create_rectangle(31, y + 15, 31 + 218 * min(val, 100) / 100, y + 23, fill=barcol, outline="")

        # Right: decorative radar
        rx, ry = W - 150, 150
        for r in (90, 60, 30):
            c.create_oval(rx - r, ry - r, rx + r, ry + r, outline=DIM)
        sweep = math.radians(a * 2)
        c.create_line(rx, ry, rx + 90 * math.cos(sweep), ry + 90 * math.sin(sweep), fill=col, width=2)
        c.create_text(rx, ry + 112, text="SCANNING", fill=DIM, font=("Consolas", 10))

    def run(self):
        self.root.mainloop()
