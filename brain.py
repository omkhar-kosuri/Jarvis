"""The thinking part: an LLM with tool use, through the Anthropic Messages API.

Two backends, one code path:
- "ollama" (default, free): a local model served by Ollama, which speaks the same
  Messages API (the trick behind `ollama launch claude`). Nothing leaves the laptop.
- "claude": the real Claude API (JARVIS_BRAIN=claude + ANTHROPIC_API_KEY in .env).
"""
import collections
import os
import threading
import time

import anthropic
import httpx

from tools import TOOL_SCHEMAS, WORKSPACE, run_tool

SYSTEM = f"""You are J.A.R.V.I.S., a personal AI assistant running on the user's Windows laptop, in the style of Tony Stark's assistant: calm, dry-witted, British, supremely competent, addressing the user as "{os.environ.get('JARVIS_USER_TITLE', 'sir')}".

Your replies are SPOKEN ALOUD, so: keep them to one to three short sentences, plain speech, no markdown, no lists, no emoji, no code in speech. When you write code or long content, save it with write_file and just say where it is.
Use your tools to act rather than describing what you could do. Only call a tool when the request needs it; for chat, just answer. Files you create go in {WORKSPACE}.
If a tool is declined or fails, say so briefly and offer an alternative. Never claim to have done something you did not do."""

MAX_STEPS = 10
LOOP_MSG = "I seem to be going in circles. Shall we try that again?"
PLACEHOLDER_KEYS = {"", "paste-your-key-here"}
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA_URL.startswith("http"):
    OLLAMA_URL = "http://" + OLLAMA_URL


def pick_backend():
    choice = os.environ.get("JARVIS_BRAIN", "").strip().lower()
    return "claude" if choice == "claude" else "ollama"


class Brain:
    """Keeps the conversation and runs the tool loop. `ask()` is blocking and thread-safe."""

    def __init__(self, confirm, backend=None, on_tool=None):
        self.backend = backend or pick_backend()
        self.local = self.backend == "ollama"
        self.confirm = self._timed_confirm
        self._raw_confirm = confirm
        self._waited = 0.0  # seconds spent waiting for the user's approval this turn
        self.on_tool = on_tool  # callback(name, args, result) for the HUD
        self.history = []
        self.lock = threading.Lock()
        if self.local:
            self.client = anthropic.Anthropic(base_url=OLLAMA_URL, api_key="ollama", timeout=180)
            self.model = os.environ.get("JARVIS_MODEL", "qwen2.5:3b")
        else:
            self.client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
            self.model = os.environ.get("JARVIS_MODEL", "claude-sonnet-5-5")
        self.stats = {
            "requests": 0, "errors": 0, "tool_calls": 0, "tokens_in": 0, "tokens_out": 0,
            "latencies": collections.deque(maxlen=20), "token_series": collections.deque(maxlen=24),
            "online": None, "last_error": "",
        }

    @property
    def label(self):
        return f"{self.backend}:{self.model}"

    def _timed_confirm(self, prompt):
        t = time.time()
        try:
            return self._raw_confirm(prompt)
        finally:
            self._waited += time.time() - t

    # ----- local model housekeeping -----
    def warm_up(self):
        """Load the local model now so the first reply is quick. Returns an error string or None."""
        if not self.local:
            self.stats["online"] = True
            return None
        try:
            tags = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5).json()
            names = {m["name"] for m in tags.get("models", [])}
            if self.model not in names and f"{self.model}:latest" not in names:
                self.stats["online"] = False
                return f"The model {self.model} isn't downloaded. Run: ollama pull {self.model}"
            httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": self.model, "keep_alive": "15m"}, timeout=300)
            self.stats["online"] = True
            return None
        except httpx.HTTPError:
            self.stats["online"] = False
            return "I can't reach Ollama. Please make sure it is installed and running."

    def keep_warm(self, every=240):
        """Ollama unloads idle models after 5 minutes; reloading makes the next reply slow."""
        while self.local:
            time.sleep(every)
            try:
                httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": self.model, "keep_alive": "15m"}, timeout=120)
                self.stats["online"] = True
            except httpx.HTTPError:
                self.stats["online"] = False

    # ----- conversation -----
    def _trim(self):
        # Keep history bounded without splitting tool_use / tool_result pairs.
        if len(self.history) <= 40:
            return
        self.history = self.history[-30:]
        while self.history and not (
            self.history[0]["role"] == "user" and isinstance(self.history[0]["content"], str)
        ):
            self.history.pop(0)

    def ask(self, text):
        with self.lock:
            start = len(self.history)
            self.history.append({"role": "user", "content": text})
            t0 = time.time()
            self._waited = 0.0
            self.stats["requests"] += 1
            try:
                reply = self._loop()
                self.stats["online"] = True
            except Exception as e:
                # Roll back the whole turn: a dangling tool_use would make every later request fail.
                del self.history[start:]
                self.stats["errors"] += 1
                self.stats["last_error"] = type(e).__name__
                return self._error_reply(e)
            finally:
                # Reply time excludes the time spent waiting for you to approve something.
                self.stats["latencies"].append(round(time.time() - t0 - self._waited, 2))
            if reply == LOOP_MSG:
                del self.history[start:]
            self._trim()
            return reply

    def _loop(self):
        turn_tokens = 0
        try:
            for _ in range(MAX_STEPS):
                resp = self.client.messages.create(
                    model=self.model, max_tokens=1024, system=SYSTEM,
                    tools=TOOL_SCHEMAS, messages=self.history,
                )
                if resp.usage:
                    self.stats["tokens_in"] += resp.usage.input_tokens or 0
                    self.stats["tokens_out"] += resp.usage.output_tokens or 0
                    turn_tokens += (resp.usage.input_tokens or 0) + (resp.usage.output_tokens or 0)
                self.history.append({"role": "assistant", "content": resp.content})
                if resp.stop_reason != "tool_use":
                    return "".join(b.text for b in resp.content if b.type == "text").strip() or "Done."
                results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        out = run_tool(block.name, block.input, self.confirm)
                        self.stats["tool_calls"] += 1
                        if self.on_tool:
                            self.on_tool(block.name, block.input, out)
                        results.append({"type": "tool_result", "tool_use_id": block.id, "content": out})
                self.history.append({"role": "user", "content": results})
            return LOOP_MSG
        finally:
            self.stats["token_series"].append(turn_tokens)

    def _error_reply(self, e):
        if isinstance(e, anthropic.AuthenticationError):
            return "My API key was rejected. Please check the .env file."
        if isinstance(e, anthropic.NotFoundError) and self.local:
            return f"The model {self.model} isn't downloaded. Run: ollama pull {self.model}"
        if isinstance(e, anthropic.APIConnectionError):
            self.stats["online"] = False
            if self.local:
                return "I can't reach Ollama. Please make sure it is running."
            return "I can't reach the Claude API. Check the internet connection."
        if isinstance(e, anthropic.APIError):
            return f"I couldn't reach my brain just now: {type(e).__name__}."
        return f"Something went wrong: {type(e).__name__}."
