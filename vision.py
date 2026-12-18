"""Eyes: screenshots, and a local vision model to answer questions about them.

With the free local brain, the screenshot goes to a small vision model in Ollama
(JARVIS_VISION_MODEL, default qwen3-vl:2b-instruct) and only its text answer reaches the brain,
so the image never leaves the laptop. With the Claude brain, brain.py sends the image
to Claude directly (after asking you), using the same capture code.
"""
import base64
import ctypes
import io
import os
import sys
import time

VISION_MODEL = os.environ.get("JARVIS_VISION_MODEL", "qwen3-vl:2b-instruct")
HUD_TITLE = "J.A.R.V.I.S."
VISION_SYSTEM = (
    "You are looking at a screenshot of the user's Windows screen. Answer the question in at most three "
    "short plain sentences, no lists or markdown. Read visible text exactly as written. "
    "If something is not visible, say so; never guess."
)


def _hud_windows():
    """Visible, non-minimised windows of Jarvis's own HUD (we hide them so we see what's behind)."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == HUD_TITLE:
                found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    return found


def capture_screen(hide_hud=True):
    """Screenshot of the primary screen as a PIL image, with Jarvis's own window moved out of the way."""
    from PIL import ImageGrab

    hidden = _hud_windows() if hide_hud else []
    user32 = ctypes.windll.user32 if hidden else None
    try:
        for hwnd in hidden:
            user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        if hidden:
            time.sleep(0.4)  # let the minimise animation finish
        return ImageGrab.grab()
    finally:
        for hwnd in hidden:
            user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: back, without stealing focus


def to_jpeg_b64(img, max_side=1568, quality=80):
    """Downscale (Claude's recommended max is ~1568 px on the long side) and encode."""
    img = img.convert("RGB")
    scale = max_side / max(img.size)
    if scale < 1:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return base64.standard_b64encode(buf.getvalue()).decode()


def image_block(b64):
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}


def ask_local_vision(img, question):
    """Ask the local vision model about the image. Returns plain text.

    Uses Ollama's native chat API: it can switch off "thinking" (some vision models spend their
    whole token budget reasoning otherwise) and let the model unload soon after, so it doesn't
    keep the GPU memory the brain model needs.
    """
    import httpx

    from brain import OLLAMA_URL

    try:
        r = httpx.post(f"{OLLAMA_URL}/api/chat", timeout=180, json={
            "model": VISION_MODEL, "stream": False, "think": False, "keep_alive": "2m",
            "options": {"temperature": 0.2, "num_predict": 200},
            "messages": [{"role": "system", "content": VISION_SYSTEM},
                         {"role": "user", "content": question, "images": [to_jpeg_b64(img, max_side=1280)]}],
        })
    except httpx.HTTPError:
        return "Could not reach Ollama for the vision model."
    if r.status_code == 404:
        return f"Vision model {VISION_MODEL} is not downloaded. Run: ollama pull {VISION_MODEL}"
    if r.status_code != 200:
        return f"The vision model failed ({r.status_code}): {r.text[:200]}"
    text = (r.json().get("message") or {}).get("content", "").strip()
    return f"What the screenshot shows: {text}" if text else "The vision model returned nothing."
