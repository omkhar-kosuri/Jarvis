"""J.A.R.V.I.S. - run with:  python main.py   (add --no-voice for typing only)"""
import datetime
import os
import sys
import threading

from dotenv import load_dotenv

load_dotenv()

if not os.environ.get("ANTHROPIC_API_KEY"):
    print("Missing ANTHROPIC_API_KEY. Copy .env.example to .env and paste your key.")
    sys.exit(1)

from brain import Brain  # noqa: E402
from hud import HUD  # noqa: E402
from voice import Speaker  # noqa: E402


class Confirmer:
    """Lets the brain thread pause until you approve (button, typing or voice)."""

    def __init__(self):
        self.event = threading.Event()
        self.answer = False
        self.pending = False
        self.hud = None
        self.speaker = None

    def ask(self, prompt):
        self.answer = False
        self.event.clear()
        self.pending = True
        self.hud.log("SYSTEM", f"Approval needed: {prompt}")
        self.hud.show_confirm(True)
        self.speaker.say(f"{prompt}. Shall I proceed?")
        self.event.wait(timeout=45)
        self.pending = False
        self.hud.show_confirm(False)
        return self.answer

    def resolve(self, yes):
        if self.pending:
            self.answer = bool(yes)
            self.event.set()


def main():
    use_voice = "--no-voice" not in sys.argv
    confirmer = Confirmer()
    brain = Brain(confirmer.ask)
    speaker = Speaker()
    confirmer.speaker = speaker
    busy = threading.Lock()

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
                reply = brain.ask(text)
                hud.log("JARVIS", reply)
                hud.set_state("SPEAKING")
                speaker.say(reply)
            finally:
                busy.release()
                hud.set_state("STANDBY")

        threading.Thread(target=work, daemon=True).start()

    def set_mic(on):
        if listener:
            (listener.enabled.set if on else listener.enabled.clear)()

    hud = HUD(on_text=handle, on_confirm_click=confirmer.resolve, on_mic_toggle=set_mic)
    confirmer.hud = hud

    listener = None
    if use_voice:
        try:
            from voice import Listener

            def on_state(s):
                if not busy.locked() and not confirmer.pending:
                    hud.set_state(s)

            listener = Listener(
                speaker, handle, on_state, lambda: confirmer.pending, confirmer.resolve
            )
            listener.start()
        except Exception as e:
            hud.log("SYSTEM", f"Voice input unavailable ({e}). Typing still works.")

    hour = datetime.datetime.now().hour
    greet = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    msg = f"{greet}, sir. All systems are online." + (" Say my name when you need me." if listener else "")
    hud.log("JARVIS", msg)
    speaker.say(msg)
    hud.run()


if __name__ == "__main__":
    main()
