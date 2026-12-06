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
    tcp:5701@48000    the same at 48 kHz: tools/doa_live.py --speech-to sends the deck mics
                      here (the speaking person, direction-filtered) while it does the
                      direction finding. doa_live sends a stamped stream (STAMPED_MAGIC):
                      each block with its time and the bearing it was steered at, which
                      results then carry as "deg". A tcp input takes either kind.
    tcp:5703@48000    doa_live --speech2-to: a second person talking at the same time, only
                      while there is one. --pair tcp:5701,tcp:5703 keeps words heard in
                      both only where they were louder (PairJudge)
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
same "utt" number replaces them. "source" is the input ("tcp:5701"), "deg" the bearing
its stream was steered at (doa_live) or null. With --pair, a final can come again with
the same "utt": "revised": "crosstalk" (a segment heard louder on the other input was cut
out) or empty with "retracted": "crosstalk" (all of it was).

Raw events ({"type": "raw", ...}) are for looking at what Whisper did: "kind" is "final",
"partial", "vad_drop" (too little voiced audio, never sent) or "error"; "segments" holds
every segment Whisper returned with "kept" and, if dropped, "why".
"""

import argparse
import difflib
import io
import itertools
import json
import math
import os
import queue
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from collections import OrderedDict, deque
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
    end it. This only decides what to send to Whisper; the confidence filters in
    clean_segments() then drop what wasn't speech.

    Long speech: from `soft_s` on, a shorter pause (`soft_hang_ms`) already ends the
    utterance, so it ends between sentences. Speech that reaches `max_s` without one is
    cut at the quietest 100 ms of its last `cut_back_s` (a breath or a gap between words),
    not mid-word, and the rest starts the next utterance.

    Speaker change: a stamped stream (doa_live) says which bearing each block was steered
    at (`bearing`, set before push()). When it stays more than `change_deg` away from the
    bearing the utterance started at for `change_ms`, someone else has taken over without
    a pause: the utterance is cut at the quietest frame of the `change_back_ms` before the
    change (people mostly breathe in between) and the rest starts a new one. Not in the
    first `change_min_s` (that is the steering catching up with the new speaker: the
    utterance then takes the new bearing). change_deg = 0 switches it off.
    """

    def __init__(self, snr_db=10.0, min_db=-62.0, start_ms=80, hang_ms=900,
                 preroll_ms=300, max_s=12.0, min_voiced_ms=250, partial_s=1.0,
                 floor_hint=None, change_deg=35.0, change_ms=300, change_back_ms=800,
                 change_min_s=1.5, soft_s=7.0, soft_hang_ms=300, cut_back_s=3.0):
        self.snr_db = snr_db
        self.soft_n = int(soft_s * 50)
        self.soft_hang_n = max(1, soft_hang_ms // 20)
        self.cut_back_n = max(1, int(cut_back_s * 50))
        self.change_deg = change_deg
        self.change_n = max(1, change_ms // 20)
        self.change_back_n = max(1, change_back_ms // 20)
        self.change_min_n = int(change_min_s * 50)
        self.bearing = None                                 # steered bearing of the frames now
        self.utt_deg = None                                 # bearing the utterance belongs to
        self.change_run = 0                                 # frames off utt_deg in a row
        self.utt_db = []                                    # level of each frame of the utterance
        self.splits = 0
        # floor_hint() -> dB or None: where the noise floor starts (another input's floor,
        # for a stream that only runs now and then; see Transcriber.floor_from)
        self.floor_hint = floor_hint
        self.db_log = []                                    # level of each frame, drained by Transcriber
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
        self.db_log.append(db)
        if self.floor is None:
            hint = self.floor_hint() if self.floor_hint else None
            self.floor = db if hint is None else min(hint, db)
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
                    self.utt_db = [-120.0] * len(pre) + [db] * len(self.loud_run)
                    self.utt_deg, self.change_run = self.bearing, 0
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
        self.utt_db.append(db)
        if db > self.threshold_db - 3.0:                    # 3 dB hysteresis
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if self.change_deg and self.bearing is not None and self.quiet < self.hang_n:
            if self.utt_deg is None:
                self.utt_deg = self.bearing
            elif abs((self.bearing - self.utt_deg + 180.0) % 360.0 - 180.0) > self.change_deg:
                self.change_run += 1
                if self.change_run >= self.change_n:
                    at = len(self.utt) - self.change_run      # where the new bearing began
                    if at < self.change_min_n:              # the steering catching up
                        self.utt_deg, self.change_run = self.bearing, 0
                    else:
                        lo = max(self.min_voiced_n, at - self.change_back_n)
                        cut = min(range(lo, at + 1), key=lambda i: self.utt_db[i]) if lo <= at else at
                        yield from self._split(cut)
                        return
            else:
                self.change_run = 0
        if self.quiet >= self.hang_n or (len(self.utt) >= self.soft_n
                                         and self.quiet >= self.soft_hang_n):
            keep = len(self.utt) - self.quiet + min(self.quiet, 10)   # keep 200 ms tail
            yield from self._close(keep)
        elif len(self.utt) >= self.max_n:
            yield from self._split(self._quietest_cut(), new_speaker=False)
        elif self.partial_n and len(self.utt) >= self.next_partial:
            self.next_partial = len(self.utt) + self.partial_n
            yield "partial", self.utt_start, np.concatenate(self.utt)

    def _quietest_cut(self):
        """Where to cut an utterance that reached max_s: the middle of its quietest 100 ms
        (5 frames) within the last cut_back_s, so the cut falls in a breath or between words."""
        n = len(self.utt)
        lo = max(self.min_voiced_n, n - self.cut_back_n)
        if n - lo < 5:
            return n
        db = np.asarray(self.utt_db[lo:], dtype=np.float64)
        smooth = np.convolve(db, np.ones(5) / 5.0, mode="valid")    # smooth[i] ~ frames i..i+4
        return lo + int(np.argmin(smooth)) + 2

    def _split(self, cut, new_speaker=True):
        """utt[:cut] is a final, utt[cut:] the start of the next one. new_speaker: cut for a
        speaker change (the rest takes the bearing now); else for length (same talker)."""
        frames, start = self.utt[:cut], self.utt_start
        rest, rest_db = self.utt[cut:], self.utt_db[cut:]
        thr = self.threshold_db - 3.0
        voiced = sum(1 for d in self.utt_db[:cut] if d > thr)
        self.utt, self.utt_db = rest, rest_db
        self.utt_start = start + cut
        self.voiced = sum(1 for d in rest_db if d > thr)
        self.next_partial = len(rest) + self.partial_n
        self.quiet = min(self.quiet, len(rest))           # trailing quiet frames stay trailing
        self.change_run = min(self.change_run, len(rest))
        if new_speaker:
            self.utt_deg, self.change_run = self.bearing, 0
            self.splits += 1
        if voiced >= self.min_voiced_n and frames:
            yield "final", start, np.concatenate(frames)
        else:
            self.last_drop = (len(frames) * FRAME / RATE, voiced * FRAME / RATE)
            yield "drop", start, None

    def _close(self, keep, continue_speech=False):
        frames, start, voiced = self.utt[:keep], self.utt_start, self.voiced
        if continue_speech:
            self.utt = []
            self.utt_db = []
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

    def transcribe(self, audio, language="en", prompt="", vad=False, fast=False):
        """fast: for partials, about 3x quicker on short audio, a little less accurate.
        Whisper's encoder always works on a 30 s window (about 0.9 s on the Jetson with
        large-v3-turbo, however short the audio); fast gives it only the audio plus 2.5 s
        (audio_ctx) and skips the retries at higher temperature."""
        fields = {
            "response_format": "verbose_json",
            "temperature": "0.0",
            "temperature_inc": "0.0" if fast else "0.2",
            "language": language,
            "no_language_probabilities": "true",
            "suppress_nst": "true",
            "vad": "true" if vad else "false",
        }
        if prompt:
            fields["prompt"] = prompt
        if fast:                                  # encoder frames: 50 per second, 1500 = 30 s
            fields["audio_ctx"] = str(min(1500, math.ceil(len(audio) / RATE * 50) + 128))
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

def voice_end_ns(job):
    """When the voice in a job (uid, kind, t_start, audio[, meta]) ended: a person stream's
    last own frame (meta "voice_end", samples), else the end of its audio."""
    meta = job[4] if len(job) > 4 and job[4] else {}
    n = meta.get("voice_end", len(job[3]))
    return job[2] + int(n * 1e9 / RATE)


class Scheduler:
    """One Whisper worker for any number of Transcribers. whisper-server runs one request at
    a time anyway; with one worker the order is ours. Finals first (a final is what stays on
    the page): those that need no Whisper run at all (a person stream's final its last
    partial already covered, Transcriber.reusable) right away, then by when their voice
    ended, earliest first: whoever stopped talking first has waited longest. When one long
    utterance of the input ends, all its people's finals are queued at once; before
    2026-12-06 they ran in queue order, so the person who had stopped talking first could
    wait for everyone else's run. Then the partial of the input that waited longest for one,
    so two inputs share the partials evenly instead of one starving the other; a stream on
    nobody's box ("-") only when no person's stream wants one. Each input keeps only its
    newest partial, so partials thin out by themselves when the GPU is busy (two talkers:
    about half as many each).

    It also closes an utterance whose input stopped sending (`idle_s`): a stream that
    only runs while there is a second talker (doa_live --speech2-to) just stops."""

    def __init__(self, idle_s=0.6, start=True):
        self.cv = threading.Condition()
        self.trs = []
        self.idle_s = idle_s
        self.running = None            # the Transcriber whose job is being run
        if start:                      # start=False: jobs only queue up (tests)
            threading.Thread(target=self._work, name="whisper", daemon=True).start()
            threading.Thread(target=self._watch, name="whisper-idle", daemon=True).start()

    def add(self, tr):
        with self.cv:
            self.trs.append(tr)

    def remove(self, tr):
        with self.cv:
            if tr in self.trs:
                self.trs.remove(tr)

    def _next(self):
        """(transcriber, job) to run next, or None. Call with cv held."""
        fin = [(not t.reusable(job), voice_end_ns(job), q, t, k)
               for t in self.trs for k, (q, job) in enumerate(t.finals)]
        if fin:
            *_, t, k = min(fin, key=lambda x: x[:3])
            job = t.finals[k][1]
            del t.finals[k]
            return t, job
        par = [t for t in self.trs if t.partial]
        if par:
            t = min(par, key=lambda t: (t.extra.get("stream") == "-", t.last_partial_run))
            job, t.partial = t.partial, None
            t.last_partial_run = time.monotonic()
            return t, job
        return None

    def _work(self):
        while True:
            with self.cv:
                nxt = self._next()
                while nxt is None:
                    self.cv.wait()
                    nxt = self._next()
                tr, job = nxt
                self.running = tr
                for t in self.trs:
                    t.stats["queue"] = len(t.finals)
            try:
                tr._run(*job)
            except Exception as e:                          # never let the worker die
                tr.stats["errors"] += 1
                tr.stats["last_error"] = f"{type(e).__name__}: {e}"
            finally:
                with self.cv:
                    self.running = None
                    self.cv.notify_all()

    def _watch(self):
        while True:
            time.sleep(0.2)
            with self.cv:
                trs = list(self.trs)
            for t in trs:
                t.check_idle(self.idle_s)


class Transcriber:
    """Feed audio in, get timestamped text out (callback `on_result(dict)`).

    All times are `time.monotonic_ns()` of this machine. `feed(x, t_ns, rate)` takes the
    time of the chunk's first sample; without one, the chunk is taken to end now.
    """

    def __init__(self, server_url=DEFAULT_SERVER, on_result=None, language="en",
                 prompt="", server_vad=False, partials=True, segmenter=None,
                 min_logprob=-1.0, max_no_speech=0.6, source="", ids=None,
                 hallucinations="unsure", on_raw=None, scheduler=None):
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
        self.fast_partials = 1         # partials with WhisperClient.transcribe(fast=True); finals never
        self.seg = segmenter or Segmenter(partial_s=1.0 if partials else 0)
        self.lock = threading.RLock()
        self.rate = None
        self.resampler = None
        self.t0_ns = None              # time of 16 kHz output sample 0
        self.n_in = 0                  # input samples fed since t0
        self.dc = 0.0
        self.utt_id = 0
        self.open_utt = None           # utterance id currently being spoken
        self.finals = deque()          # (time queued, job)
        self.partial = None            # the newest partial job, or None
        self.last_partial_run = 0.0
        # a person stream's last partial result per utterance: (samples, result, language),
        # for a final that adds nothing to it (reusable)
        self.partial_res = OrderedDict()
        # what the input said about itself (stamped tcp, doa_live): the bearing each block
        # was steered at, [(t0_ns, t1_ns, deg)], and the level of every 20 ms frame,
        # [(t_ns, dB)], for the talker's bearing in results and for PairJudge
        self.bearings = deque(maxlen=3000)
        self.levels = deque(maxlen=50 * 60)
        self.stats = {"utterances": 0, "dropped": 0, "empty": 0, "partials": 0,
                      "errors": 0, "last_infer_ms": None, "last_rtf": None,
                      "last_error": None, "queue": 0, "audio_s": 0.0, "reused": 0}
        self.extra = {}                # added to every result and raw event (a person's stream)
        self.router = None             # PersonRouter: the utterances go to per-person streams
        self.sched = scheduler or Scheduler()
        self.cv = self.sched.cv
        self.sched.add(self)

    # ---- input side
    def feed(self, samples, t_ns=None, rate=RATE, deg=None):
        """samples: one block; t_ns: Jetson monotonic_ns of its first sample (None: it
        ends now); deg: the bearing the block was steered at (doa_live), if known."""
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
            if deg is not None and t_ns is not None:
                self.bearings.append((t_ns, t_ns + int(len(x) * 1e9 / rate), float(deg) % 360))
            if deg is not None:
                self.seg.bearing = float(deg) % 360          # for the speaker-change cut
            for kind, start_frame, audio in self.seg.push(y):
                self._emit(kind, start_frame, audio)
            self._drain_levels()

    def _drain_levels(self):
        g = self.seg
        if g.db_log:
            first = g.frame_index - len(g.db_log)
            for k, db in enumerate(g.db_log):
                self.levels.append((self.t0_ns + int((first + k) * FRAME * 1e9 / RATE), db))
            g.db_log = []

    def check_idle(self, idle_s):
        """Close the utterance in progress when no audio came for idle_s (the sender
        stopped: a second-talker stream ends when the second talker is gone)."""
        with self.lock:
            if (self.seg.utt is not None or self.seg.loud_run) and self.last_feed \
                    and time.monotonic() - self.last_feed > idle_s:
                self._flush_locked()

    def level_db(self, t0_ns, t1_ns):
        """Mean level (dB) of this input's frames between the two times, or None."""
        p = [10 ** (db / 10) for t, db in list(self.levels) if t0_ns <= t < t1_ns]
        return 10 * np.log10(np.mean(p)) if p else None

    def bearing(self, t0_ns, t1_ns):
        """The bearing (deg) the input was steered at between the two times (circular
        mean of its blocks, weighted by overlap), or None."""
        sx = sy = 0.0
        for a, b, deg in list(self.bearings):
            w = min(b, t1_ns) - max(a, t0_ns)
            if w > 0:
                sx += w * np.cos(np.deg2rad(deg))
                sy += w * np.sin(np.deg2rad(deg))
        if sx == 0 and sy == 0:
            return None
        return round(float(np.degrees(np.arctan2(sy, sx)) % 360), 1)

    def flush(self):
        """End of stream: finish the utterance in progress."""
        with self.lock:
            self._flush_locked()

    def _flush_locked(self):
        for kind, start_frame, audio in self.seg.flush():
            self._emit(kind, start_frame, audio)
        if self.t0_ns is not None:
            self._drain_levels()

    def _reset_timeline(self):
        self.t0_ns = None
        self.n_in = 0
        self.seg = Segmenter(snr_db=self.seg.snr_db, min_db=self.seg.min_db,
                             start_ms=self.seg.start_n * 20, hang_ms=self.seg.hang_n * 20,
                             preroll_ms=self.seg.pre_n * 20, max_s=self.seg.max_n / 50,
                             min_voiced_ms=self.seg.min_voiced_n * 20,
                             partial_s=self.seg.partial_n / 50, floor_hint=self.seg.floor_hint,
                             change_deg=self.seg.change_deg, change_ms=self.seg.change_n * 20,
                             change_back_ms=self.seg.change_back_n * 20,
                             change_min_s=self.seg.change_min_n / 50,
                             soft_s=self.seg.soft_n / 50, soft_hang_ms=self.seg.soft_hang_n * 20,
                             cut_back_s=self.seg.cut_back_n / 50)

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
            if self.router is not None:
                self.router.drop(uid)
            return
        t_start = self.t0_ns + int(start_frame * FRAME * 1e9 / RATE)
        if self.router is not None and self.router.route(uid, kind, t_start, audio):
            return                                          # the people's streams have it
        self._queue((uid, kind, t_start, audio))

    def _queue(self, job):
        """Queue a job (uid, kind, t_start, audio) for the Scheduler's Whisper worker."""
        uid, kind = job[0], job[1]
        with self.cv:
            if kind == "final":
                self.finals.append((time.monotonic(), job))
                if self.partial and self.partial[0] == uid:
                    self.partial = None
            else:
                self.partial = job                          # only the newest partial
            self.stats["queue"] = len(self.finals)
            self.cv.notify_all()

    # ---- whisper side (run by the Scheduler's worker)
    def _raw(self, ev):
        if self.on_raw:
            ev.update(type="raw", source=self.source, wall_time=time.time(), **self.extra)
            self.on_raw(ev)

    def _transcribe(self, uid, audio, fast=False):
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
                                          self.server_vad, fast), self.language
        if uid in self.lang_lock:
            lang = self.lang_lock[uid]
            return self.client.transcribe(audio, lang, self.prompt, self.server_vad, fast), lang
        res = self.client.transcribe(audio, "auto", self.prompt, self.server_vad, fast)
        lang = LANG_NAMES.get(res.get("language"), res.get("language"))
        if lang not in allowed:
            probs = self.client.language_probs(audio)
            lang = max(allowed, key=lambda c: probs.get(c, 0.0))
            res = self.client.transcribe(audio, lang, self.prompt, self.server_vad, fast)
        self.lang_lock[uid] = lang
        while len(self.lang_lock) > 50:                    # utterances that never got a final
            self.lang_lock.pop(next(iter(self.lang_lock)))
        return res, lang

    def reusable(self, job):
        """A person stream's final whose words its last partial already had: that partial ran
        at full quality (not fast) on audio that reached past the person's last own frame
        (meta "voice_end"); everything after it is other people's, muted. Its result is the
        final's, without another Whisper run."""
        uid, kind = job[0], job[1]
        meta = job[4] if len(job) > 4 and job[4] else None
        if kind != "final" or meta is None or "voice_end" not in meta:
            return False
        got = self.partial_res.get(uid)
        return got is not None and got[0] >= meta["voice_end"]

    def _run(self, uid, kind, t_start, audio, meta=None):
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        gain = min(0.5 / peak, 100.0) if peak > 1e-4 else 1.0
        audio = audio * gain                                # quiet mics: bring up to -6 dBFS
        dur = len(audio) / RATE
        info = {"kind": kind, "utt": uid, "audio_s": round(dur, 2),
                "peak_dbfs": round(20 * np.log10(max(peak, 1e-6)), 1),
                "gain_db": round(20 * np.log10(gain), 1), "language_set": self.language}
        fast = bool(kind == "partial" and self.fast_partials)
        t = time.perf_counter()
        reuse = self.reusable((uid, kind, t_start, audio, meta))
        try:
            if reuse:                                       # the last partial had it all
                _, res, lang = self.partial_res[uid]
                info["reused_partial"] = True
                self.stats["reused"] += 1
            else:
                res, lang = self._transcribe(uid, audio, fast)
        except Exception as e:                              # server down, timeout, ...
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{type(e).__name__}: {e}"
            self._raw(dict(info, kind="error", why=self.stats["last_error"]))
            return
        finally:
            if kind == "final":
                self.lang_lock.pop(uid, None)
                self.partial_res.pop(uid, None)
        if kind == "partial" and meta is not None and not fast:
            self.partial_res[uid] = (len(audio), res, lang)
            self.partial_res.move_to_end(uid)
            while len(self.partial_res) > 50:              # utterances that never got a final
                self.partial_res.popitem(last=False)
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
                                "t_end_ns": t_start + int(dur * 1e9),
                                "deg": self.bearing(t_start, t_start + int(dur * 1e9)),
                                **self.extra})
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
            "deg": None,
            "audio_s": round(dur, 2),
            "infer_ms": round(ms),
            "wall_time": time.time(),
        }
        out["deg"] = self.bearing(out["t_start_ns"], out["t_end_ns"])
        out.update(self.extra)
        if self.on_result:
            self.on_result(out)

    # settings that POST /control can change while running (name: type, check)
    SETTINGS = {
        "language": str, "prompt": str, "snr_db": float, "min_db": float,
        "start_ms": int, "hang_ms": int, "min_voiced_ms": int, "preroll_ms": int,
        "max_utterance_s": float, "partial_s": float, "min_logprob": float,
        "max_no_speech": float, "hallucinations": str, "fast_partials": int,
        "change_deg": float, "change_ms": int,
    }

    def config(self):
        g = self.seg
        return {"language": self.language, "prompt": self.prompt, "snr_db": g.snr_db,
                "min_db": g.min_db, "start_ms": g.start_n * 20, "hang_ms": g.hang_n * 20,
                "min_voiced_ms": g.min_voiced_n * 20, "preroll_ms": g.pre_n * 20,
                "max_utterance_s": g.max_n / 50, "partial_s": g.partial_n / 50,
                "min_logprob": self.min_logprob, "max_no_speech": self.max_no_speech,
                "hallucinations": self.hallucinations, "fast_partials": self.fast_partials,
                "change_deg": g.change_deg, "change_ms": g.change_n * 20}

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
                if k in ("language", "prompt", "min_logprob", "max_no_speech", "hallucinations",
                         "fast_partials"):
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
                elif k == "change_deg":
                    g.change_deg = max(0.0, v)
                elif k == "change_ms":
                    g.change_n = frames(v)

    def status(self):
        s = dict(self.stats)
        s["audio_s"] = round(s["audio_s"], 1)
        s.update(level_db=round(self.seg.level_db, 1), speaker_splits=self.seg.splits,
                 floor_db=round(self.seg.floor, 1) if self.seg.floor is not None else None,
                 threshold_db=round(self.seg.threshold_db, 1),
                 speaking=self.seg.utt is not None, language=self.language,
                 input_rate=self.rate, server=self.client.url, source=self.source,
                 server_up=self.client.ready())
        if self.router is not None:
            s["route"] = self.router.status()
        return s

    def close(self, timeout=120):
        """Finish: close the open utterance and wait until its final has been run."""
        self.flush()
        t = time.monotonic() + timeout
        with self.cv:
            self.partial = None
            while (self.finals or self.sched.running is self) and time.monotonic() < t:
                self.cv.wait(0.5)


# --------------------------------------------------------------------------- one stream per person

class RouteLabels:
    """Whose box the heatmap's loudest spot was on, over time: labels from the camera
    receiver's people service (PeopleService._send_routes), UDP JSON
    {"labels": [[t_ns, key, deck_deg, rel], ...]} on `port`. One label per heatmap period
    (~40 ms) while the heatmap is above its floor: t_ns the period's audio time (Jetson
    monotonic), key "t<track>" for the person box the spot (>= 0.95 of the heatmap's max)
    was on, "-" for a spot on nobody's box, deck_deg its bearing in the deck's frame then."""

    def __init__(self, port, keep=3000):
        self.lab = deque(maxlen=keep)  # (t_ns, key, deck_deg), oldest first
        self.lock = threading.Lock()
        self.last_rx = 0.0
        self.port = port
        if port:
            threading.Thread(target=self._rx, name="route-labels", daemon=True).start()

    def _rx(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", self.port))
        print(f"route: listening for person labels on udp :{self.port}", flush=True)
        while True:
            data, _ = sock.recvfrom(65536)
            try:
                self.add(json.loads(data).get("labels") or [])
            except (ValueError, AttributeError):
                pass

    def add(self, labels):
        with self.lock:
            for t, key, deg, *_ in labels:
                if self.lab and int(t) <= self.lab[-1][0]:
                    continue                                # repeats and stragglers
                self.lab.append((int(t), str(key), None if deg is None else float(deg)))
            self.last_rx = time.monotonic()

    def alive(self, within_s=3.0):
        """Labels came in lately (the receiver runs with --people)."""
        return time.monotonic() - self.last_rx < within_s

    def at(self, t_ns, gap_ns=80_000_000):
        """The labels at times t_ns (array): (keys, degs), each None where the heatmap had no
        period within gap_ns before (it was below its floor)."""
        with self.lock:
            lab = list(self.lab)
        t_ns = np.asarray(t_ns, dtype=np.int64)
        if not lab:
            return [None] * len(t_ns), [None] * len(t_ns)
        times = np.array([x[0] for x in lab], dtype=np.int64)
        i = np.searchsorted(times, t_ns, side="right") - 1
        keys, degs = [], []
        for k, t in zip(i, t_ns):
            ok = k >= 0 and t - times[k] <= gap_ns
            keys.append(lab[k][1] if ok else None)
            degs.append(lab[k][2] if ok else None)
        return keys, degs


class PersonRouter:
    """Splits one input's utterances into a stream per person box. The input's own
    Segmenter still finds where speech is; each of its utterances (partials and the final)
    is cut by RouteLabels into the parts said on each box: every 20 ms frame goes to the
    box the heatmap's loudest spot was on (frames with no label keep the box before them;
    those before the first label take the first). Each box has a Transcriber of its own
    (no input, the same Whisper worker: one Whisper run at a time), which gets the whole
    utterance's audio with the other boxes' frames muted (5 ms ramps), so its times stay
    right. Whisper runs a box's part only once it has min_s of labelled frames. A box's
    results carry "track" (the people service's track id; None for "-", a spot on nobody)
    and "stream", and "deg" is where its spot was (deck frame), not the steered bearing.

    Fewer Whisper runs (2026-12-06): a box gets a partial only when it has frames it didn't
    have at its last one (someone who stopped talking isn't transcribed again every second
    while the others go on), and every job carries "voice_end", the end of the box's last
    own frame, so the Scheduler runs finals by when each person stopped talking and a final
    that its last partial already covered needs no run of its own (Transcriber.reusable).

    lead_ms: the heatmap fades over ~0.6 s, so its loudest spot moves to a new talker a
    few hundred ms after they start; a frame takes the label of lead_ms later. Without
    labels for 3 s (the receiver is down or runs without --people) the input transcribes
    its utterances itself, as before."""

    RAMP = 80                                               # 5 ms at 16 kHz

    def __init__(self, parent, labels, lead_ms=250, min_s=1.0, idle_s=120.0):
        self.parent, self.labels = parent, labels
        self.lead_ns, self.min_frames = int(lead_ms * 1e6), int(round(min_s * RATE / FRAME))
        self.idle_s = idle_s
        self.streams = {}                                   # key -> Transcriber
        self.used = {}                                      # key -> time.monotonic() last job
        self.utts = {}                                      # input utt -> {key: person utt}
        self.part_n = {}            # (input utt, key) -> the box's frames at its last partial
        self.stats = {"routed": 0, "short": 0, "unrouted": 0, "fallback": 0}

    def _stream(self, key):
        st = self.streams.get(key)
        if st is None:
            p = self.parent
            st = Transcriber(p.client.url, p.on_result, p.language, p.prompt,
                             server_vad=p.server_vad, source=p.source, ids=p.ids,
                             on_raw=p.on_raw, scheduler=p.sched)
            st.extra = {"stream": key, "track": int(key[1:]) if key.startswith("t") else None}
            self.streams[key] = st
        p = self.parent                                     # settings may change (POST /control)
        for k in ("language", "prompt", "min_logprob", "max_no_speech", "hallucinations",
                  "fast_partials", "server_vad"):
            setattr(st, k, getattr(p, k))
        self.used[key] = time.monotonic()
        return st

    def frames(self, t_start, n_frames):
        """Each frame's box key (or None: no label in the whole utterance) and bearing."""
        tf = t_start + ((np.arange(n_frames) + 0.5) * FRAME * 1e9 / RATE).astype(np.int64)
        keys, degs = self.labels.at(tf + self.lead_ns)
        labelled = [k is not None for k in keys]
        held, last = list(keys), None
        for i, k in enumerate(held):                        # no label: the box before it
            if k is None:
                held[i] = last
            else:
                last = k
        first = next((k for k in keys if k is not None), None)
        held = [first if k is None else k for k in held]    # before the first label: the first
        return held, labelled, degs, tf

    def route(self, uid, kind, t_start, audio):
        """An utterance job of the input: queue each box's part. False: no labels lately
        (the input runs the job itself)."""
        if not self.labels.alive():
            self.stats["fallback"] += 1
            return False
        n = len(audio)
        nf = (n + FRAME - 1) // FRAME
        held, labelled, degs, tf = self.frames(t_start, nf)
        count = {}
        for k, lab in zip(held, labelled):
            if k is not None and lab:
                count[k] = count.get(k, 0) + 1
        mine = self.utts.setdefault(uid, {})
        while len(self.utts) > 100:                         # utterances that never ended
            self.utts.pop(next(iter(self.utts)))
        got = set()
        for key, c in count.items():
            if c < self.min_frames:
                continue
            own = np.array([k == key for k in held])
            n_own = int(own.sum())
            if kind == "partial" and self.part_n.get((uid, key)) == n_own:
                continue                # nothing new from this box since its last partial
            self.part_n[(uid, key)] = n_own
            voice_end = min(n, (int(np.nonzero(own)[0][-1]) + 1) * FRAME)
            mask = np.repeat(own.astype(np.float64), FRAME)[:n]
            gain = np.convolve(mask, np.ones(self.RAMP) / self.RAMP, mode="same")
            st = self._stream(key)
            for f in range(nf):                             # where this box's spot was
                if held[f] == key and labelled[f] and degs[f] is not None:
                    a = int(tf[f] - FRAME * 0.5e9 / RATE)
                    st.bearings.append((a, a + int(FRAME * 1e9 / RATE), degs[f] % 360.0))
            if key not in mine:
                mine[key] = next(self.parent.ids)
            st._queue((mine[key], kind, t_start, (audio * gain).astype(audio.dtype),
                       {"voice_end": voice_end}))
            got.add(key)
        if kind == "final":
            if got:
                self.stats["routed"] += 1
            else:
                self.stats["unrouted" if not count else "short"] += 1
                self.parent._raw({"kind": "vad_drop", "utt": uid, "audio_s": round(n / RATE, 2),
                                  "why": "no box had 1 s of the loudest spot" if count else
                                         "the heatmap had no loud spot while it was said",
                                  "boxes": {k: round(c * FRAME / RATE, 2) for k, c in count.items()}})
            self._retract(uid, keep=got)
            self._tidy()
        return True

    def drop(self, uid):
        """The input's utterance was dropped: take back its boxes' partials."""
        self._retract(uid, keep=set())

    def _retract(self, uid, keep):
        for k in [k for k in self.part_n if k[0] == uid or len(self.part_n) > 400]:
            del self.part_n[k]                              # (and never-ended ones, if many)
        for key, pu in self.utts.pop(uid, {}).items():
            st = self.streams.get(key)
            if key in keep or st is None:
                continue
            with st.cv:
                if st.partial and st.partial[0] == pu:
                    st.partial = None
            if st.on_result:                                # tells displays to drop its partials
                st.on_result({"type": "final", "utt": pu, "text": "", "segments": [],
                              "source": st.source, "retracted": "route", **st.extra})

    def _tidy(self):
        """Forget the streams of boxes not heard for idle_s (with nothing left to run)."""
        now = time.monotonic()
        for key in [k for k, t in self.used.items() if now - t > self.idle_s]:
            st = self.streams[key]
            with st.cv:
                busy = st.finals or st.partial or st.sched.running is st
            if not busy:
                st.sched.remove(st)
                del self.streams[key], self.used[key]

    def status(self):
        return dict(self.stats, labels_alive=self.labels.alive(), streams=sorted(self.streams),
                    lead_ms=self.lead_ns // 1_000_000, min_s=self.min_frames * FRAME / RATE)


# --------------------------------------------------------------------------- two talkers

class PairJudge:
    """Results of two inputs that each carry one of two talkers: doa_live --speech-to and
    --speech2-to, the same deck mics filtered toward each talker. With the talkers 20-40
    deg apart the filters turn the other one down by only a few dB, so Whisper often hears
    the louder talker in both streams, or a sentence of the other talker in the middle
    of its own.

    It works per Whisper segment (about a sentence). A segment whose words are mostly
    (min_cover, in order) also in the other input's segments around the same time
    (+- slack_s) is a copy in one of the two: the input that was louder over that
    segment keeps it, as each stream is loudest for its own talker (within margin_db:
    the one Whisper was surer of). The quieter input loses the segment:
      - in the result coming in: the segment is cut; a partial with nothing left isn't
        shown, a final with nothing left is published empty with "crosstalk_of";
      - in a final of the other input that is already out: that final is published again
        with the segment cut ("revised": "crosstalk"; same utt, so displays replace it), or
        empty with "retracted": "crosstalk" if nothing is left.
    Everything else, and every other input, passes through to `publish` unchanged."""

    def __init__(self, a, b, publish, min_cover=0.6, keep_s=30.0, margin_db=0.5, slack_s=0.5):
        self.trs = {a.source: a, b.source: b}
        self.other = {a.source: b, b.source: a}
        self.publish = publish
        self.min_cover, self.margin_db = min_cover, margin_db
        self.keep_ns, self.slack_ns = int(keep_s * 1e9), int(slack_s * 1e9)
        self.recent = {a.source: {}, b.source: {}}       # utt -> newest result shown
        self.lock = threading.Lock()
        self.stats = {"segments_cut": 0, "finals_revised": 0, "finals_dropped": 0, "kept": 0}

    @staticmethod
    def cover(wa, wb):
        """Share of word list wa found in wb, in order (0..1)."""
        if not wa or not wb:
            return 0.0
        sm = difflib.SequenceMatcher(None, wa, wb, autojunk=False)
        return sum(m.size for m in sm.get_matching_blocks()) / len(wa)

    @staticmethod
    def words(seg):
        return normalise_text(seg["text"]).split()

    def _around(self, results, seg):
        """[(utt, segment)] of results overlapping seg's time, +- slack."""
        a, b = seg["t_start_ns"] - self.slack_ns, seg["t_end_ns"] + self.slack_ns
        return [(u, s) for u, r in sorted(results.items()) for s in r.get("segments", [])
                if s["t_start_ns"] < b and s["t_end_ns"] > a]

    def _louder(self, src, seg, other_segs):
        """Does input src keep seg against the other input's other_segs?"""
        o = self.other[src]
        t0, t1 = seg["t_start_ns"], max(seg["t_end_ns"], seg["t_start_ns"] + int(0.2e9))
        me, them = self.trs[src].level_db(t0, t1), o.level_db(t0, t1)
        if me is None or them is None:
            return True, 0.0
        if abs(me - them) > self.margin_db:
            return me > them, me - them
        sure = np.mean([s["avg_logprob"] for s in other_segs]) if other_segs else -9.0
        return seg["avg_logprob"] >= sure, me - them

    @staticmethod
    def _with(r, segs):
        """r with only segments segs (text and times follow them)."""
        r = dict(r, segments=segs, text=" ".join(s["text"] for s in segs))
        if segs:
            r["t_start_ns"], r["t_end_ns"] = segs[0]["t_start_ns"], segs[-1]["t_end_ns"]
        return r

    def _note(self, src, utt, seg, why):
        self.publish({"type": "raw", "kind": "crosstalk", "source": src, "utt": utt,
                      "text": seg["text"], "why": why, "wall_time": time.time()})

    def __call__(self, r):
        src = r.get("source")
        if src not in self.trs or r.get("type") not in ("final", "partial"):
            return self.publish(r)
        with self.lock:
            mine = self.recent[src]
            if not r.get("text") or not r.get("segments"):
                mine.pop(r["utt"], None)
                return self.publish(r)
            o = self.other[src].source
            theirs = self.recent[o]
            for d in (mine, theirs):
                for k in [k for k, v in d.items() if r["t_end_ns"] - v["t_end_ns"] > self.keep_ns]:
                    del d[k]
            keep, cut_theirs = [], {}                      # utt -> ids of their segments to cut
            for seg in r["segments"]:
                near = self._around(theirs, seg)
                w = self.words(seg)
                if not near or self.cover(w, [x for _, q in near for x in self.words(q)]) < self.min_cover:
                    keep.append(seg)
                    continue
                win, d_db = self._louder(src, seg, [q for _, q in near])
                if not win:
                    self.stats["segments_cut"] += 1
                    self._note(src, r["utt"], seg, f"also on {o}, {-d_db:.1f} dB louder there")
                    continue
                keep.append(seg)
                for u, q in near:                          # their copies of it
                    if theirs[u]["type"] != "final":
                        continue
                    mine_near = [x for _, s in self._around({r["utt"]: r}, q) for x in self.words(s)]
                    if self.cover(self.words(q), mine_near) >= self.min_cover \
                            and not self._louder(o, q, [seg])[0]:
                        cut_theirs.setdefault(u, set()).add(id(q))
            for u, ids in cut_theirs.items():
                p = theirs[u]
                rest = [q for q in p["segments"] if id(q) not in ids]
                for q in p["segments"]:
                    if id(q) in ids:
                        self.stats["segments_cut"] += 1
                        self._note(o, u, q, f"also on {src} utt {r['utt']}, louder there")
                if rest:
                    self.stats["finals_revised"] += 1
                    theirs[u] = self._with(p, rest)
                    self.publish(dict(theirs[u], revised="crosstalk"))
                else:
                    self.stats["finals_dropped"] += 1
                    del theirs[u]
                    self.publish({"type": "final", "utt": u, "text": "", "segments": [],
                                  "source": o, "t_start_ns": p["t_start_ns"],
                                  "t_end_ns": p["t_end_ns"], "deg": p.get("deg"),
                                  "retracted": "crosstalk", "crosstalk_of": r["utt"]})
            if not keep:
                mine.pop(r["utt"], None)
                if r["type"] != "final":
                    return None                             # a partial copy: not shown
                self.stats["finals_dropped"] += 1
                return self.publish({"type": "final", "utt": r["utt"], "text": "", "segments": [],
                                     "source": src, "t_start_ns": r["t_start_ns"],
                                     "t_end_ns": r["t_end_ns"], "deg": r.get("deg"),
                                     "crosstalk_of": o})
            if len(keep) < len(r["segments"]):
                r = self._with(r, keep)
            if r["type"] == "final":
                self.stats["kept"] += 1
            mine[r["utt"]] = r
            return self.publish(r)


# --------------------------------------------------------------------------- inputs

def read_exact(f, n):
    b = b""
    while len(b) < n:
        c = f.read(n - len(b))
        if not c:
            return b
        b += c
    return b


def pump(stream, tr, rate, chunk_ms=20, prefix=b""):
    """Read raw s16le mono from a file-like object until EOF (prefix: bytes already read)."""
    nbytes = int(rate * chunk_ms / 1000) * 2
    while True:
        b = prefix + read_exact(stream, nbytes - len(prefix))
        prefix = b""
        if len(b) < 2:
            break
        x = np.frombuffer(b[:len(b) // 2 * 2], "<i2")
        tr.feed(x, now_ns() - int(len(x) * 1e9 / rate), rate)
    tr.flush()


# A stream with its own timestamps (tools/doa_live.py SpeechSender): STAMPED_MAGIC, one JSON
# line ({"rate": 48000.75, ...}), then blocks of: int64 Jetson monotonic_ns of the block's
# first sample (0 = unknown), uint32 n, float32 the bearing it was steered at (NaN = none),
# n s16le samples. Its times are the mics' own, so two such streams line up to the sample,
# and a burst of older audio (the second talker's stream starts a moment back) keeps its
# times.
STAMPED_MAGIC = b"KITPCM1\n"
STAMPED_HEAD = struct.Struct("<qIf")


def pump_stamped(f, tr):
    head = json.loads(f.readline() or b"{}")
    rate = float(head.get("rate", 48000))
    print(f"audio: {tr.source}: stamped stream at {rate:.2f} Hz {head.get('what', '')}", flush=True)
    while True:
        h = read_exact(f, STAMPED_HEAD.size)
        if len(h) < STAMPED_HEAD.size:
            break
        t_ns, n, deg = STAMPED_HEAD.unpack(h)
        b = read_exact(f, 2 * n)
        if len(b) < 2 * n:
            break
        tr.feed(np.frombuffer(b, "<i2"), t_ns or None, rate, None if deg != deg else deg)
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
                head = read_exact(f, len(STAMPED_MAGIC))
                if head == STAMPED_MAGIC:
                    pump_stamped(f, tr)
                else:                                       # plain s16le (laptop_mic.py)
                    pump(f, tr, rate, prefix=head[:len(head) // 2 * 2])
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
        self.judge = None              # PairJudge, for /stats.json

    def publish(self, r):
        line = json.dumps(r, ensure_ascii=False)
        with self.lock:
            if r["type"] == "raw":
                self.raw.append(r)
            elif r["type"] == "final":
                if r["text"]:
                    if r.get("revised"):                    # PairJudge cut a segment out
                        for old in [o for o in self.recent if o["utt"] == r["utt"]]:
                            self.recent.remove(old)
                    self.recent.append(r)
                    if self.log:
                        self.log.write(line + "\n")
                elif r.get("retracted"):                    # PairJudge took it back
                    for old in [o for o in self.recent if o["utt"] == r["utt"]]:
                        self.recent.remove(old)
                    if self.log:
                        self.log.write(line + "\n")
            for q in self.subs:
                try:
                    q.put_nowait(line)
                except queue.Full:
                    pass
        if r["type"] == "final" and r["text"]:
            deg = f" {r['deg']:5.1f}deg" if r.get("deg") is not None else ""
            print(f"[{r['utt']:4d}] {r['source']}{deg} {r['audio_s']:4.1f}s {r['infer_ms']:5d}ms  "
                  f"{r['text']}", flush=True)
        elif r["type"] == "raw" and r.get("kind") == "crosstalk":
            print(f"[{r['utt']:4d}] {r['source']} crosstalk: {r['why']}", flush=True)


def stats_of(trs):
    """Status of the input that had audio most recently, plus a line per input."""
    active = max(trs, key=lambda t: t.last_feed)
    s = active.status()
    s["inputs"] = [{"source": t.source, "input_rate": t.rate,
                    "audio_s": round(t.stats["audio_s"], 1),
                    "utterances": t.stats["utterances"],
                    "receiving": time.monotonic() - t.last_feed < 1.0,
                    "speaking": t.seg.utt is not None, "queue": len(t.finals)} for t in trs]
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
                s = stats_of(trs)
                if hub.judge:
                    s["crosstalk"] = dict(hub.judge.stats, inputs=list(hub.judge.trs))
                self._send(json.dumps(s).encode(), "application/json")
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


def selftest():
    """The segmenter's speaker-change cut on synthetic audio (no whisper-server needed)."""
    ok = True

    def check(name, cond, got):
        nonlocal ok
        ok &= bool(cond)
        print("%-58s %s  (%s)" % (name, "ok  " if cond else "FAIL", got))

    rng = np.random.default_rng(1)

    def run(spans, **kw):
        """spans: [(seconds, bearing, level)]; returns [(kind, start s, length s)]."""
        g = Segmenter(partial_s=0, **kw)
        out = []
        frames = [rng.normal(0, 1e-4, FRAME).astype(np.float32) for _ in range(50)]   # quiet start
        for f in frames:
            out += [(k, st / 50, 0 if a is None else len(a) / RATE) for k, st, a in g.push(f)]
        for sec, deg, lvl in spans:
            g.bearing = deg
            for _ in range(int(sec * 50)):
                f = rng.normal(0, lvl, FRAME).astype(np.float32)
                out += [(k, st / 50, 0 if a is None else len(a) / RATE) for k, st, a in g.push(f)]
        g.bearing = None
        for _ in range(100):
            out += [(k, st / 50, 0 if a is None else len(a) / RATE)
                    for k, st, a in g.push(rng.normal(0, 1e-4, FRAME).astype(np.float32))]
        return [o for o in out if o[0] == "final"]

    loud, dip = 0.1, 0.02
    # A talks 3 s at 100 deg, a breath, B takes over at 220 deg; the steering follows B 0.5 s late
    r = run([(3.0, 100, loud), (0.12, 100, dip), (0.5, 100, loud), (3.0, 220, loud)])
    check("speaker change without a pause: two utterances", len(r) == 2, r)
    if len(r) == 2:
        check("cut at the breath before the steering moved", abs((r[0][1] + r[0][2]) - 4.1) < 0.2,
              "cut at %.2f s" % (r[0][1] + r[0][2]))
    r = run([(0.8, 100, loud), (4.0, 220, loud)])
    check("bearing moves in the first 1.5 s (steering catching up): one", len(r) == 1, r)
    r = run([(2.0, 100, loud)] + [(0.1, 220, loud), (0.1, 100, loud)] * 15)
    check("bearing flickering (reflections): one utterance", len(r) == 1, r)
    r = run([(2.0, 100, loud), (3.0, 120, loud)])
    check("20 deg drift of one talker: one utterance", len(r) == 1, r)
    r = run([(3.0, 100, loud), (3.0, 220, loud)], change_deg=0)
    check("change_deg 0: off", len(r) == 1, r)
    r = run([(3.0, None, loud), (3.0, None, loud)])
    check("no bearing (laptop mic): as before", len(r) == 1, r)

    # long speech: end between sentences, never cut mid-word at max_s
    hush = 1e-4
    r = run([(4.0, 100, loud), (0.4, 100, hush), (3.0, 100, loud)])
    check("0.4 s pause after 4 s: still one utterance", len(r) == 1, r)
    r = run([(8.0, 100, loud), (0.4, 100, hush), (3.0, 100, loud)])
    check("0.4 s pause after 8 s: ends there (two)", len(r) == 2 and abs(r[1][1] - 9.3) < 0.2, r)
    r = run([(10.4, 100, loud), (0.12, 100, dip), (5.0, 100, loud)])
    cut = r[0][1] + r[0][2] if r else 0
    check("no pause until max_s: cut at the breath, not at 12.7 s",
          len(r) == 2 and abs(cut - 11.46) < 0.15, "cut at %.2f s" % cut)
    r = run([(25.0, 100, loud)])
    check("25 s without any dip: pieces <= 12 s, nothing lost",
          len(r) >= 3 and max(x[2] for x in r) <= 12.01
          and abs(sum(x[2] for x in r) - (r[-1][1] + r[-1][2] - r[0][1])) < 0.05, r)
    r = run([(10.4, 100, loud), (0.12, 100, dip), (3.5, 100, loud), (3.0, 220, loud)])
    check("length cut, then a speaker change 3.5 s later: both cuts", len(r) == 3, r)

    # one stream per person box (PersonRouter): jobs only queue, no Whisper needed
    sched = Scheduler(start=False)
    got = []
    par = Transcriber("http://127.0.0.1:9", on_result=got.append, source="tcp:5701",
                      scheduler=sched)
    labels = RouteLabels(0)
    par.router = PersonRouter(par, labels, lead_ms=0, min_s=1.0)
    t0 = 10_000_000_000
    per = int(0.04e9)

    def say(spans):           # [(seconds, key or None)]: labels every 40 ms, like the heatmap
        out, t = [], t0
        for dur, key in spans:
            for _ in range(int(round(dur / 0.04))):
                if key is not None:
                    out.append([t, key, 100.0 if key == "t1" else 200.0, 1.0])
                t += per
        labels.add(out)
    say([(1.5, "t1"), (0.7, "t2"), (1.3, "t1")])
    audio = np.ones(int(3.5 * RATE), np.float32) * 0.1
    routed = par.router.route(1, "final", t0, audio)
    st = par.router.streams
    j1 = st["t1"].finals[0][1] if "t1" in st and st["t1"].finals else None
    check("A 2.8 s, B 0.7 s: only A's stream gets a final", routed and j1 is not None
          and "t2" not in st, sorted(st))
    if j1 is not None:
        a = j1[3]
        check("A's audio: B's 0.7 s muted, the rest kept, the times unchanged",
              len(a) == len(audio) and a[int(1.8 * RATE)] == 0 and abs(a[int(0.5 * RATE)] - 0.1) < 1e-6
              and abs(a[int(3.0 * RATE)] - 0.1) < 1e-6 and j1[2] == t0, None)
        b1 = st["t1"].bearing(t0, t0 + int(3.5e9))
        check(f"A's results carry A's spot bearing and track ({b1}, {st['t1'].extra})",
              b1 is not None and abs(b1 - 100) < 0.5 and st["t1"].extra["track"] == 1, None)
    labels.lab.clear()
    t0 += int(20e9)
    say([(1.2, "t1"), (1.3, "t2"), (0.3, None), (0.5, "-")])
    par.router.route(2, "partial", t0, np.ones(int(1.0 * RATE), np.float32))
    check("a partial with 1.0 s of A: A's stream gets it", st["t1"].partial is not None
          and "t2" not in st, None)
    par.router.route(2, "final", t0, np.ones(int(3.3 * RATE), np.float32))
    check("then B 1.3 s: both get finals (unlabelled 0.3 s stays with B), nobody's 0.5 s none",
          len(st["t1"].finals) == 2 and len(st["t2"].finals) == 1 and "-" not in st, sorted(st))
    pu = par.router.utts
    par.router.route(3, "partial", t0, np.ones(int(1.1 * RATE), np.float32))
    par.router.drop(3)
    check("a dropped utterance takes back its boxes' partials",
          any(r.get("retracted") == "route" and r["stream"] == "t1" for r in got) and 3 not in pu, got[-1:])
    # which person's stream gets the next Whisper run
    labels.lab.clear()
    t0 += int(20e9)
    for t in list(st.values()):
        t.finals.clear()
        t.partial = None
    say([(1.5, "t1"), (1.7, "t2")])
    par.router.route(5, "partial", t0, np.ones(int(1.6 * RATE), np.float32))
    pa = st["t1"].partial
    par.router.route(5, "partial", t0, np.ones(int(2.8 * RATE), np.float32))
    check("A stopped: no new partial for A, B (1.3 s) gets one",
          st["t1"].partial is pa and st["t2"].partial is not None, None)
    ua = pa[0]
    fake = {"language": "en", "segments": [{"text": " Hello there.", "start": 0.0, "end": 1.4,
                                             "avg_logprob": -0.2, "no_speech_prob": 0.01}]}
    st["t1"].partial, st["t1"].last_partial_run = None, 1.0       # A's partial ran:
    st["t1"].partial_res[ua] = (len(pa[3]), fake, "en")
    st["t2"].last_partial_run = 2.0
    par.router.route(5, "final", t0, np.ones(int(3.2 * RATE), np.float32))
    ja, jb = st["t1"].finals[0][1], st["t2"].finals[0][1]
    check("A's final: its last partial reached past A's voice, B's: not",
          st["t1"].reusable(ja) and not st["t2"].reusable(jb),
          (ja[4], len(pa[3]), jb[4]))
    with sched.cv:
        st["t2"].finals[0] = (0.0, jb)                              # B queued first, even
        first = sched._next()
        second = sched._next()
    check("the final that needs no Whisper run goes first, then by when the voice ended",
          first[0] is st["t1"] and second[0] is st["t2"], None)
    n_got = len(got)
    st["t1"]._run(*ja)
    check("A's final from its partial, without Whisper (the server here doesn't exist)",
          len(got) == n_got + 1 and got[-1]["text"] == "Hello there." and got[-1]["type"] == "final"
          and st["t1"].stats["reused"] == 1 and ua not in st["t1"].partial_res, got[-1:])
    labels.lab.clear()
    t0 += int(20e9)
    say([(1.2, "t1"), (1.2, "-")])
    par.router.route(6, "partial", t0, np.ones(int(2.4 * RATE), np.float32))
    st["-"].last_partial_run, st["t1"].last_partial_run = 0.0, 5.0
    with sched.cv:
        nxt = sched._next()
    check("a partial on nobody's box waits for the people's", nxt[0] is st["t1"], None)
    with sched.cv:
        nxt = sched._next()
    check("... and runs when nobody else wants one", nxt[0] is st["-"], None)
    j_early = (1, "final", t0, np.ones(RATE, np.float32), {"voice_end": RATE // 2})
    j_late = (2, "final", t0, np.ones(RATE, np.float32), {"voice_end": RATE})
    check("voice end: own frames for a person's stream, the audio's end otherwise",
          voice_end_ns(j_early) == t0 + int(0.5e9) and voice_end_ns(j_late[:4]) == t0 + int(1e9), None)
    labels.last_rx = 0
    check("no labels lately: the input runs its utterance itself",
          par.router.route(4, "final", t0, audio) is False, None)
    print("self-test", "passed" if ok else "FAILED")
    return ok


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
    ap.add_argument("--change-deg", type=float, default=35.0,
                    help="stamped streams: cut an utterance where the steered bearing moves this "
                         "far away for --change-ms (someone else took over); 0 = off (default 35)")
    ap.add_argument("--change-ms", type=int, default=300, help="see --change-deg (default 300)")
    ap.add_argument("--selftest", action="store_true", help="offline test of the segmenter, then exit")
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
    ap.add_argument("--pair", metavar="IN1,IN2",
                    help="two inputs that carry two talkers (e.g. tcp:5701,tcp:5703 from doa_live "
                         "--speech-to / --speech2-to): the same words in both are kept only in "
                         "the louder one (PairJudge), and each starts from the other's noise floor")
    ap.add_argument("--route", metavar="IN",
                    help="one stream per person box for this input (e.g. tcp:5701): its "
                         "utterances are split by whose box the heatmap's loudest spot was on, "
                         "from the camera receiver's labels (PersonRouter)")
    ap.add_argument("--route-port", type=int, default=5704,
                    help="udp port for the receiver's person labels (default 5704)")
    ap.add_argument("--route-lead-ms", type=int, default=250,
                    help="a frame takes the label of this much later: the heatmap is smoothed "
                         "and moves to a new talker late (default 250)")
    ap.add_argument("--route-min-s", type=float, default=1.0,
                    help="Whisper runs a box's part only with this much loudest spot on it "
                         "(default 1)")
    ap.add_argument("--exit-after-input", action="store_true",
                    help="quit when a wav/stdin input ends (default for wav/stdin)")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(0 if selftest() else 1)

    hub = Hub(log_path=args.log)
    ids = itertools.count(1)
    sched = Scheduler()                          # one Whisper worker for all inputs
    pair = args.pair.split(",") if args.pair else []
    if pair and len(pair) != 2:
        sys.exit("--pair: two inputs, e.g. tcp:5701,tcp:5703")
    publish = [hub.publish]                      # results go through the PairJudge, if any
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
                        partial_s=0 if args.no_partials else args.partial_s,
                        change_deg=args.change_deg, change_ms=args.change_ms)
        inputs.append((kind, arg, rate, Transcriber(
            args.server, lambda r: publish[0](r), args.language, args.prompt,
            server_vad=args.server_vad, segmenter=seg, source=spec, ids=ids,
            hallucinations=args.hallucinations, on_raw=hub.publish, scheduler=sched)))
    trs = [t for *_, t in inputs]
    tr = trs[0]
    if pair:
        by = {t.source: t for t in trs}
        if not all(p in by for p in pair):
            sys.exit(f"--pair {args.pair}: not among the inputs {list(by)}")
        a, b = by[pair[0]], by[pair[1]]
        a.seg.floor_hint = lambda: b.seg.floor
        b.seg.floor_hint = lambda: a.seg.floor
        hub.judge = PairJudge(a, b, hub.publish)
        publish[0] = hub.judge
        print(f"two talkers: {a.source} and {b.source}", flush=True)
    if args.route:
        by = {t.source: t for t in trs}
        if args.route not in by:
            sys.exit(f"--route {args.route}: not among the inputs {list(by)}")
        rt = by[args.route]
        rt.router = PersonRouter(rt, RouteLabels(args.route_port), args.route_lead_ms,
                                 args.route_min_s)
        print(f"route: {args.route} splits into one stream per person box", flush=True)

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
