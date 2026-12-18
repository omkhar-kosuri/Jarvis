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


MORE_ON_SCREEN = "The rest is on screen."
_FENCE = "```"
# A sentence ends at . ! or ? followed by whitespace (so "27.3" and "v1.2" stay whole), or at a line break.
_BOUNDARY = re.compile(r"(?<=[.!?])[\"')\]]?\s+|\n+")


def clean_for_speech(t):
    """Strip markdown from one piece of text so the voice doesn't read symbols aloud."""
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)                  # [link](url) -> link
    t = re.sub(r"`([^`]*)`", r"\1", t)                                # inline code
    t = re.sub(r"^\s*(#+|[-*\u2022]|\d+[.)])\s+", "", t)              # heading, bullet, list number
    t = re.sub(r"[*_#>|~`]+", "", t)                                  # emphasis, quotes, tables
    t = re.sub(r"\s+", " ", t).strip()
    return "" if re.fullmatch(r"[\W\d]*", t) else t                   # nothing speakable (e.g. "1.")


class SentenceStream:
    """Turns streamed text into spoken sentences as soon as each one is complete.

    feed() takes text pieces as they arrive; emit(sentence) is called per finished sentence.
    Code blocks are skipped. At most `max_sentences` (and about `max_chars`) are spoken;
    if the reply is longer, close() adds "The rest is on screen."
    """

    def __init__(self, emit, max_sentences=3, max_chars=320):
        self.emit = emit
        self.max_sentences = max_sentences
        self.max_chars = max_chars
        self.buf = ""
        self.spoken = []
        self.truncated = False

    def feed(self, piece):
        if not piece:
            return
        self.buf += piece
        # Drop complete code blocks; don't look past the start of an unfinished one.
        self.buf = re.sub(r"```.*?```", "\n", self.buf, flags=re.S)
        fence = self.buf.find(_FENCE)
        scan = self.buf if fence < 0 else self.buf[:fence]
        last = 0
        for m in _BOUNDARY.finditer(scan):
            self._sentence(scan[last:m.start()] + scan[m.start():m.end()].strip())
            last = m.end()
        self.buf = self.buf[last:]

    def close(self):
        rest = self.buf.split(_FENCE)[0]  # an unclosed code block is never spoken
        self.buf = ""
        self._sentence(rest)
        if self.truncated:
            self.emit(MORE_ON_SCREEN)

    def _sentence(self, raw):
        s = clean_for_speech(raw)
        if not s:
            return
        if self.truncated:
            return
        used = sum(len(x) + 1 for x in self.spoken)
        if len(self.spoken) >= self.max_sentences or (self.spoken and used + len(s) > self.max_chars):
            self.truncated = True
            return
        if len(s) > self.max_chars:
            s = s[: self.max_chars].rsplit(" ", 1)[0].rstrip(",;:") + "."
            self.truncated = True
        self.spoken.append(s)
        self.emit(s)


def speakable(text, max_sentences=3, max_chars=320):
    """The whole reply as it would be spoken (same rules as the streaming path)."""
    out = []
    st = SentenceStream(out.append, max_sentences, max_chars)
    st.feed(text)
    st.close()
    return " ".join(out)


def level_db(pcm):
    """Loudness of a chunk of int16 audio in dB (full scale ~90 dB, a quiet room ~25-50 dB)."""
    import numpy as np

    if not len(pcm):
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(pcm.astype(np.float32)))))
    return 20 * float(np.log10(rms + 1e-9))


def loudness(pcm, floor_db=40.0, span_db=40.0):
    """0..1 loudness on a dB scale: floor_db -> 0, floor_db + span_db -> 1."""
    return max(0.0, min(1.0, (level_db(pcm) - floor_db) / span_db)) if len(pcm) else 0.0


class Speaker:
    """Jarvis's voice: Windows SAPI renders each sentence into memory and sounddevice plays it.

    Playing the audio ourselves (instead of letting SAPI play it) lets the HUD show a real
    waveform of what is being said, and lets the next sentence render while this one plays.
    If audio output through sounddevice fails, it falls back to SAPI playing directly.
    COM objects must stay on the thread that made them, so one thread owns SAPI.
    (pyttsx3 was dropped: on Windows its runAndWait() returns instantly after the first utterance.)
    """

    RATE_HZ = 22050
    SAPI_22KHZ_16BIT_MONO = 22

    def __init__(self, rate=1):
        self.q = queue.Queue()  # text waiting to be rendered
        self._play_q = queue.Queue()  # (text, rendered audio or None) waiting to be played
        self.speaking = threading.Event()
        self.ok = True
        self.rate = rate
        self.voice_name = None
        self.last_end = 0.0  # when the last utterance finished (used to time approval answers)
        self.level = 0.0  # loudness of what is being said right now, 0..1 (HUD waveform)
        self.level_at = 0.0
        self._direct = False  # True: SAPI plays by itself (no waveform)
        self._pending = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._render_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    # ----- SAPI thread -----
    def _render_loop(self):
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
            default_out = voice.AudioOutputStream
        except Exception as e:
            print("TTS unavailable:", e)
            self.ok = False
            self.speaking.clear()
            return
        try:
            import numpy as np
            import sounddevice as sd

            sd.query_devices(kind="output")
        except Exception as e:
            print("Playing speech through SAPI directly (no waveform):", e)
            self._direct = True
        while True:
            text = self.q.get()
            if self._direct:
                try:
                    voice.AudioOutputStream = default_out
                    voice.Speak(text, 0)  # 0 = synchronous
                except Exception as e:
                    print("TTS error:", e)
                self._play_q.put((text, None))
                continue
            try:
                stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
                fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
                fmt.Type = self.SAPI_22KHZ_16BIT_MONO
                stream.Format = fmt
                voice.AudioOutputStream = stream
                voice.Speak(text, 0)
                pcm = np.frombuffer(bytes(stream.GetData()), dtype=np.int16)
                self._play_q.put((text, self._trim(pcm)))
            except Exception as e:
                print("TTS error:", e)
                self._play_q.put((text, None))

    def _trim(self, pcm):
        """Cut SAPI's leading/trailing silence so sentences flow together."""
        import numpy as np

        loud = np.flatnonzero(np.abs(pcm) > 300)
        if not len(loud):
            return pcm[:0]
        start = max(0, loud[0] - int(0.04 * self.RATE_HZ))
        end = min(len(pcm), loud[-1] + int(0.12 * self.RATE_HZ))
        return pcm[start:end]

    # ----- playback thread -----
    def _play_loop(self):
        while True:
            text, pcm = self._play_q.get()
            if pcm is not None and len(pcm) and not self._direct:
                self._play(text, pcm)
            else:
                self._done_one()  # spoken directly by SAPI, or nothing to play
            self.level = 0.0
            self._settle_if_idle()

    def _play(self, text, pcm):
        """Play this utterance and any that arrive right after it on one open output stream."""
        import sounddevice as sd

        block = self.RATE_HZ // 50  # 20 ms
        uncounted = True  # this utterance hasn't been marked done yet
        try:
            with sd.OutputStream(samplerate=self.RATE_HZ, channels=1, dtype="int16", blocksize=block) as out:
                while True:
                    try:
                        for k in range(0, len(pcm), block):
                            chunk = pcm[k:k + block]
                            self.level, self.level_at = loudness(chunk), time.time()
                            out.write(chunk.reshape(-1, 1))
                    finally:
                        self._done_one()  # counted exactly once, even if the device failed mid-way
                        uncounted = False
                    try:
                        text, pcm = self._play_q.get(timeout=0.15)
                    except queue.Empty:
                        return  # leaving the block waits for the last chunk to finish playing
                    if pcm is None or not len(pcm):
                        self._done_one()
                        return
                    uncounted = True
        except Exception as e:
            print("Audio output failed; SAPI will play speech directly from now on:", e)
            self._direct = True
            if uncounted:
                self._done_one()
                self.say(text)  # not lost: SAPI says it directly

    def _done_one(self):
        with self._lock:
            self._pending -= 1
        self.last_end = time.time()

    def _settle_if_idle(self):
        """After the last sentence of a reply, wait a moment so we don't hear ourselves, then stop 'speaking'."""
        with self._lock:
            idle = self._pending <= 0 and self.q.empty() and self._play_q.empty()
        if not (idle and self.speaking.is_set()):
            return
        time.sleep(0.3)
        self.last_end = time.time()
        with self._lock:
            if self._pending <= 0:  # nothing new was said during the pause
                self.speaking.clear()

    # ----- public -----
    def say(self, text):
        if not self.ok:
            self.last_end = time.time()  # nothing will be spoken; count it as already said
        if self.ok and text:
            with self._lock:
                self._pending += 1
                self.speaking.set()
            self.q.put(text)

    def current_level(self):
        return self.level if time.time() - self.level_at < 0.25 else 0.0

    def wait(self, timeout=60):
        end = time.time() + timeout
        while self.speaking.is_set() and time.time() < end:
            time.sleep(0.05)


class SoundDeviceMic(sr.AudioSource if sr else object):
    """A SpeechRecognition AudioSource backed by sounddevice.

    PyAudio has no wheels for new Python versions on Windows and needs a C++ compiler
    to build; sounddevice ships PortAudio prebuilt for every version.
    """

    def __init__(self, sample_rate=16000, chunk=1024, device=None, on_level=None):
        self.SAMPLE_RATE = sample_rate
        self.SAMPLE_WIDTH = 2  # int16
        self.CHUNK = chunk
        self.device = device
        self.on_level = on_level  # callback(0..1 loudness) per chunk read, for the HUD waveform
        self._noise_db = None  # background noise level, tracked so any mic/room reads 0 when quiet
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
        data = bytes(data)
        self._report(data)
        return data

    def _report(self, data):
        if self.on_level and data:
            import numpy as np

            db = level_db(np.frombuffer(data, dtype=np.int16))
            # Follow quiet moments immediately, drift up slowly (~1 dB/s), so speech doesn't become "noise".
            self._noise_db = db if self._noise_db is None else min(db, self._noise_db + 0.06)
            self.on_level(max(0.0, min(1.0, (db - self._noise_db - 6) / 30)))

    def drain(self):
        """Throw away buffered audio (e.g. Jarvis's own voice captured while speaking)."""
        n = self._sd.read_available
        if n:
            data, _ = self._sd.read(n)
            self._report(bytes(data))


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
        self.level = 0.0  # mic loudness 0..1 (HUD waveform)
        self.level_at = 0.0

    def _on_level(self, value):
        self.level, self.level_at = value, time.time()

    def current_level(self):
        """Mic loudness right now; 0 when the mic isn't being read (muted, or busy transcribing)."""
        return self.level if time.time() - self.level_at < 0.3 else 0.0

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
        mic = SoundDeviceMic(on_level=self._on_level)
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
