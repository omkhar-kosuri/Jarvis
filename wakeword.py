"""Wake-word spotting: notices "Hey Jarvis" in the mic audio, so Whisper only has to transcribe commands.

Uses openWakeWord's free pretrained "hey jarvis" model (https://github.com/dscripka/openWakeWord).
Three small ONNX models run in a chain every 80 ms: audio -> mel spectrogram -> speech embedding ->
wake-word score. They run on onnxruntime, which Jarvis already has for Whisper, so this needs no extra
packages. The model files (about 3 MB) are downloaded once into models/openwakeword/ and are not part of
this repository: openWakeWord's code is Apache-2.0, its pretrained models are CC BY-NC-SA 4.0
(free for non-commercial use, with attribution).
"""
import os
import urllib.request
from pathlib import Path

import numpy as np

RELEASE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
MEL, EMBED, WAKE = "melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx"
MODEL_DIR = Path(__file__).resolve().with_name("models") / "openwakeword"
CHUNK = 1280  # 80 ms at 16 kHz: one speech embedding per chunk


def ensure_models(folder=MODEL_DIR):
    """Download the three model files on first use."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name in (MEL, EMBED, WAKE):
        path = folder / name
        if not path.exists():
            part = path.with_suffix(".part")
            urllib.request.urlretrieve(RELEASE + name, part)
            os.replace(part, path)
    return folder


class WakeWord:
    """Feed it 16 kHz 16-bit mono audio with process(); it returns how sure it is (0..1) that
    "Hey Jarvis" was just said.

    The model scores the audio in 80 ms steps, and the score depends a lot on where those steps fall:
    on a quiet far-away voice the same "Hey Jarvis" scored anywhere from 0.12 to 0.41. Three more copies,
    with the steps shifted by 20, 40 and 60 ms, fix that, but cost three times as much CPU. So only one
    copy runs all the time; when it scores even a little (a possible "Hey Jarvis"), the shifted copies
    catch up on the last 3 seconds and run until 2 quiet seconds have passed."""

    HISTORY = 3 * 16000  # audio kept for the shifted copies to catch up on
    BOOST = 2 * 16000  # how long they keep running after the last hint

    def __init__(self, folder=MODEL_DIR, shifts=(320, 640, 960), hint=0.08):
        import onnxruntime as ort

        folder = ensure_models(folder)
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1  # tiny models; leave the CPU to Whisper

        def load(name):
            sess = ort.InferenceSession(str(folder / name), sess_options=opts, providers=["CPUExecutionProvider"])
            return sess, sess.get_inputs()[0].name

        self.mel, self.mel_in = load(MEL)
        self.embed, self.embed_in = load(EMBED)
        self.wake, self.wake_in = load(WAKE)
        self.window = self.wake.get_inputs()[0].shape[1]  # embeddings the wake model looks at (16 = 1.28 s)
        # openWakeWord starts each stream from the features of background noise, not from nothing
        noise = np.random.default_rng(0).integers(-1000, 1000, 16000 * 4).astype(np.int16)
        spec = self.mels(noise)
        self.start_features = self.embeddings(np.array([spec[i:i + 76] for i in range(0, len(spec) - 75, 8)])[..., None])
        self.shifts, self.hint = shifts, hint
        self.main = _Stream(self, 0)
        self.reset()

    def mels(self, pcm):
        spec = np.squeeze(self.mel.run(None, {self.mel_in: pcm.astype(np.float32)[None]})[0])
        return spec / 10 + 2  # the scaling openWakeWord applies to match the original TensorFlow features

    def embeddings(self, mels):
        return self.embed.run(None, {self.embed_in: mels.astype(np.float32)})[0].reshape(-1, 96)

    def score(self, features):
        x = features[-self.window:][None].astype(np.float32)
        return float(np.ravel(self.wake.run(None, {self.wake_in: x})[0])[0])

    def reset(self):
        """Forget what was heard (e.g. a different microphone). It then needs about 2 seconds of audio
        before it can hear the name again."""
        self.main.reset()
        self.extra = []  # the shifted copies, while they run
        self.recent = np.zeros(0, np.int16)
        self.quiet_for = 0  # samples since the last hint, while the shifted copies run
        self.last = 0.0  # the latest score, repeated while audio arrives in pieces smaller than a step

    def process(self, pcm):
        """Add audio (int16 numpy array or bytes); returns the highest score among the new 80 ms steps
        (or the latest score again, if the audio was too short to finish a step)."""
        if isinstance(pcm, (bytes, bytearray)):
            pcm = np.frombuffer(pcm, np.int16)
        self.recent = np.concatenate((self.recent, pcm))[-self.HISTORY:]
        scores = [self.main.process(pcm)]
        if self.extra:
            scores += [stream.process(pcm) for stream in self.extra]
        elif (scores[0] or 0) >= self.hint:
            self.extra = [_Stream(self, shift) for shift in self.shifts]
            scores += [stream.process(self.recent) for stream in self.extra]  # catch up on recent audio
        scores = [x for x in scores if x is not None]
        if not scores:
            return self.last
        best = self.last = max(scores)
        if self.extra:
            self.quiet_for = 0 if best >= self.hint else self.quiet_for + len(pcm)
            if self.quiet_for > self.BOOST:
                self.extra = []
        return best


class _Stream:
    """One copy of openWakeWord's streaming feature pipeline, with its 80 ms steps shifted by `shift` samples.

    A stream starts from made-up history (the features of background noise), which can score up to about
    0.25 by itself. The wake model looks at the last 1.28 s of features, each made from 0.76 s of audio,
    so after about 2 s the history is all real. Scores before `settle` samples of real audio are ignored."""

    def __init__(self, model, shift, settle=33000):
        self.model, self.shift, self.settle = model, shift, settle
        self.reset()

    def reset(self):
        self.pending = np.zeros(0, np.int16)
        self.skip = self.shift  # dropping a few samples at the start shifts where the steps fall
        self.context = np.zeros(480, np.int16)  # 30 ms carried over so mel frames join up across steps
        self.mel_buf = np.ones((76, 32), np.float32)
        self.features = self.model.start_features[-120:]
        self.heard = 0  # samples of real audio processed since the reset

    def process(self, pcm):
        """Returns the best score among the new steps (0.0 while settling), or None if the audio
        didn't complete a step."""
        m = self.model
        if self.skip:
            drop = min(self.skip, len(pcm))
            pcm, self.skip = pcm[drop:], self.skip - drop
        self.pending = np.concatenate((self.pending, pcm))
        scores = []
        while len(self.pending) >= CHUNK:
            chunk, self.pending = self.pending[:CHUNK], self.pending[CHUNK:]
            audio = np.concatenate((self.context, chunk))
            self.context = audio[-480:]
            self.mel_buf = np.vstack((self.mel_buf, m.mels(audio)))[-970:]
            self.features = np.vstack((self.features, m.embeddings(self.mel_buf[-76:][None, :, :, None])))[-120:]
            self.heard += CHUNK
            scores.append(m.score(self.features) if self.heard >= self.settle else 0.0)
        return max(scores) if scores else None
