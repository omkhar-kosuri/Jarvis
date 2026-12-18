"""Ears and mouth: wake word 'Jarvis' + spoken replies (offline Windows voice)."""
import queue
import threading
import time

WAKE = "jarvis"


class Speaker:
    """Owns the TTS engine in a single thread (pyttsx3 is not thread-safe)."""

    def __init__(self):
        self.q = queue.Queue()
        self.speaking = threading.Event()
        self.ok = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            import pyttsx3

            engine = pyttsx3.init()
            engine.setProperty("rate", 175)
            # Prefer a British male voice if installed (Microsoft George), else David.
            voices = engine.getProperty("voices")
            for want in ("george", "ryan", "david"):
                match = next((v for v in voices if want in v.name.lower()), None)
                if match:
                    engine.setProperty("voice", match.id)
                    break
        except Exception as e:
            print("TTS unavailable:", e)
            self.ok = False
            return
        while True:
            text = self.q.get()
            self.speaking.set()
            try:
                engine.say(text)
                engine.runAndWait()
            except Exception as e:
                print("TTS error:", e)
            finally:
                time.sleep(0.3)  # let the room settle so we don't hear ourselves
                if self.q.empty():
                    self.speaking.clear()

    def say(self, text):
        if self.ok and text:
            self.speaking.set()
            self.q.put(text)


class Listener:
    """Continuously listens; calls on_command(text) after hearing the wake word."""

    def __init__(self, speaker, on_command, on_state, is_confirming, on_confirm_answer):
        import speech_recognition as sr

        self.sr = sr
        self.speaker = speaker
        self.on_command = on_command
        self.on_state = on_state
        self.is_confirming = is_confirming
        self.on_confirm_answer = on_confirm_answer
        self.enabled = threading.Event()
        self.enabled.set()
        self.rec = sr.Recognizer()
        self.rec.pause_threshold = 0.9
        self.rec.dynamic_energy_threshold = True

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _hear(self, source, timeout, limit):
        try:
            audio = self.rec.listen(source, timeout=timeout, phrase_time_limit=limit)
            return self.rec.recognize_google(audio).lower()
        except (self.sr.WaitTimeoutError, self.sr.UnknownValueError):
            return ""
        except self.sr.RequestError as e:
            print("Speech service error:", e)
            time.sleep(2)
            return ""

    def _loop(self):
        try:
            mic = self.sr.Microphone()
        except Exception as e:
            print("No microphone available:", e)
            return
        with mic as source:
            self.rec.adjust_for_ambient_noise(source, duration=1.0)
            while True:
                if not self.enabled.is_set() or self.speaker.speaking.is_set():
                    time.sleep(0.2)
                    continue
                if self.is_confirming():
                    self.on_state("LISTENING")
                    heard = self._hear(source, 6, 4)
                    if heard:
                        self.on_confirm_answer(
                            any(w in heard for w in ("yes", "yeah", "confirm", "go ahead", "do it", "proceed", "sure"))
                        )
                    continue
                self.on_state("STANDBY")
                heard = self._hear(source, 3, 10)
                # Include common mishearings of the wake word
                if not any(w in heard for w in (WAKE, "travis", "jervis")):
                    continue
                rest = heard
                for w in ("jarvis", "travis", "jervis"):
                    rest = rest.replace(w, "")
                rest = rest.strip(" ,.")
                if not rest:
                    self.speaker.say("Yes, sir?")
                    while self.speaker.speaking.is_set():
                        time.sleep(0.1)
                    self.on_state("LISTENING")
                    rest = self._hear(source, 6, 15)
                if rest:
                    self.on_command(rest)
