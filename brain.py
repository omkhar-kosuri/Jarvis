"""The thinking part: Claude with tool use."""
import os
import threading

import anthropic

from tools import TOOL_SCHEMAS, WORKSPACE, run_tool

SYSTEM = f"""You are J.A.R.V.I.S., a personal AI assistant running on the user's Windows laptop, in the style of Tony Stark's assistant: calm, dry-witted, British, supremely competent, addressing the user as "{os.environ.get('JARVIS_USER_TITLE', 'sir')}".

Your replies are SPOKEN ALOUD, so: keep them to one to three short sentences, plain speech, no markdown, no lists, no emoji, no code in speech. When you write code or long content, save it with write_file and just say where it is.
Use your tools to act rather than describing what you could do. Files you create go in {WORKSPACE}.
If a tool is declined or fails, say so briefly and offer an alternative. Never claim to have done something you did not do."""


class Brain:
    def __init__(self, confirm):
        self.client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.model = os.environ.get("JARVIS_MODEL", "claude-sonnet-5-5")
        self.confirm = confirm
        self.history = []
        self.lock = threading.Lock()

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
            self.history.append({"role": "user", "content": text})
            try:
                for _ in range(10):
                    resp = self.client.messages.create(
                        model=self.model,
                        max_tokens=1024,
                        system=SYSTEM,
                        tools=TOOL_SCHEMAS,
                        messages=self.history,
                    )
                    self.history.append({"role": "assistant", "content": resp.content})
                    if resp.stop_reason != "tool_use":
                        reply = "".join(b.text for b in resp.content if b.type == "text").strip()
                        self._trim()
                        return reply or "Done."
                    results = []
                    for block in resp.content:
                        if block.type == "tool_use":
                            out = run_tool(block.name, block.input, self.confirm)
                            results.append(
                                {"type": "tool_result", "tool_use_id": block.id, "content": out}
                            )
                    self.history.append({"role": "user", "content": results})
                return "I seem to be going in circles. Shall we try that again?"
            except anthropic.AuthenticationError:
                self.history.pop()
                return "My API key was rejected. Please check the .env file."
            except anthropic.APIError as e:
                self.history = self.history[:-1] if self.history[-1]["role"] == "user" else self.history
                return f"I couldn't reach my brain just now: {type(e).__name__}."
