"""J.A.R.V.I.S. - run with:  python main.py
Options: --no-voice (typing only), --classic (old tkinter HUD instead of the dashboard),
         --no-window (don't open the dashboard window; prints its private URL instead),
         --tray (start hidden in the system tray; used by "Start with Windows"),
         --no-tray (no tray icon: closing the window quits, as before)."""
import datetime
import os
import sys
import threading
import time

from dotenv import load_dotenv

load_dotenv()


def _log_to_file_without_console():
    """Started by pythonw (e.g. at login) there is no console: keep output in the workspace instead.
    Runs before the heavy imports, so even an import error at startup is recorded."""
    if sys.stdout is None or sys.stderr is None:
        from tools import WORKSPACE

        log = open(WORKSPACE / "jarvis.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
        print(f"--- started {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")


_log_to_file_without_console()

from brain import PLACEHOLDER_KEYS, Brain, pick_backend  # noqa: E402

if pick_backend() == "claude" and os.environ.get("ANTHROPIC_API_KEY", "").strip() in PLACEHOLDER_KEYS:
    print("JARVIS_BRAIN=claude needs ANTHROPIC_API_KEY in .env (or remove JARVIS_BRAIN to use free local Ollama).")
    sys.exit(1)

from voice import SentenceStream, Speaker, speakable  # noqa: E402

APPROVAL_TIMEOUT = 45


class Confirmer:
    """Lets the brain thread pause until you approve (button, typing or voice)."""

    def __init__(self):
        self.event = threading.Event()
        self.answer = False
        self.pending = False
        self.since = None  # when the current approval was requested
        self.hud = None
        self.speaker = None

    def ask(self, prompt):
        self.answer = False
        self.event.clear()
        self.since = time.time()
        self.pending = True
        self.hud.log("SYSTEM", f"Approval needed: {prompt}")
        self.hud.show_confirm(True, prompt)
        self.speaker.say(f"{prompt}. Shall I proceed?")
        answered = self.event.wait(timeout=APPROVAL_TIMEOUT)
        self.pending = False
        self.since = None
        self.hud.show_confirm(False)
        result = "APPROVED" if self.answer else ("DENIED" if answered else "TIMED OUT")
        if hasattr(self.hud, "record_approval"):
            self.hud.record_approval(prompt, result)
        return self.answer

    def resolve(self, yes):
        if self.pending:
            self.answer = bool(yes)
            self.event.set()


def make_hud(classic, **callbacks):
    if not classic:
        try:
            from webui import WebHUD

            return WebHUD(**callbacks)
        except Exception as e:
            print("Dashboard unavailable, using the classic HUD:", e)
    from hud import HUD

    return HUD(**callbacks)


def make_tray(hud, listener):
    if "--no-tray" in sys.argv or "--no-window" in sys.argv or not hasattr(hud, "open_window"):
        return None
    try:
        from tray import Tray

        return Tray(on_open=hud.open_window, on_quit=hud.quit,
                    mic_state=(lambda: hud.mic_on) if listener else None, on_mic=hud.set_mic)
    except Exception as e:  # pystray missing or no tray available: the window is the app, as before
        print("Tray icon unavailable:", e)
        return None


def main():
    if sys.platform == "win32":
        from tray import already_running, tell_user

        if already_running():  # two Jarvises would fight over the mic and speakers
            tell_user("J.A.R.V.I.S. is already running. Use its icon in the system tray.")
            return
    use_voice = "--no-voice" not in sys.argv
    confirmer = Confirmer()
    busy = threading.Lock()
    hud = None
    listener = None

    def on_tool(name, args, out):
        if hasattr(hud, "tool_used"):
            hud.tool_used(name, args, out)

    def on_tool_start(name, args):
        if name == "look_at_screen":  # the slowest tool (~25 s on the local model): say so instead of going quiet
            hud.log("SYSTEM", "Taking a screenshot to look at\u2026")
            speaker.say("One moment, taking a look.")

    def on_memory(changes):
        for change in changes:
            hud.log("SYSTEM", change)

    brain = Brain(confirmer.ask, on_tool=on_tool, on_tool_start=on_tool_start, on_memory=on_memory)
    speaker = Speaker()
    confirmer.speaker = speaker

    def handle(text):
        if confirmer.pending:  # typed or spoken yes/no while waiting for approval
            confirmer.resolve(text.lower().strip() in ("y", "yes", "ok", "approve", "proceed"))
            return
        if not busy.acquire(blocking=False):
            hud.log("SYSTEM", "Still working on the previous request.")
            return

        def work():
            try:
                hud.log("YOU", text)
                hud.set_state("THINKING")
                live = None  # the JARVIS activity entry, created when the first words arrive (after any tool lines)
                streamed = []

                def speak(sentence):  # called as soon as each sentence is complete
                    if not confirmer.pending:
                        hud.set_state("SPEAKING")
                    speaker.say(sentence)

                sentences = SentenceStream(speak)

                def on_text(piece):
                    nonlocal live
                    streamed.append(piece)
                    sentences.feed(piece)
                    so_far = "".join(streamed).strip()
                    if so_far and hasattr(hud, "begin_reply"):
                        if live is None:
                            live = hud.begin_reply()
                        hud.update_reply(live, so_far)

                reply = brain.ask(text, on_text=on_text)
                sentences.close()
                if not sentences.spoken:
                    speak(speakable(reply) or "Done.")
                if live is not None:
                    hud.update_reply(live, reply)
                else:
                    hud.log("JARVIS", reply)
                hud.set_state("SPEAKING")
            finally:
                busy.release()  # ready for the next request while still talking
            speaker.wait()  # say() only queues; keep SPEAKING on screen until it finishes
            if not busy.locked() and not confirmer.pending:
                hud.set_state("STANDBY")

        threading.Thread(target=work, daemon=True).start()

    def set_mic(on):
        if listener:
            (listener.enabled.set if on else listener.enabled.clear)()

    hud = make_hud("--classic" in sys.argv, on_text=handle, on_confirm_click=confirmer.resolve, on_mic_toggle=set_mic)
    confirmer.hud = hud

    if use_voice:
        try:
            from voice import Listener

            def on_state(s):
                if not busy.locked() and not confirmer.pending:
                    hud.set_state(s)

            def voice_answer(yes, heard):
                hud.log("YOU", f"(spoken) {heard}")
                confirmer.resolve(yes)

            listener = Listener(
                speaker, handle, on_state, lambda: confirmer.since if confirmer.pending else None, voice_answer
            )
            listener.start()
            hud.log("SYSTEM", listener.mic_note or f"Listening on: {listener.mic_name}")
        except Exception as e:
            hud.log("SYSTEM", f"Voice input unavailable ({e}). Typing still works.")

    if hasattr(hud, "attach"):
        hud.attach(brain=brain, speaker=speaker, listener=listener, voice_enabled=use_voice)

    hour = datetime.datetime.now().hour
    greet = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    msg = f"{greet}, sir. All systems are online." + (" Say my name when you need me." if listener else "")
    hud.log("SYSTEM", f"Brain: {brain.label}")
    hud.log("JARVIS", msg)
    speaker.say(msg)

    def warm():
        err = brain.warm_up()
        if err:
            hud.log("SYSTEM", err)
        else:
            hud.log("SYSTEM", f"{brain.model} loaded and ready.")
            brain.keep_warm()

    threading.Thread(target=warm, daemon=True).start()
    hud.tray = make_tray(hud, listener)
    if "--no-window" in sys.argv and hasattr(hud, "url"):
        print("Dashboard (keep this link private):", hud.url, flush=True)
        hud.run(open_window=False)
    elif hasattr(hud, "open_window"):
        hud.run(start_hidden="--tray" in sys.argv)
    else:
        hud.run()


if __name__ == "__main__":
    main()
