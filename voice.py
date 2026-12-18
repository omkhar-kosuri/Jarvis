"""Ears and mouth: wake word 'Jarvis' + spoken replies (offline Windows voice)."""
import os
import queue
import re
import threading
import time

try:
    import speech_recognition as sr
except ImportError:  # typing-only mode still works without it
    sr = None

WAKE_WORDS = ("jarvis", "travis", "jervis")  # include common mishearings
YES_WORDS = {"yes", "yeah", "yep", "confirm", "confirmed", "proceed", "sure", "approve", "approved", "affirmative"}
YES_PHRASES = ("go ahead", "do it")
NO_WORDS = {"no", "nope", "don't", "dont", "not", "stop", "cancel", "deny", "denied", "negative", "abort"}


def is_yes(heard: str) -> bool:
    """True only for a clear spoken yes. Any negative word wins, so 'no, don't do it' is a no."""
    words = set(re.findall(r"[a-z']+", heard.lower()))
    if words & NO_WORDS:
        return False
    return bool(words & YES_WORDS) or any(p in heard.lower() for p in YES_PHRASES)


def speakable(text, max_sentences=3, max_chars=320):
    """What actually gets spoken: no markdown, at most a few sentences. The full text stays on screen."""
    t = re.sub(r"```.*?```", " ", text, flags=re.S)                 # code blocks
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)                # [link](url) -> link
    t = re.sub(r"`([^`]*)`", r"\1", t)                              # inline code
    t = re.sub(r"^\s*(#+|[-*\u2022]|\d+[.)])\s+", "", t, flags=re.M)  # headings, bullets, numbered lists
    t = re.sub(r"[*_#>|~]+", "", t)                                  # emphasis, quotes, tables
    t = re.sub(r"\s+", " ", t).strip()
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", t) if x]
    out = ""
    for x in sentences[:max_sentences]:
        if out and len(out) + len(x) + 1 > max_chars:
            break
        out = f"{out} {x}".strip()
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].rstrip(",;:") + "."
    if out != t:
        out += " The rest is on screen."
    return out


class Speaker:
    """Owns the Windows SAPI voice in one thread (COM objects must stay on the thread that made them).

    pyttsx3 was dropped: on Windows its runAndWait() returns instantly after the first
    utterance, so only the first reply was ever spoken.
    """

    def __init__(self, rate=1):
        self.q = queue.Queue()
        self.speaking = threading.Event()
        self.ok = True
        self.rate = rate
        self.voice_name = None
        self.last_end = 0.0  # when the last utterance finished (used to time approval answers)
        self._pending = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            voice.Rate = self.rate
            # Prefer a British male voice if installed (Microsoft George), else David.
            voices = voice.GetVoices()
            names = [voices.Item(i).GetDescription() for i in range(voices.Count)]
            for want in ("george", "ryan", "david"):
                idx = next((i for i, n in enumerate(names) if want in n.lower()), None)
                if idx is not None:
                    voice.Voice = voices.Item(idx)
                    break
            self.voice_name = voice.Voice.GetDescription().replace("Microsoft ", "").split(" - ")[0].replace(" Desktop", "")
        except Exception as e:
            print("TTS unavailable:", e)
            self.ok = False
            self.speaking.clear()
            return
        while True:
            text = self.q.get()
            try:
                voice.Speak(text, 0)  # 0 = synchronous
            except Exception as e:
                print("TTS error:", e)
            finally:
                time.sleep(0.3)  # let the room settle so we don't hear ourselves
                self.last_end = time.time()
                with self._lock:
                    self._pending -= 1
                    if self._pending == 0:
                        self.speaking.clear()

    def say(self, text):
        if not self.ok:
            self.last_end = time.time()  # nothing will be spoken; count it as already said
        if self.ok and text:
            with self._lock:
                self._pending += 1
                self.speaking.set()
            self.q.put(text)

    def wait(self, timeout=60):
        end = time.time() + timeout
        while self.speaking.is_set() and time.time() < end:
            time.sleep(0.05)


class SoundDeviceMic(sr.AudioSource if sr else object):
    """A SpeechRecognition AudioSource backed by sounddevice.

    PyAudio has no wheels for new Python versions on Windows and needs a C++ compiler
    to build; sounddevice ships PortAudio prebuilt for every version.
    """

    def __init__(self, sample_rate=16000, chunk=1024, device=None):
        self.SAMPLE_RATE = sample_rate
        self.SAMPLE_WIDTH = 2  # int16
        self.CHUNK = chunk
        self.device = device
        self.stream = None
        self._sd = None

    def __enter__(self):
        import sounddevice as sd

        self._sd = sd.RawInputStream(
            samplerate=self.SAMPLE_RATE, channels=1, dtype="int16",
            blocksize=self.CHUNK, device=self.device,
        )
        self._sd.start()
        self.stream = self
        return self

    def __exit__(self, *exc):
        if self._sd:
            self._sd.stop()
            self._sd.close()
        self.stream = None

    def read(self, frames):  # called by Recognizer as source.stream.read(CHUNK)
        data, _overflowed = self._sd.read(frames)
        return bytes(data)

    def drain(self):
        """Throw away buffered audio (e.g. Jarvis's own voice captured while speaking)."""
        n = self._sd.read_available
        if n:
            self._sd.read(n)


class Listener:
    """Continuously listens; calls on_command(text) after hearing the wake word."""

    def __init__(self, speaker, on_command, on_state, confirming_since, on_confirm_answer):
        """confirming_since() -> time an approval was requested, or None.
        on_confirm_answer(yes, heard) receives a spoken yes/no."""
        import sounddevice as sd

        if sr is None:
            raise RuntimeError("SpeechRecognition is not installed")
        sd.query_devices(kind="input")  # raises early if there is no microphone
        self.sr = sr
        self.speaker = speaker
        self.on_command = on_command
        self.on_state = on_state
        self.confirming_since = confirming_since
        self.on_confirm_answer = on_confirm_answer
        self.enabled = threading.Event()
        self.enabled.set()
        self.rec = sr.Recognizer()
        self.rec.pause_threshold = 0.9
        self.rec.phrase_threshold = 0.15  # default 0.3 s drops a short lone "Jarvis" as a click
        self.rec.dynamic_energy_threshold = True

        self.whisper = None
        self.status = "starting"

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _load_whisper(self):
        """Local, offline speech-to-text. (Google's free web recognizer now answers 401 Unauthorized.)"""
        import os

        from faster_whisper import WhisperModel

        self.status = "loading speech model"
        name = os.environ.get("JARVIS_WHISPER_MODEL", "base.en")
        self.whisper = WhisperModel(name, device="cpu", compute_type="int8")
        self.status = "ready"

    def transcribe(self, audio):
        import numpy as np

        raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = self.whisper.transcribe(
            # No initial_prompt: prompting with "Jarvis" makes Whisper drop the wake word from the text.
            samples, language="en", beam_size=1, condition_on_previous_text=False, vad_filter=False,
        )
        # Whisper invents words like "Thank you." on silence; drop low-confidence segments.
        text = " ".join(s.text for s in segments if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0)
        return text.strip().lower()

    def _hear(self, source, timeout, limit):
        """Returns (text, time the phrase started)."""
        try:
            audio = self.rec.listen(source, timeout=timeout, phrase_time_limit=limit)
        except self.sr.WaitTimeoutError:
            return "", 0.0
        started = time.time() - len(audio.frame_data) / (audio.sample_rate * audio.sample_width)
        text = self.transcribe(audio)
        if text and os.environ.get("JARVIS_DEBUG"):
            print("heard:", text, flush=True)
        return text, started

    def _overlapped_speech(self, started):
        """True if Jarvis was talking at any point since this phrase began."""
        return self.speaker.speaking.is_set() or self.speaker.last_end > started

    def _loop(self):
        import sounddevice as sd

        try:
            self._load_whisper()
        except Exception as e:
            self.status = f"speech model failed: {e}"
            print("Speech model failed to load:", e)
            return
        failures = 0
        while failures < 5:
            try:
                self._session()
                return
            except sd.PortAudioError as e:  # mic unplugged / device changed: reopen it
                failures += 1
                print("Microphone error, reopening:", e)
                time.sleep(2)
        print("Microphone keeps failing; voice input stopped.")

    def _session(self):
        mic = SoundDeviceMic()
        source = mic.__enter__()
        try:
            self.rec.adjust_for_ambient_noise(source, duration=1.0)
            while True:
                if not self.enabled.is_set() or self.speaker.speaking.is_set():
                    source.drain()
                    time.sleep(0.1)
                    continue
                since = self.confirming_since()
                if since is not None:
                    self.on_state("LISTENING")
                    heard, started = self._hear(source, 6, 4)
                    if heard and not self._overlapped_speech(started):
                        self.on_confirm_answer(is_yes(heard), heard)
                    continue
                self.on_state("STANDBY")
                heard, started = self._hear(source, 3, 10)
                if heard and self._overlapped_speech(started):
                    continue  # we caught our own voice (echo cancellation isn't perfect)
                since = self.confirming_since()
                if since is not None:
                    # An approval was requested while we were mid-listen. Only speech that began
                    # after the request and after Jarvis finished asking counts as the answer.
                    if heard and started >= since and self.speaker.last_end >= since:
                        self.on_confirm_answer(is_yes(heard), heard)
                    continue
                if not any(w in heard for w in WAKE_WORDS):
                    continue
                rest = heard
                for w in WAKE_WORDS:
                    rest = rest.replace(w, "")
                rest = rest.strip(" ,.?!")
                if not rest:
                    self.speaker.say("Yes, sir?")
                    self.speaker.wait()
                    source.drain()  # don't transcribe our own "Yes, sir?"
                    self.on_state("LISTENING")
                    rest, started = self._hear(source, 6, 15)
                    if rest and self._overlapped_speech(started):
                        rest = ""
                if rest:
                    self.on_command(rest)
        finally:
            mic.__exit__(None, None, None)
