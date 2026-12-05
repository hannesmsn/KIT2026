"""Key values of the speech and sound pipeline, adjustable from the camera page.

The camera receiver serves them as GET /settings and changes them with POST /settings
({"key": value, ...} or {"reset": true}). Where each value goes:

  whisper  software/whisper/transcriber.py, via its POST /control (VAD, confidence filters,
           language). A value you changed is saved and pushed again whenever the
           transcriber restarts; values you never touched stay as the transcriber has them.
  filter   tools/doa_live.py, inside the speech filter messages (SpeechFilterLink, 5 Hz).
  overlay  sound_overlay.SoundOverlay attributes (heatmap and speaking-person rule).

Changed values are saved to a JSON file (default settings.json next to this file), so they
survive restarts; reset deletes them and goes back to the defaults below.
"""

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("settings")

# key: (target, group, label, kind, options, default, help)
#   kind "num": options = (min, max, step); "select": options = choices; "text": None
SCHEMA = {
    # ---- Whisper: when it runs
    "snr_db": ("whisper", "Whisper: when it starts", "Speech threshold above noise (dB)", "num",
               (2, 25, 0.5), 10.0,
               "A 20 ms frame counts as speech when it is this far above the learned noise "
               "floor. Lower: quieter or farther speech triggers, but also more noise."),
    "min_db": ("whisper", "Whisper: when it starts", "Absolute minimum level (dBFS)", "num",
               (-90, -20, 1), -62.0,
               "Frames below this never count as speech, whatever the noise floor."),
    "start_ms": ("whisper", "Whisper: when it starts", "Loud time to start (ms)", "num",
                 (20, 500, 20), 80,
                 "This much loud audio in a row starts an utterance."),
    "hang_ms": ("whisper", "Whisper: when it starts", "Quiet time to end (ms)", "num",
                (200, 3000, 100), 900,
                "This much quiet ends an utterance. Longer: fewer sentences cut in two, "
                "but the text comes later."),
    "min_voiced_ms": ("whisper", "Whisper: when it starts", "Minimum speech (ms)", "num",
                      (20, 1500, 20), 240,
                      "Utterances with less loud audio than this are dropped before Whisper "
                      "(shown as 'vad drop' in the raw output)."),
    "preroll_ms": ("whisper", "Whisper: when it starts", "Audio kept before the start (ms)",
                   "num", (0, 1000, 20), 300,
                   "So the first syllable isn't cut off."),
    "max_utterance_s": ("whisper", "Whisper: when it starts", "Longest utterance (s)", "num",
                        (2, 30, 1), 12.0, "Longer speech is cut here and continued."),
    "partial_s": ("whisper", "Whisper: when it starts", "Partial result every (s)", "num",
                  (0, 5, 0.5), 1.0,
                  "Early guesses while someone is still speaking; 0 = finals only. Each "
                  "partial is a Whisper run (about 0.3 s with fast partials, 1 s without), "
                  "so fewer partials free the GPU."),
    "fast_partials": ("whisper", "Whisper: when it starts", "Fast partials (1 = on)", "num",
                      (0, 1, 1), 1,
                      "Partials with Whisper's window cut to the audio plus 2.5 s and no "
                      "retries: about 3x quicker on short audio, a little less accurate. "
                      "Finals always use the full window."),
    # ---- Whisper: what it keeps
    "language": ("whisper", "Whisper: what it keeps", "Language", "select",
                 ("de", "en"), "de",
                 "What people speak; also the DE / EN switch under the video. No detection "
                 "(it costs about 1 s per run with large-v3-turbo). Speech in the other "
                 "language comes out translated or garbled."),
    "prompt": ("whisper", "Whisper: what it keeps", "Expected words", "text", None, "",
               "Names and jargon Whisper should expect, e.g. 'KIT2026, Jetson, Feather'."),
    "min_logprob": ("whisper", "Whisper: what it keeps", "Minimum confidence (avg logprob)",
                    "num", (-3, 0, 0.05), -1.0,
                    "Segments Whisper is less sure of than this are dropped. 0 is certain; "
                    "below -1 is mostly guessing."),
    "max_no_speech": ("whisper", "Whisper: what it keeps", "Max no-speech probability", "num",
                      (0, 1, 0.05), 0.6,
                      "A segment is dropped when Whisper thinks it is no speech above this "
                      "AND its confidence is below -0.5."),
    "hallucinations": ("whisper", "Whisper: what it keeps", "Drop 'Thank you.' & co.",
                       "select", ("off", "unsure", "always"), "unsure",
                       "Whisper's usual phrases over noise ('Thank you.', 'Bye.', 'Untertitel "
                       "...') as a whole utterance: keep (off), drop when the decoder was "
                       "unsure, or always drop."),
    # ---- direction filter and mic choice (doa_live)
    "tol": ("filter", "Mic and direction filter", "Filter tolerance", "num", (0.1, 2, 0.05),
            0.6,
            "How much worse a frequency's direction may fit the speaker than the best "
            "direction before it is turned down. Higher: gentler, keeps more."),
    "floor_db": ("filter", "Mic and direction filter", "Filter attenuation (dB)", "num",
                 (-40, 0, 1), -20.0,
                 "How far sound from other directions is turned down. 0 = filter has no "
                 "effect."),
    "switch_deg": ("filter", "Mic and direction filter", "Mic switch hysteresis (deg)", "num",
                   (0, 90, 5), 20.0,
                   "Whisper changes to another mic only when that one is this much closer "
                   "to the speaker."),
    # ---- speaking person (overlay)
    "hot": ("overlay", "Speaking person", "Heat to mark a person (0-1)", "num",
            (0.1, 1, 0.05), 0.5,
            "A person box is the sound source (white box, bubble, filter target) when the "
            "heatmap inside it is above this share of the display scale."),
    "margin": ("overlay", "Speaking person", "Filter sector margin (deg)", "num", (0, 45, 1),
               10.0, "Added on each side of the person's box for the direction filter."),
    "min_half": ("overlay", "Speaking person", "Filter sector at least ± (deg)", "num",
                 (5, 90, 1), 15.0, "Narrowest sector the filter listens to."),
    "min_cap": ("overlay", "Speaking person", "Sector next to another sound ± (deg)", "num",
                (2, 30, 1), 5.0,
                "When another sound source is inside the sector (a second talker close by), "
                "the sector is narrowed to half the way to it, but not below this."),
    "two_talkers": ("overlay", "Speaking person", "Second talker's own transcript (1 = on)",
                    "num", (0, 1, 1), 1,
                    "1: when the map shows a second source next to the speaking person for "
                    "about 0.6 s (on a person, if it is in the picture), a second stream, "
                    "filtered toward them, goes to Whisper as well (tcp:5703), and the same "
                    "words heard in both are kept only where they were louder. Needs the "
                    "speech filter on. 0: one stream, as before; frees the GPU."),
    # ---- heatmap (overlay)
    "tau": ("overlay", "Heatmap", "Smoothing (s)", "num", (0.1, 3, 0.1), 0.6,
            "Time constant of the heatmap. Longer: steadier, slower."),
    "gamma": ("overlay", "Heatmap", "Sharpening (power)", "num", (1, 5, 0.5), 3.0,
              "Higher: narrower spots. Changing it also changes the scale, so adjust the "
              "display threshold with it."),
    "ref": ("overlay", "Heatmap", "Display threshold", "num", (0.0005, 0.1, 0.0005), 0.006,
            "Heat that fills the colour scale when the room is quiet. Lower: weak sounds "
            "show; higher: only loud ones."),
    "el_sharp": ("overlay", "Heatmap", "Height sharpening (power)", "num", (0, 12, 0.5), 6.0,
                 "The mics only hear a sound's height as a slightly shorter delay, so each "
                 "bearing's profile from bottom to top is stretched and raised to this power. "
                 "Higher: a tighter spot at the source's height; 0: a full-height band. "
                 "Everything is taken to be above the mics."),
    "spot": ("overlay", "Heatmap", "Spot width (deg)", "num", (0, 15, 0.5), 4.0,
             "Each 40 ms of sound adds a spot this wide at its direction. Narrow spots keep two "
             "people 20-40 deg apart as two spots; 0 draws each direction's whole lobe "
             "(the earlier map, which merges them)."),
    "hit_gain": ("overlay", "Heatmap", "Onset boost", "num", (0, 1, 0.05), 0.1,
                 "Extra heat from each detected sound onset (its direct sound). Onsets come "
                 "from the total level, so a loud talker's drown out a second one's: keep it "
                 "low when two people talk."),
}


def _coerce(key, v):
    target, group, label, kind, opt, default, _ = SCHEMA[key]
    if kind == "num":
        v = float(v)
        if v != v:
            raise ValueError(f"{key}: not a number")
        v = min(max(v, opt[0]), opt[1])
        v = round(opt[0] + round((v - opt[0]) / opt[2]) * opt[2], 6)     # on the step grid
        return int(round(v)) if isinstance(default, int) else v
    v = str(v)
    if kind == "select" and v not in opt:
        raise ValueError(f"{key}: one of {', '.join(opt)}")
    return v[:500]


class LiveSettings:
    def __init__(self, path, overlay=None, flink=None,
                 whisper_url="http://127.0.0.1:8081"):
        self.path, self.overlay, self.flink = path, overlay, flink
        self.whisper_url = whisper_url.rstrip("/")
        self.saved = {}                 # what the user changed (persisted)
        self.whisper_live = None        # the transcriber's /config, last read
        self.whisper_error = None
        self.lock = threading.Lock()
        try:
            with open(path) as f:
                for k, v in json.load(f).items():
                    try:
                        if k in SCHEMA:
                            self.saved[k] = _coerce(k, v)
                    except ValueError as e:          # a value an older version allowed
                        log.warning("settings file: %s ignored (%s)", k, e)
            log.info("settings from %s: %s", path, self.saved)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("settings file %s ignored: %s", path, e)
        self._apply_local()
        threading.Thread(target=self._sync, name="whisper-settings", daemon=True).start()

    # ---- values
    def value(self, key):
        if key in self.saved:
            return self.saved[key]
        if SCHEMA[key][0] == "whisper" and self.whisper_live and key in self.whisper_live:
            return self.whisper_live[key]
        return SCHEMA[key][5]

    def snapshot(self):
        return {"schema": [{"key": k, "target": t, "group": g, "label": lb, "kind": kd,
                            "options": o, "default": d, "help": h}
                           for k, (t, g, lb, kd, o, d, h) in SCHEMA.items()],
                "values": {k: self.value(k) for k in SCHEMA},
                "changed": sorted(self.saved),
                "whisper_reachable": self.whisper_live is not None,
                "whisper_error": self.whisper_error,
                "file": self.path}

    def update(self, cmd):
        """POST /settings. Raises ValueError for bad keys or values."""
        if cmd.get("reset"):
            with self.lock:
                self.saved = {}
                self._save()
            self._apply_local()
            self._push_whisper({k: s[5] for k, s in SCHEMA.items() if s[0] == "whisper"})
            log.info("settings reset to defaults")
            return
        new = {}
        for k, v in cmd.items():
            if k not in SCHEMA:
                raise ValueError(f"unknown setting {k!r}")
            new[k] = _coerce(k, v)
        with self.lock:
            self.saved.update(new)
            self._save()
        log.info("settings: %s", new)
        self._apply_local()
        w = {k: v for k, v in new.items() if SCHEMA[k][0] == "whisper"}
        if w:
            self._push_whisper(w)

    # ---- plumbing
    def _save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.saved, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save settings to %s: %s", self.path, e)

    def _apply_local(self):
        if self.overlay is not None:
            for k, s in SCHEMA.items():
                if s[0] == "overlay":
                    setattr(self.overlay, k, float(self.value(k)))
        if self.flink is not None:
            self.flink.params = {k: float(self.value(k)) for k, s in SCHEMA.items()
                                 if s[0] == "filter"}

    def _push_whisper(self, values):
        req = urllib.request.Request(self.whisper_url + "/control", method="POST",
                                     data=json.dumps(values).encode())
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                self.whisper_live = json.loads(r.read()).get("config", self.whisper_live)
            self.whisper_error = None
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.whisper_error = f"transcriber: {e}"
            log.warning("could not set %s on the transcriber: %s", values, e)

    def _sync(self):
        """Reads the transcriber's settings every 3 s and pushes the saved ones again when
        they differ (the transcriber was restarted)."""
        while True:
            try:
                with urllib.request.urlopen(self.whisper_url + "/config", timeout=3) as r:
                    live = json.loads(r.read())
                self.whisper_live, self.whisper_error = live, None
                with self.lock:
                    diff = {k: v for k, v in self.saved.items()
                            if SCHEMA[k][0] == "whisper" and live.get(k) != v}
                if diff:
                    log.info("transcriber settings differ, setting %s", diff)
                    self._push_whisper(diff)
            except (urllib.error.URLError, OSError, ValueError) as e:
                self.whisper_live, self.whisper_error = None, f"transcriber: {e}"
            time.sleep(3)
