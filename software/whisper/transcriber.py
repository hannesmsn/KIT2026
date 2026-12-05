#!/usr/bin/env python3
"""KIT2026 speech-to-text: audio in -> utterances -> whisper.cpp -> timestamped text.

Runs on the Jetson next to `whisper-server` (whisper.cpp, CUDA build, see install_jetson.sh).
whisper-server keeps the model loaded on the GPU and listens on 127.0.0.1:8178; this
program cuts the incoming audio into utterances, sends each one to it, filters Whisper's
usual hallucinations and publishes the text with Jetson `time.monotonic_ns()` timestamps:

    http://192.168.55.1:8081/                  live transcript page (open on the laptop)
    http://192.168.55.1:8081/events            Server-Sent Events, one JSON object per result
    http://192.168.55.1:8081/transcripts.json  last 200 final results
    http://192.168.55.1:8081/stats.json        input level, VAD threshold, timings
    http://192.168.55.1:8081/raw.json          last 300 raw events: every Whisper run with
                                               all its segments (kept or why not), and every
                                               utterance the VAD dropped as too short
    http://192.168.55.1:8081/config            the settings below, as JSON; POST /control
                                               with some of them changes them while running

Audio inputs (--input, may be given several times; append @RATE for other rates):
    tcp:5700          raw signed 16-bit mono PCM over TCP (rate --rate, default 16000);
                      laptop_mic.py streams the laptop microphone here
    tcp:5701@48000    the same at 48 kHz: tools/doa_live.py --speech-to sends Feather mic
                      A0 here while it does the direction finding on all three mics
    alsa:hw:2,0       an ALSA capture device on the Jetson (USB microphone), via arecord
    wav:clip.wav      a WAV file, played in real time (add --fast for as fast as possible)
    stdin             raw signed 16-bit mono PCM on stdin

From other Python code on the Jetson (e.g. the Feather mic receiver, later):

    from transcriber import Transcriber
    tr = Transcriber(on_result=print)            # uses the running whisper-server
    tr.feed(samples, t_ns=t_first_sample, rate=48000)   # any rate, int or float samples
    ...
    tr.close()

Each result is a dict:
    {"type": "final" | "partial", "utt": 12, "t_start_ns": ..., "t_end_ns": ...,
     "text": "...", "language": "en", "segments": [{"t_start_ns", "t_end_ns", "text",
     "no_speech_prob", "avg_logprob"}, ...], "audio_s": 2.4, "infer_ms": 310, ...}
Partials are early guesses for an utterance that is still going on; the final with the
same "utt" number replaces them.

Raw events ({"type": "raw", ...}) are for looking at what Whisper did: "kind" is "final",
"partial", "vad_drop" (too little voiced audio, never sent) or "error"; "segments" holds
every segment Whisper returned with "kept" and, if dropped, "why".
"""

import argparse
import io
import itertools
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

RATE = 16000                     # Whisper's sample rate
FRAME = 320                      # 20 ms VAD frames at 16 kHz
DEFAULT_SERVER = "http://127.0.0.1:8178"

# Things Whisper says over silence or noise (learned from subtitled video). Dropped when
# they are the whole utterance and the decoder wasn't confident.
HALLUCINATIONS = {
    "you", "thank you", "thanks", "thank you very much", "thanks for watching",
    "thank you for watching", "thanks for watching and see you next time", "bye", "okay",
    "so", "the end", "subtitles by the amaraorg community", "amaraorg",
    "untertitel im auftrag des zdf 2017", "untertitel im auftrag des zdf fr funk 2017",
    "untertitel der amaraorg community", "untertitelung des zdf 2020", "vielen dank",
    "danke", "tschss", "copyright wdr 2021",
}


def now_ns():
    return time.monotonic_ns()


# --------------------------------------------------------------------------- resampling

class Resampler:
    """Streaming low-pass + resample to 16 kHz. Keeps state between chunks, so chunk
    boundaries leave no clicks. Adds a constant delay of `delay_s`, which feed() takes off the timestamps."""

    def __init__(self, rate_in):
        self.rate_in = float(rate_in)
        self.step = self.rate_in / RATE
        if self.step == 1.0:
            self.taps = None
            self.delay_s = 0.0
            return
        n = 63
        fc = 0.45 * RATE / self.rate_in                     # cut-off, cycles per input sample
        k = np.arange(n) - (n - 1) / 2
        h = 2 * fc * np.sinc(2 * fc * k) * np.blackman(n)
        self.taps = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(n - 1, np.float32)
        self.buf = np.zeros(1, np.float32)                  # last filtered sample
        self.pos = 0.0                                      # next output, index into buf
        # Output sample k sits at input index k*step - 1 - (n-1)/2 (the leading
        # sample of `buf` plus the FIR's group delay): it is this much older.
        self.delay_s = ((n - 1) / 2 + 1) / self.rate_in

    def process(self, x):
        if self.taps is None:
            return x
        y = np.convolve(np.concatenate([self.hist, x]), self.taps, mode="valid")
        self.hist = np.concatenate([self.hist, x])[-(len(self.taps) - 1):]
        buf = np.concatenate([self.buf, y.astype(np.float32)])
        last = len(buf) - 1
        if self.pos > last:
            self.pos -= last
            self.buf = buf[-1:]
            return np.zeros(0, np.float32)
        idx = np.arange(self.pos, last, self.step)
        out = np.interp(idx, np.arange(len(buf)), buf).astype(np.float32)
        self.pos = (idx[-1] + self.step if len(idx) else self.pos) - last
        self.buf = buf[-1:]
        return out


def to_float(samples):
    """int16/int32/uint ADC/float array -> float32 roughly in -1..1 (DC removed later)."""
    a = np.asarray(samples)
    if a.dtype == np.int16:
        return a.astype(np.float32) / 32768.0
    if a.dtype == np.int32:
        return a.astype(np.float32) / 2147483648.0
    if a.dtype == np.uint16:                                # e.g. 12-bit ADC counts
        return (a.astype(np.float32) - 2048.0) / 2048.0
    if a.dtype == np.uint8:
        return (a.astype(np.float32) - 128.0) / 128.0
    return a.astype(np.float32)


# --------------------------------------------------------------------------- VAD

class Segmenter:
    """Energy VAD with an adaptive noise floor. Cuts 16 kHz audio into utterances.

    A frame counts as loud when it is `snr_db` above the noise floor. `start_ms` of loud
    frames start an utterance (with `preroll_ms` of audio before it); `hang_ms` of quiet
    end it. Utterances longer than `max_s` are cut there. This only decides what to send
    to Whisper; the confidence filters in clean_segments() then drop what wasn't speech.
    """

    def __init__(self, snr_db=10.0, min_db=-62.0, start_ms=80, hang_ms=900,
                 preroll_ms=300, max_s=12.0, min_voiced_ms=250, partial_s=1.0):
        self.snr_db = snr_db
        self.min_db = min_db
        self.start_n = max(1, start_ms // 20)
        self.hang_n = max(1, hang_ms // 20)
        self.pre_n = max(1, preroll_ms // 20)
        self.max_n = int(max_s * 50)
        self.min_voiced_n = max(1, min_voiced_ms // 20)
        self.partial_n = int(partial_s * 50) if partial_s else 0
        self.floor = None
        self.level_db = -120.0
        self.pending = np.zeros(0, np.float32)
        self.pre = deque(maxlen=self.pre_n)                 # (frame, index) before speech
        self.loud_run = []                                  # candidate start frames
        self.utt = None                                     # list of frames when in speech
        self.utt_start = 0                                  # frame index of utt[0]
        self.voiced = 0
        self.quiet = 0
        self.next_partial = 0
        self.frame_index = 0                                # frames seen so far
        self.last_drop = (0.0, 0.0)                         # (length s, voiced s)

    @property
    def threshold_db(self):
        return max((self.floor if self.floor is not None else -90.0) + self.snr_db,
                   self.min_db)

    def push(self, x):
        """Feed 16 kHz float audio. Yields ("final"|"partial", start_frame, audio)."""
        x = np.concatenate([self.pending, x]) if len(self.pending) else x
        n = len(x) // FRAME
        self.pending = x[n * FRAME:].copy()
        for i in range(n):
            yield from self._frame(x[i * FRAME:(i + 1) * FRAME])

    def _frame(self, f):
        idx = self.frame_index
        self.frame_index += 1
        db = 10.0 * np.log10(float(np.dot(f, f)) / FRAME + 1e-12)
        self.level_db = db
        if self.floor is None:
            self.floor = db
        # The floor follows quiet frames quickly and loud ones slowly (time constant
        # ~2 s outside speech, ~20 s inside), so steady noise is learned but speech isn't.
        if db < self.floor:
            self.floor += 0.2 * (db - self.floor)
        else:
            self.floor += (0.001 if self.utt is not None else 0.01) * (db - self.floor)
        loud = db > self.threshold_db

        if self.utt is None:
            if loud:
                self.loud_run.append(f)
                if len(self.loud_run) >= self.start_n:
                    pre = list(self.pre)
                    self.utt = pre + self.loud_run
                    self.utt_start = idx - len(self.utt) + 1
                    self.voiced = len(self.loud_run)
                    self.quiet = 0
                    self.loud_run = []
                    self.pre.clear()
                    self.next_partial = len(self.utt) + self.partial_n
            else:
                for g in self.loud_run:
                    self.pre.append(g)
                self.loud_run = []
                self.pre.append(f)
            return

        self.utt.append(f)
        if db > self.threshold_db - 3.0:                    # 3 dB hysteresis
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if self.quiet >= self.hang_n:
            keep = len(self.utt) - self.quiet + min(self.quiet, 10)   # keep 200 ms tail
            yield from self._close(keep)
        elif len(self.utt) >= self.max_n:
            yield from self._close(len(self.utt), continue_speech=True)
        elif self.partial_n and len(self.utt) >= self.next_partial:
            self.next_partial = len(self.utt) + self.partial_n
            yield "partial", self.utt_start, np.concatenate(self.utt)

    def _close(self, keep, continue_speech=False):
        frames, start, voiced = self.utt[:keep], self.utt_start, self.voiced
        if continue_speech:
            self.utt = []
            self.utt_start = start + keep
            self.voiced = 0
            self.next_partial = self.partial_n
        else:
            self.utt = None
        if voiced >= self.min_voiced_n and frames:
            yield "final", start, np.concatenate(frames)
        else:
            self.last_drop = (len(frames) * FRAME / RATE, voiced * FRAME / RATE)
            yield "drop", start, None

    def flush(self):
        """End of stream: close an utterance that is still open."""
        self.loud_run = []
        if self.utt:
            yield from self._close(len(self.utt))
        self.utt = None


# --------------------------------------------------------------------------- whisper-server

def wav_bytes(audio):
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype("<i2").tobytes()
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return b.getvalue()


class WhisperClient:
    """Talks to whisper.cpp's whisper-server (POST /inference, verbose_json)."""

    def __init__(self, url=DEFAULT_SERVER, timeout=30.0):
        self.url = url.rstrip("/")
        self.timeout = timeout

    def ready(self):
        try:
            with urllib.request.urlopen(self.url + "/", timeout=1.0) as r:
                return r.status == 200
        except (OSError, urllib.error.URLError):
            return False

    def transcribe(self, audio, language="en", prompt="", vad=False):
        fields = {
            "response_format": "verbose_json",
            "temperature": "0.0",
            "temperature_inc": "0.2",
            "language": language,
            "no_language_probabilities": "true",
            "suppress_nst": "true",
            "vad": "true" if vad else "false",
        }
        if prompt:
            fields["prompt"] = prompt
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                         f"\r\n\r\n{v}\r\n".encode())
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                     f'filename="utt.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode())
        parts.append(wav_bytes(audio))
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            self.url + "/inference", data=b"".join(parts), method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            res = json.loads(r.read().decode("utf-8", "replace"))
        if "error" in res:
            raise RuntimeError(res["error"])
        return res

    def language_probs(self, audio):
        """{code: probability} of the languages Whisper hears in `audio` (one extra pass)."""
        b = uuid.uuid4().hex
        fields = {"response_format": "verbose_json", "language": "auto",
                  "detect_language": "true", "no_language_probabilities": "false"}
        parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="file"; '
                     f'filename="utt.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode())
        parts += [wav_bytes(audio), f"\r\n--{b}--\r\n".encode()]
        req = urllib.request.Request(
            self.url + "/inference", data=b"".join(parts), method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace")).get("language_probabilities") or {}


# whisper-server reports the language by name; the codes the transcriber can be limited to
LANG_NAMES = {"german": "de", "english": "en", "french": "fr", "italian": "it",
              "spanish": "es", "dutch": "nl"}


def normalise_text(s):
    return re.sub(r"[^a-z0-9äöüß ]+", "", s.lower().replace("-", " ")).strip()


HALLUCINATION_MODES = ("off", "unsure", "always")


def judge_segments(res, min_logprob=-1.0, max_no_speech=0.6, hallucinations="unsure"):
    """Every segment Whisper returned, with "kept" and (if not) "why".

    Dropped: [BLANK_AUDIO]-style tags and empty text; no_speech_prob > max_no_speech
    together with avg_logprob < -0.5; avg_logprob < min_logprob; and a whole utterance that
    is one of Whisper's usual phrases over noise (HALLUCINATIONS): never ("off"), when the
    decoder wasn't sure ("unsure": no_speech > 0.1 or logprob < -0.4) or "always"."""
    out = []
    for s in res.get("segments", []):
        raw = s.get("text", "")
        text = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", "", raw).strip()
        nsp = float(s.get("no_speech_prob", 0.0))
        alp = float(s.get("avg_logprob", 0.0))
        why = None
        if not text or not re.search(r"\w", text):
            why = "no words"
        elif alp < min_logprob:
            why = f"logprob {alp:.2f} < {min_logprob:g}"
        elif nsp > max_no_speech and alp < -0.5:
            why = f"no_speech {nsp:.2f} > {max_no_speech:g}"
        out.append({"start": float(s.get("start", 0.0)), "end": float(s.get("end", 0.0)),
                    "text": text or raw.strip(), "no_speech_prob": round(nsp, 3),
                    "avg_logprob": round(alp, 3), "kept": why is None, "why": why})
    kept = [o for o in out if o["kept"]]
    if len(kept) == 1 and normalise_text(kept[0]["text"]) in HALLUCINATIONS and (
            hallucinations == "always" or hallucinations == "unsure" and (
                kept[0]["no_speech_prob"] > 0.1 or kept[0]["avg_logprob"] < -0.4)):
        kept[0]["kept"], kept[0]["why"] = False, "usual phrase over noise"
    return out


def clean_segments(res, min_logprob=-1.0, max_no_speech=0.6, hallucinations="unsure"):
    """Keep the segments Whisper was reasonably sure of; strip [BLANK_AUDIO] etc."""
    return [{k: o[k] for k in ("start", "end", "text", "no_speech_prob", "avg_logprob")}
            for o in judge_segments(res, min_logprob, max_no_speech, hallucinations)
            if o["kept"]]


# --------------------------------------------------------------------------- transcriber

class Transcriber:
    """Feed audio in, get timestamped text out (callback `on_result(dict)`).

    All times are `time.monotonic_ns()` of this machine. `feed(x, t_ns, rate)` takes the
    time of the chunk's first sample; without one, the chunk is taken to end now.
    """

    def __init__(self, server_url=DEFAULT_SERVER, on_result=None, language="en",
                 prompt="", server_vad=False, partials=True, segmenter=None,
                 min_logprob=-1.0, max_no_speech=0.6, source="", ids=None,
                 hallucinations="unsure", on_raw=None):
        self.source = source           # label in every result, e.g. "tcp:5701"
        self.ids = ids if ids is not None else itertools.count(1)   # shared between inputs
        self.last_feed = 0.0
        self.client = WhisperClient(server_url)
        self.on_result = on_result
        self.language = language
        self.prompt = prompt
        self.server_vad = server_vad
        self.min_logprob = min_logprob
        self.max_no_speech = max_no_speech
        self.hallucinations = hallucinations
        self.lang_lock = {}            # "de+en": utterance id -> the language chosen for it
        self.on_raw = on_raw           # callback for "raw" events (see the module docs)
        self.seg = segmenter or Segmenter(partial_s=1.0 if partials else 0)
        self.lock = threading.Lock()
        self.rate = None
        self.resampler = None
        self.t0_ns = None              # time of 16 kHz output sample 0
        self.n_in = 0                  # input samples fed since t0
        self.dc = 0.0
        self.utt_id = 0
        self.open_utt = None           # utterance id currently being spoken
        self.finals = deque()
        self.partial = None
        self.cv = threading.Condition()
        self.stats = {"utterances": 0, "dropped": 0, "empty": 0, "partials": 0,
                      "errors": 0, "last_infer_ms": None, "last_rtf": None,
                      "last_error": None, "queue": 0, "audio_s": 0.0}
        self._stop = False
        self.worker = threading.Thread(target=self._work, name="whisper", daemon=True)
        self.worker.start()

    # ---- input side
    def feed(self, samples, t_ns=None, rate=RATE):
        x = to_float(samples).reshape(-1)
        if not len(x):
            return
        with self.lock:
            if rate != self.rate:
                self._reset_timeline()
                self.rate = rate
                self.resampler = Resampler(rate)
            if t_ns is None:
                t_ns = now_ns() - int(len(x) * 1e9 / rate)
            if self.t0_ns is None:
                self.t0_ns = t_ns - int(self.resampler.delay_s * 1e9)
            else:
                expected = self.t0_ns + self.n_in * 1e9 / rate
                err = t_ns - self.resampler.delay_s * 1e9 - expected
                if abs(err) > 0.25e9:                       # gap or jump: restart
                    self._flush_locked()
                    self._reset_timeline()
                    self.rate = rate
                    self.resampler = Resampler(rate)
                    self.t0_ns = t_ns - int(self.resampler.delay_s * 1e9)
                else:                                       # follow slow drift
                    self.t0_ns += int(0.02 * err)
            self.last_feed = time.monotonic()
            self.n_in += len(x)
            self.dc += 0.05 * (float(x.mean()) - self.dc)  # ADC offset / DC
            y = self.resampler.process(x - self.dc)
            self.stats["audio_s"] += len(x) / rate
            for kind, start_frame, audio in self.seg.push(y):
                self._emit(kind, start_frame, audio)

    def flush(self):
        """End of stream: finish the utterance in progress."""
        with self.lock:
            self._flush_locked()

    def _flush_locked(self):
        for kind, start_frame, audio in self.seg.flush():
            self._emit(kind, start_frame, audio)

    def _reset_timeline(self):
        self.t0_ns = None
        self.n_in = 0
        self.seg = Segmenter(snr_db=self.seg.snr_db, min_db=self.seg.min_db,
                             start_ms=self.seg.start_n * 20, hang_ms=self.seg.hang_n * 20,
                             preroll_ms=self.seg.pre_n * 20, max_s=self.seg.max_n / 50,
                             min_voiced_ms=self.seg.min_voiced_n * 20,
                             partial_s=self.seg.partial_n / 50)

    def _emit(self, kind, start_frame, audio):
        if self.open_utt is None:
            self.open_utt = next(self.ids)
        uid = self.open_utt
        if kind in ("final", "drop"):
            self.open_utt = None
        if kind == "drop":
            self.stats["dropped"] += 1
            length, voiced = self.seg.last_drop
            self._raw({"kind": "vad_drop", "utt": uid, "audio_s": round(length, 2),
                       "why": f"only {voiced * 1000:.0f} ms above the threshold "
                              f"(needs {self.seg.min_voiced_n * 20} ms)"})
            with self.cv:
                if self.partial and self.partial[0] == uid:
                    self.partial = None
            return
        t_start = self.t0_ns + int(start_frame * FRAME * 1e9 / RATE)
        job = (uid, kind, t_start, audio)
        with self.cv:
            if kind == "final":
                self.finals.append(job)
                if self.partial and self.partial[0] == uid:
                    self.partial = None
            else:
                self.partial = job                          # only the newest partial
            self.stats["queue"] = len(self.finals)
            self.cv.notify()

    # ---- whisper side
    def _work(self):
        while True:
            with self.cv:
                while not self._stop and not self.finals and not self.partial:
                    self.cv.wait()
                if self._stop and not self.finals:
                    return
                if self.finals:
                    job = self.finals.popleft()
                else:
                    job, self.partial = self.partial, None
                self.stats["queue"] = len(self.finals)
            self._run(*job)

    def _raw(self, ev):
        if self.on_raw:
            ev.update(type="raw", source=self.source, wall_time=time.time())
            self.on_raw(ev)

    def _transcribe(self, uid, audio):
        """One Whisper run. Returns (result, language code asked for).

        language "de+en" (any codes joined by +): the first run of an utterance lets
        Whisper detect the language; if it is one of the allowed ones, that language is
        locked for the utterance's later partials and its final, so they skip detection (a
        whole extra encoder pass: about 1 s with large-v3-turbo). If Whisper detects another
        language, it is asked for the probabilities and the run is repeated with the likeliest
        allowed one."""
        allowed = self.language.split("+") if "+" in self.language else None
        if not allowed:
            return self.client.transcribe(audio, self.language, self.prompt,
                                          self.server_vad), self.language
        if uid in self.lang_lock:
            lang = self.lang_lock[uid]
            return self.client.transcribe(audio, lang, self.prompt, self.server_vad), lang
        res = self.client.transcribe(audio, "auto", self.prompt, self.server_vad)
        lang = LANG_NAMES.get(res.get("language"), res.get("language"))
        if lang not in allowed:
            probs = self.client.language_probs(audio)
            lang = max(allowed, key=lambda c: probs.get(c, 0.0))
            res = self.client.transcribe(audio, lang, self.prompt, self.server_vad)
        self.lang_lock[uid] = lang
        while len(self.lang_lock) > 50:                    # utterances that never got a final
            self.lang_lock.pop(next(iter(self.lang_lock)))
        return res, lang

    def _run(self, uid, kind, t_start, audio):
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        gain = min(0.5 / peak, 100.0) if peak > 1e-4 else 1.0
        audio = audio * gain                                # quiet mics: bring up to -6 dBFS
        dur = len(audio) / RATE
        info = {"kind": kind, "utt": uid, "audio_s": round(dur, 2),
                "peak_dbfs": round(20 * np.log10(max(peak, 1e-6)), 1),
                "gain_db": round(20 * np.log10(gain), 1), "language_set": self.language}
        t = time.perf_counter()
        try:
            res, lang = self._transcribe(uid, audio)
        except Exception as e:                              # server down, timeout, ...
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{type(e).__name__}: {e}"
            self._raw(dict(info, kind="error", why=self.stats["last_error"]))
            return
        finally:
            if kind == "final":
                self.lang_lock.pop(uid, None)
        info["language_used"] = lang
        ms = (time.perf_counter() - t) * 1000
        judged = judge_segments(res, self.min_logprob, self.max_no_speech, self.hallucinations)
        segs = [o for o in judged if o["kept"]]
        self._raw(dict(info, infer_ms=round(ms), language=res.get("language"),
                       segments=[{k: o[k] for k in ("text", "start", "end", "avg_logprob",
                                                    "no_speech_prob", "kept", "why")}
                                 for o in judged]))
        if kind == "final":
            self.stats["utterances"] += 1
            self.stats["last_infer_ms"] = round(ms)
            self.stats["last_rtf"] = round(ms / 1000 / max(dur, 1e-3), 3)
            self.stats["last_error"] = None
        else:
            self.stats["partials"] += 1
        if not segs:
            if kind == "final":
                self.stats["empty"] += 1
            if kind == "final" and self.on_result:          # tells displays to drop partials
                self.on_result({"type": "final", "utt": uid, "text": "", "segments": [],
                                "source": self.source,
                                "t_start_ns": t_start,
                                "t_end_ns": t_start + int(dur * 1e9)})
            return
        out = {
            "type": kind, "utt": uid, "source": self.source,
            "t_start_ns": t_start + int(segs[0]["start"] * 1e9),
            "t_end_ns": t_start + int(min(segs[-1]["end"], dur) * 1e9),
            "text": " ".join(s["text"] for s in segs),
            "language": LANG_NAMES.get(res.get("language"), res.get("language", lang)),
            "segments": [{"t_start_ns": t_start + int(s["start"] * 1e9),
                          "t_end_ns": t_start + int(min(s["end"], dur) * 1e9),
                          "text": s["text"], "no_speech_prob": s["no_speech_prob"],
                          "avg_logprob": s["avg_logprob"]} for s in segs],
            "utt_start_ns": t_start,
            "audio_s": round(dur, 2),
            "infer_ms": round(ms),
            "wall_time": time.time(),
        }
        if self.on_result:
            self.on_result(out)

    # settings that POST /control can change while running (name: type, check)
    SETTINGS = {
        "language": str, "prompt": str, "snr_db": float, "min_db": float,
        "start_ms": int, "hang_ms": int, "min_voiced_ms": int, "preroll_ms": int,
        "max_utterance_s": float, "partial_s": float, "min_logprob": float,
        "max_no_speech": float, "hallucinations": str,
    }

    def config(self):
        g = self.seg
        return {"language": self.language, "prompt": self.prompt, "snr_db": g.snr_db,
                "min_db": g.min_db, "start_ms": g.start_n * 20, "hang_ms": g.hang_n * 20,
                "min_voiced_ms": g.min_voiced_n * 20, "preroll_ms": g.pre_n * 20,
                "max_utterance_s": g.max_n / 50, "partial_s": g.partial_n / 50,
                "min_logprob": self.min_logprob, "max_no_speech": self.max_no_speech,
                "hallucinations": self.hallucinations}

    def apply(self, cmd):
        """Change settings (names as in config()); unknown names raise ValueError."""
        new = {}
        for k, v in cmd.items():
            if k not in self.SETTINGS:
                raise ValueError(f"unknown setting {k!r}")
            new[k] = self.SETTINGS[k](v)
        if new.get("hallucinations", "unsure") not in HALLUCINATION_MODES:
            raise ValueError(f"hallucinations: one of {HALLUCINATION_MODES}")
        frames = lambda ms: max(1, int(ms) // 20)
        with self.lock:
            g = self.seg
            for k, v in new.items():
                if k in ("language", "prompt", "min_logprob", "max_no_speech", "hallucinations"):
                    setattr(self, k, v)
                elif k in ("snr_db", "min_db"):
                    setattr(g, k, v)
                elif k == "start_ms":
                    g.start_n = frames(v)
                elif k == "hang_ms":
                    g.hang_n = frames(v)
                elif k == "min_voiced_ms":
                    g.min_voiced_n = frames(v)
                elif k == "preroll_ms":
                    g.pre_n = frames(v)
                    g.pre = deque(g.pre, maxlen=g.pre_n)
                elif k == "max_utterance_s":
                    g.max_n = max(50, int(v * 50))
                elif k == "partial_s":
                    g.partial_n = int(v * 50) if v > 0 else 0

    def status(self):
        s = dict(self.stats)
        s["audio_s"] = round(s["audio_s"], 1)
        s.update(level_db=round(self.seg.level_db, 1),
                 floor_db=round(self.seg.floor, 1) if self.seg.floor is not None else None,
                 threshold_db=round(self.seg.threshold_db, 1),
                 speaking=self.seg.utt is not None, language=self.language,
                 input_rate=self.rate, server=self.client.url, source=self.source,
                 server_up=self.client.ready())
        return s

    def close(self):
        self.flush()
        with self.cv:
            self._stop = True
            self.cv.notify()
        self.worker.join(timeout=60)


# --------------------------------------------------------------------------- inputs

def read_exact(f, n):
    b = b""
    while len(b) < n:
        c = f.read(n - len(b))
        if not c:
            return b
        b += c
    return b


def pump(stream, tr, rate, chunk_ms=20):
    """Read raw s16le mono from a file-like object until EOF."""
    nbytes = int(rate * chunk_ms / 1000) * 2
    while True:
        b = read_exact(stream, nbytes)
        if len(b) < 2:
            break
        x = np.frombuffer(b[:len(b) // 2 * 2], "<i2")
        tr.feed(x, now_ns() - int(len(x) * 1e9 / rate), rate)
    tr.flush()


def run_tcp(port, tr, rate):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(1)
    print(f"audio: waiting for raw s16le {rate} Hz mono on tcp :{port}", flush=True)
    while True:
        conn, addr = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print(f"audio: {addr[0]} connected", flush=True)
        try:
            with conn, conn.makefile("rb") as f:
                pump(f, tr, rate)
        except OSError as e:
            print(f"audio: {e}", flush=True)
            tr.flush()
        print(f"audio: {addr[0]} disconnected", flush=True)


def run_alsa(device, tr, rate):
    cmd = ["arecord", "-q", "-D", device, "-f", "S16_LE", "-c", "1", "-r", str(rate),
           "-t", "raw", "--buffer-time=100000", "--period-time=20000"]
    while True:
        print("audio: " + " ".join(cmd), flush=True)
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        pump(p.stdout, tr, rate)
        p.wait()
        print(f"audio: arecord exited ({p.returncode}), retrying in 2 s", flush=True)
        time.sleep(2)


def load_wav(path):
    with wave.open(path, "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
    elif width == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float32) / 2147483648
    elif width == 1:
        x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128) / 128
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        x = ((b[:, 0].astype(np.int32) << 8) | (b[:, 1].astype(np.int32) << 16)
             | (b[:, 2].astype(np.int32) << 24)).astype(np.float32) / 2147483648
    else:
        raise ValueError(f"{path}: {width * 8}-bit WAV not supported")
    return x.reshape(-1, ch)[:, 0].copy(), rate     # first channel = mic 1


def run_wav(path, tr, fast=False, chunk_ms=20):
    x, rate = load_wav(path)
    n = int(rate * chunk_ms / 1000)
    x = np.concatenate([x, np.zeros(int(rate * 1.5), np.float32)])   # let it end
    t0 = now_ns()
    print(f"audio: {path}: {len(x) / rate:.1f} s at {rate} Hz", flush=True)
    for i in range(0, len(x), n):
        t = t0 + int(i * 1e9 / rate)
        if not fast:
            wait = (t + n * 1e9 / rate - now_ns()) / 1e9
            if wait > 0:
                time.sleep(wait)
        tr.feed(x[i:i + n], t, rate)
    tr.flush()


# --------------------------------------------------------------------------- web page

PAGE = """<!doctype html><meta charset=utf-8><title>KIT2026 speech</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>
body{font:16px system-ui,sans-serif;margin:0;background:#111;color:#eee}
header{display:flex;gap:16px;align-items:center;padding:10px 16px;background:#1c1c1c;
 position:sticky;top:0;flex-wrap:wrap}
h1{font-size:16px;margin:0;font-weight:600}
#meter{position:relative;width:220px;height:12px;background:#333;border-radius:6px;overflow:hidden}
#lvl{position:absolute;left:0;top:0;bottom:0;background:#4caf50;width:0}
#thr{position:absolute;top:0;bottom:0;width:2px;background:#ffb300}
.small{font-size:13px;color:#aaa}
#log{padding:8px 16px 80px}
.u{padding:6px 0;border-bottom:1px solid #222;display:flex;gap:12px}
.t{color:#888;font:13px ui-monospace,monospace;min-width:150px;padding-top:3px}
.x{font-size:20px;line-height:1.35}
.p .x{color:#999;font-style:italic}
select{background:#222;color:#eee;border:1px solid #444;border-radius:4px}
</style>
<header><h1>KIT2026 speech</h1>
<div id=meter><div id=lvl></div><div id=thr></div></div>
<span id=st class=small>connecting…</span>
<label class=small>language <select id=lang>
<option>de+en</option><option>en</option><option>de</option><option>auto</option></select></label></header>
<div id=log></div>
<script>
const log=document.getElementById('log'),rows={};
function fmt(ns,wall){const d=wall?new Date(wall*1000):new Date();
 return d.toLocaleTimeString([], {hour12:false})}
function show(r){if(r.type!=='final'&&r.type!=='partial')return; let el=rows[r.utt];
 if(r.type==='final'&&!r.text){if(el){el.remove();delete rows[r.utt]}return}
 if(!el){el=document.createElement('div');el.className='u';
  el.innerHTML='<span class=t></span><span class=x></span>';log.prepend(el);rows[r.utt]=el}
 el.classList.toggle('p',r.type==='partial');
 el.querySelector('.t').textContent=fmt(r.t_start_ns,r.wall_time)+
   (r.type==='final'?'  '+r.audio_s.toFixed(1)+'s':'')+
   (r.source==='tcp:5701'?'  mics':r.source==='tcp:5700'?'  laptop':r.source?'  '+r.source:'');
 el.querySelector('.x').textContent=r.text;
 el.title=r.type+' utt '+r.utt+', '+r.infer_ms+' ms, lang '+r.language}
fetch('transcripts.json').then(r=>r.json()).then(a=>a.forEach(show));
new EventSource('events').onmessage=e=>show(JSON.parse(e.data));
const lang=document.getElementById('lang');
lang.onchange=()=>fetch('control',{method:'POST',body:JSON.stringify({language:lang.value})});
function pct(db){return Math.max(0,Math.min(100,(db+90)/90*100))}
async function poll(){try{const s=await (await fetch('stats.json')).json();
 document.getElementById('lvl').style.width=pct(s.level_db)+'%';
 document.getElementById('lvl').style.background=s.speaking?'#e53935':'#4caf50';
 document.getElementById('thr').style.left=pct(s.threshold_db)+'%';
 if(document.activeElement!==lang)lang.value=s.language;
 document.getElementById('st').textContent=
  (s.server_up?'whisper ok':'whisper-server DOWN')+' · '+(s.input_rate?s.input_rate+' Hz in':'no audio')+
  ' · '+s.utterances+' utt · last '+(s.last_infer_ms??'-')+' ms'+
  (s.last_error?' · '+s.last_error:'')}catch(e){document.getElementById('st').textContent='offline'}
 setTimeout(poll,200)}
poll();
</script>"""


class Hub:
    def __init__(self, keep=200, log_path=None):
        self.recent = deque(maxlen=keep)
        self.raw = deque(maxlen=300)    # raw events, for /raw.json
        self.subs = []
        self.lock = threading.Lock()
        self.log = open(log_path, "a", buffering=1) if log_path else None

    def publish(self, r):
        line = json.dumps(r, ensure_ascii=False)
        with self.lock:
            if r["type"] == "raw":
                self.raw.append(r)
            elif r["type"] == "final":
                if r["text"]:
                    self.recent.append(r)
                    if self.log:
                        self.log.write(line + "\n")
            for q in self.subs:
                try:
                    q.put_nowait(line)
                except queue.Full:
                    pass
        if r["type"] == "final" and r["text"]:
            print(f"[{r['utt']:4d}] {r['audio_s']:4.1f}s {r['infer_ms']:5d}ms  {r['text']}",
                  flush=True)


def stats_of(trs):
    """Status of the input that had audio most recently, plus a line per input."""
    active = max(trs, key=lambda t: t.last_feed)
    s = active.status()
    s["inputs"] = [{"source": t.source, "input_rate": t.rate,
                    "audio_s": round(t.stats["audio_s"], 1),
                    "utterances": t.stats["utterances"],
                    "receiving": time.monotonic() - t.last_feed < 1.0} for t in trs]
    return s


def make_handler(trs, hub):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self._send(PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/transcripts.json":
                with hub.lock:
                    body = json.dumps(list(hub.recent), ensure_ascii=False).encode()
                self._send(body, "application/json")
            elif path == "/stats.json":
                self._send(json.dumps(stats_of(trs)).encode(), "application/json")
            elif path == "/raw.json":
                with hub.lock:
                    body = json.dumps(list(hub.raw), ensure_ascii=False).encode()
                self._send(body, "application/json")
            elif path == "/config":
                self._send(json.dumps(dict(trs[0].config(), hallucination_modes=HALLUCINATION_MODES)
                                      ).encode(), "application/json")
            elif path == "/events":
                q = queue.Queue(maxsize=100)
                with hub.lock:
                    hub.subs.append(q)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(f"data: {msg}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    with hub.lock:
                        hub.subs.remove(q)
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/control":
                return self.send_error(404)
            try:
                n = int(self.headers.get("Content-Length", 0))
                cmd = json.loads(self.rfile.read(n) or b"{}")
                for tr in trs:
                    tr.apply(cmd)
                print("settings: " + json.dumps(cmd, ensure_ascii=False), flush=True)
            except (ValueError, TypeError) as e:
                return self.send_error(400, str(e))
            self._send(json.dumps(dict(stats_of(trs), config=trs[0].config())).encode(),
                       "application/json")
    return H


# --------------------------------------------------------------------------- main

def start_server(args):
    """Start whisper-server ourselves (for testing without the systemd service)."""
    port = int(args.server.rsplit(":", 1)[1])
    cmd = [args.server_bin, "-m", args.model, "--host", "127.0.0.1", "--port", str(port),
           "-t", str(args.threads), "-nlp", "-fa"]
    if args.vad_model and os.path.exists(args.vad_model):
        cmd += ["--vad", "-vm", args.vad_model]
    print("starting: " + " ".join(cmd), flush=True)
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=sys.stderr)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", action="append",
                    help="tcp:PORT | alsa:DEVICE | wav:FILE | stdin, optionally @RATE for "
                         "tcp/alsa/stdin (e.g. tcp:5701@48000); repeat for several inputs "
                         "(default tcp:5700)")
    ap.add_argument("--rate", type=int, default=RATE,
                    help="sample rate of tcp/alsa/stdin inputs without @RATE (default 16000)")
    ap.add_argument("--fast", action="store_true", help="wav input: don't wait real time")
    ap.add_argument("--language", default="en",
                    help="en, de, ..., auto, or several joined by + (de+en): detected once per "
                         "utterance among those, then kept for it (default en)")
    ap.add_argument("--partial-s", type=float, default=1.0,
                    help="a partial result every this many seconds of speech (default 1)")
    ap.add_argument("--prompt", default="", help="words to expect (names, jargon)")
    ap.add_argument("--snr-db", type=float, default=10.0,
                    help="how far above the noise floor speech must be (default 10)")
    ap.add_argument("--max-utterance", type=float, default=12.0, help="seconds (default 12)")
    ap.add_argument("--hallucinations", choices=HALLUCINATION_MODES, default="unsure",
                    help="drop an utterance that is only one of Whisper's usual phrases over "
                         "noise ('Thank you.'): never, when the decoder was unsure (default), "
                         "or always")
    ap.add_argument("--no-partials", action="store_true", help="only final results")
    ap.add_argument("--server-vad", action="store_true",
                    help="also run whisper.cpp's Silero VAD on each utterance (off: in v1.9.6 "
                         "it dropped words, shifted segment times and was 1.7x slower)")
    ap.add_argument("--server", default=DEFAULT_SERVER, help="whisper-server URL")
    ap.add_argument("--spawn-server", action="store_true",
                    help="start whisper-server ourselves if it isn't running")
    ap.add_argument("--server-bin", default=os.path.join(here, "whisper.cpp/build/bin/whisper-server"))
    ap.add_argument("--model", default=os.path.join(here, "models/ggml-small.bin"))
    ap.add_argument("--vad-model", default=os.path.join(here, "models/ggml-silero-v6.2.0.bin"))
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--http-port", type=int, default=8081, help="0 = no web page")
    ap.add_argument("--log", help="append final results to this JSON-lines file")
    ap.add_argument("--exit-after-input", action="store_true",
                    help="quit when a wav/stdin input ends (default for wav/stdin)")
    args = ap.parse_args()

    hub = Hub(log_path=args.log)
    ids = itertools.count(1)
    inputs = []                                  # (kind, arg, rate, transcriber)
    for spec in args.input or ["tcp:5700"]:
        rate = args.rate
        head, at, tail = spec.rpartition("@")
        if at and tail.isdigit():
            spec, rate = head, int(tail)
        kind, _, arg = spec.partition(":")
        if kind not in ("tcp", "alsa", "wav", "stdin"):
            sys.exit(f"unknown input {spec!r}")
        seg = Segmenter(snr_db=args.snr_db, max_s=args.max_utterance,
                        partial_s=0 if args.no_partials else args.partial_s)
        inputs.append((kind, arg, rate, Transcriber(
            args.server, hub.publish, args.language, args.prompt,
            server_vad=args.server_vad, segmenter=seg, source=spec, ids=ids,
            hallucinations=args.hallucinations, on_raw=hub.publish)))
    trs = [t for *_, t in inputs]
    tr = trs[0]

    proc = None
    if not tr.client.ready():
        if args.spawn_server:
            proc = start_server(args)
        print(f"waiting for whisper-server at {args.server} …", flush=True)
        t = time.time()
        while not tr.client.ready():
            if proc and proc.poll() is not None:
                sys.exit(f"whisper-server exited ({proc.returncode})")
            if time.time() - t > 120:
                sys.exit("whisper-server did not come up")
            time.sleep(0.5)
    print("whisper-server ready", flush=True)

    def shutdown(*_):
        if proc:
            proc.terminate()
        os._exit(0)
    signal.signal(signal.SIGTERM, shutdown)

    if args.http_port:
        ThreadingHTTPServer.daemon_threads = True
        http = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_handler(trs, hub))
        threading.Thread(target=http.serve_forever, daemon=True).start()
        print(f"web: http://0.0.0.0:{args.http_port}/", flush=True)

    def run(kind, arg, rate, tr):
        if kind == "tcp":
            run_tcp(int(arg or 5700), tr, rate)
        elif kind == "alsa":
            run_alsa(arg or "default", tr, rate)
        elif kind == "wav":
            run_wav(arg, tr, args.fast)
            tr.close()
        else:
            pump(sys.stdin.buffer, tr, rate)
            tr.close()

    # tcp and alsa inputs run forever; the program ends when every wav/stdin input is done
    threads = [threading.Thread(target=run, args=i, daemon=True) for i in inputs]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        if proc:
            proc.terminate()


if __name__ == "__main__":
    main()
