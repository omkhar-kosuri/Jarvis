"""The thinking part: an LLM with tool use, through the Anthropic Messages API.

Two backends, one code path:
- "ollama" (default, free): a local model served by Ollama, which speaks the same
  Messages API (the trick behind `ollama launch claude`). Nothing leaves the laptop.
- "claude": the real Claude API (JARVIS_BRAIN=claude + ANTHROPIC_API_KEY in .env).
"""
import collections
import json
import os
import threading
import time

import anthropic
import httpx

from memory import EXTRACT_SCHEMA, EXTRACT_SYSTEM, extraction_messages, worth_learning
from tools import MEMORY, TOOL_SCHEMAS, WORKSPACE, run_tool

SYSTEM = f"""You are J.A.R.V.I.S., a personal AI assistant running on the user's Windows laptop, in the style of Tony Stark's assistant: calm, dry-witted, British, supremely competent, addressing the user as "{os.environ.get('JARVIS_USER_TITLE', 'sir')}".

Your replies are SPOKEN ALOUD, so: keep them to one to three short sentences, plain speech, no markdown, no lists, no emoji, no code in speech. When you write code or long content, save it with write_file and just say where it is.
Use your tools to act rather than describing what you could do. Only call a tool when the request needs it; for chat, just answer.
Never guess live facts about this laptop (time, date, battery, CPU, memory, disk, files): call the tool and report what it returns.
You can see the screen with look_at_screen. When the user asks about their screen or what is in front of them, that request is your permission: call it, then answer from what it returns.
You have a long-term memory: facts the user tells you about themselves are saved automatically after each message and listed at the end of this prompt in every conversation. So you can say you will remember, and you can forget something when asked. If something about the user is not in your memory, say you don't know it yet; never guess it (for example from a folder name).
Files you create go in {WORKSPACE}.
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

    def __init__(self, confirm, backend=None, on_tool=None, on_tool_start=None, on_memory=None):
        self.backend = backend or pick_backend()
        self.local = self.backend == "ollama"
        self.confirm = self._timed_confirm
        self._raw_confirm = confirm
        self._waited = 0.0  # seconds spent waiting for the user's approval this turn
        self.on_tool = on_tool  # callback(name, args, result) for the HUD
        self.on_tool_start = on_tool_start  # callback(name, args) just before a tool actually runs
        self.on_memory = on_memory  # callback(list of "Remembered: ..." / "Forgot: ...") for the HUD
        self._learning = None  # background memory update from the previous message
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

    def ask(self, text, on_text=None):
        """Blocking; returns the reply text. If on_text is given, the reply is also streamed to it
        piece by piece as it is generated (errors too), so speech can start before it is finished."""
        if self._learning:
            self._learning.join(timeout=60)  # so the memory is up to date for this request
        with self.lock:
            start = len(self.history)
            self.history.append({"role": "user", "content": text})
            t0 = time.time()
            self._waited = 0.0
            self.stats["requests"] += 1
            try:
                reply = self._loop(on_text)
                self.stats["online"] = True
            except Exception as e:
                # Roll back the whole turn: a dangling tool_use would make every later request fail.
                del self.history[start:]
                self.stats["errors"] += 1
                self.stats["last_error"] = type(e).__name__
                reply = self._error_reply(e)
                if on_text:
                    on_text("\n" + reply + "\n")
                return reply
            finally:
                # Reply time excludes the time spent waiting for you to approve something.
                self.stats["latencies"].append(round(time.time() - t0 - self._waited, 2))
            self._drop_images(self.history)
            if reply == LOOP_MSG:
                del self.history[start:]
                if on_text:
                    on_text("\n" + LOOP_MSG + "\n")
            elif worth_learning(text):
                self._learning = threading.Thread(target=self._learn, args=(text,), daemon=True)
                self._learning.start()
            self._trim()
            return reply

    def _create(self, on_text):
        system = SYSTEM + MEMORY.prompt_block()  # re-read every request, so a new fact counts immediately
        kw = dict(model=self.model, max_tokens=1024, system=system, tools=TOOL_SCHEMAS, messages=self.history)
        if self.local:
            kw["extra_body"] = {"temperature": 0.3}  # small local models stray (and skip tools) more when sampling hot
        if not on_text:
            return self.client.messages.create(**kw)
        with self.client.messages.stream(**kw) as stream:
            for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    on_text(event.delta.text)
            return stream.get_final_message()

    def _loop(self, on_text=None):
        turn_tokens = 0
        said = []  # everything the model said this turn, including "let me check" before a tool call
        try:
            for _ in range(MAX_STEPS):
                resp = self._create(on_text)
                if resp.usage:
                    self.stats["tokens_in"] += resp.usage.input_tokens or 0
                    self.stats["tokens_out"] += resp.usage.output_tokens or 0
                    turn_tokens += (resp.usage.input_tokens or 0) + (resp.usage.output_tokens or 0)
                self.history.append({"role": "assistant", "content": resp.content})
                text = "".join(b.text for b in resp.content if b.type == "text").strip()
                if text:
                    said.append(text)
                if resp.stop_reason != "tool_use":
                    return "\n".join(said) or "Done."
                if on_text:
                    on_text("\n")  # finish any half sentence before the tools run
                results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        if block.name == "look_at_screen" and not self.local:
                            content, out = self._screen_for_claude(block.input)
                            self.stats["tool_calls"] += 1
                            if self.on_tool:
                                self.on_tool(block.name, block.input, out)
                            results.append({"type": "tool_result", "tool_use_id": block.id, "content": content})
                            continue
                        if self.on_tool_start:
                            self.on_tool_start(block.name, block.input)
                        out = run_tool(block.name, block.input, self.confirm)
                        self.stats["tool_calls"] += 1
                        if self.on_tool:
                            self.on_tool(block.name, block.input, out)
                        results.append({"type": "tool_result", "tool_use_id": block.id, "content": out})
                self.history.append({"role": "user", "content": results})
            return LOOP_MSG
        finally:
            self.stats["token_series"].append(turn_tokens)

    def _screen_for_claude(self, args):
        """Claude can see images itself: send the screenshot as image input, after asking you."""
        if not self.confirm("Send a screenshot of your screen to Claude"):
            return "User declined to share the screen.", "User declined."
        from vision import capture_screen, image_block, to_jpeg_b64

        if self.on_tool_start:
            self.on_tool_start("look_at_screen", args)

        try:
            b64 = to_jpeg_b64(capture_screen())
        except Exception as e:
            return f"Screenshot failed: {e}", f"Screenshot failed: {e}"
        question = args.get("question") or "What is on the screen?"
        return [image_block(b64), {"type": "text", "text": f"Screenshot of the user's screen. Question: {question}"}], \
            "Screenshot sent to Claude."

    @staticmethod
    def _drop_images(history):
        """Screenshots are only needed for the turn they were taken in; resending them costs tokens."""
        for msg in history:
            if msg["role"] == "user" and isinstance(msg["content"], list):
                for part in msg["content"]:
                    if part.get("type") == "tool_result" and isinstance(part.get("content"), list):
                        part["content"] = [c if c.get("type") != "image" else {"type": "text", "text": "[screenshot]"}
                                           for c in part["content"]]

    def _learn(self, text):
        """Focused memory step: a small JSON-only request about just this message (runs after the reply)."""
        messages = extraction_messages(text)
        try:
            if self.local:  # Ollama's native API can force the output to match a JSON schema
                r = httpx.post(f"{OLLAMA_URL}/api/chat", timeout=60, json={
                    "model": self.model, "stream": False, "format": EXTRACT_SCHEMA, "keep_alive": "15m",
                    "options": {"temperature": 0},
                    "messages": [{"role": "system", "content": EXTRACT_SYSTEM}] + messages,
                })
                facts = json.loads(r.json()["message"]["content"]).get("facts", [])
            else:
                resp = self.client.messages.create(
                    model=self.model, max_tokens=400, system=EXTRACT_SYSTEM + '\nReply with only {"facts": [...]}.',
                    messages=messages,
                )
                raw = "".join(b.text for b in resp.content if b.type == "text")
                facts = json.loads(raw[raw.find("{"): raw.rfind("}") + 1]).get("facts", [])
        except Exception:
            return  # memory is best-effort; never disturb the conversation
        changes = MEMORY.apply(facts, text)
        if changes and self.on_memory:
            self.on_memory(changes)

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
