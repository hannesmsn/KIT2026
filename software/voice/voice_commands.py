#!/usr/bin/env python3
"""Voice commands for the deck: "Keksimperium, start meeting" / "Cookie Empire, turn 30".

Runs on the Jetson next to the camera receiver (software/comms) and the transcriber
(software/whisper). It reads every Whisper result through the camera receiver
(http://127.0.0.1:8080/speech?all: the deck mics and the laptop mic), looks for the wake
word and runs the command that follows it by switching what the camera page switches:

    cd ~/kit2026/voice
    python3 voice_commands.py               # listen and act
    python3 voice_commands.py --dry-run     # listen, log what it would do, change nothing
    python3 voice_commands.py --selftest    # offline test of the parser and the actions
    python3 voice_commands.py --say "Keksimperium, turn left 45"   # one command, typed

Wake word: "Keksimperium" or "Cookie Empire", anywhere in the sentence. Whisper writes it
in many ways ("Keks-Imperium", "Kecks Imperium", "Cookie-Empire", "Kuki Empire"); one to
three words that together come close enough (difflib ratio >= --wake-ratio) count. On
start the two words are added to the transcriber's "Expected words" (camera page setting
"prompt"), which makes Whisper spell them right; --no-prompt leaves the setting alone.

Commands (English or German, after the wake word, or before it):

  start meeting      / Meeting starten     marking on + meeting transcript on
  stop meeting       / Meeting beenden     meeting transcript off (the file is kept)
  start tracking     / verfolgen           turn to whoever speaks + marking on
  stop tracking                            turning off + marking off
  start marking      / markieren           orange box and speech bubbles on the speaker
  stop marking                             marking off
  no turns           / nicht drehen        turning off, a turn on the way is cancelled
  turn 30            / dreh dich 30 Grad   turn 30 deg to the right (+ = right, clockwise
  turn left 45       / 45 Grad links       seen from above); left or minus: to the left;
  turn right                               a direction without a number: 90 deg; always
                                           the short way round (250 right = 110 left)
  turn around        / dreh dich um        180 deg
  look at me         / schau mich an       turn the camera to whoever said the command
  german / english   / deutsch / englisch  the language Whisper listens for
  filter on / off                          the speech filter (only the speaker's direction)
  help               / Hilfe               the camera page lists the commands
  stop               / stopp, halt         everything off: turning, marking, meeting

Turning and "look at me" switch following off first, otherwise the follower would turn
straight back to the loudest speaker.

Meeting transcript: while a meeting runs, every final Whisper result (except the commands
themselves) goes to meetings/meeting_<date>_<time>.md (and .jsonl) with the time, a
speaker label and the text. Speakers are told apart by direction: results within
--speaker-sep deg of a known speaker belong to them, others start "Person N". Directions
are kept in the room's frame (the deck's turn from the sound overlay's /sound "deck"), so
labels survive a turn of the deck, as far as the overlay knows the turn.

Status page: http://192.168.55.1:8083/ (commands heard, modes, meetings to download, a box
to type a command). POST /command {"text": "start meeting"} runs one (wake word optional).

What it switches on the camera receiver (software/comms/jetson/camera_receiver.py):
  POST /follow {"enabled": bool}       the page's "Follow speaker" switch
  POST /follow {"turn": deg | null}    a turn by deg; software/servo/follow_speaker.py does it
  POST /modes {"marking", "meeting", "voice"}   the page's "Mark speaker", "Speech bubbles"
                                       and "Transcript" checkboxes, and the last command
  POST /speech_filter, POST /settings  speech filter, Whisper language and prompt
Only the Python standard library.
"""

import argparse
import difflib
import html
import json
import logging
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("voice")

CAMERA_DECK_DEG = 270.0      # the camera looks along -y of the deck (as everywhere in this repo)

# The wake word, as Whisper may write it, without spaces or hyphens.
WAKE_FORMS = ("keksimperium", "keksemperium", "cookieempire", "cookieimperium", "keksempire",
              "cookiempire", "kukiempire", "kukiimperium")
WAKE_PROMPT = "Keksimperium, Cookie Empire"

HELP = ("start meeting · stop meeting · start tracking · start marking · no turns · "
        "turn 30 / turn left 45 · turn around · look at me · german / english · "
        "filter on / off · stop")


def wrap180(d):
    return (d + 180.0) % 360.0 - 180.0


# --------------------------------------------------------------------------- parsing

def normalize(text):
    """Lower case, umlauts as ae/oe/ue/ss, no punctuation except a minus before a number."""
    t = text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    t = re.sub(r"(?<![\w])-(?=\d)", " minus ", t)          # "-30" -> "minus 30"
    t = re.sub(r"(\d)[.,](\d)", r"\1p\2", t)               # keep 22.5 as one token
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"(\d)p(\d)", r"\1.\2", t)
    return " ".join(t.split())


def find_wake(tokens, min_ratio=0.82):
    """(start, end) token indices of the wake word, or None. Joins 1-3 neighbouring tokens."""
    best = None
    for n in (1, 2, 3):
        for i in range(len(tokens) - n + 1):
            joined = "".join(tokens[i:i + n])
            if not 8 <= len(joined) <= 18:
                continue
            r = max(difflib.SequenceMatcher(None, joined, w).ratio() for w in WAKE_FORMS)
            if r >= min_ratio and (best is None or r > best[0]):
                best = (r, i, i + n)
    return None if best is None else (best[1], best[2])


_UNITS = {"null": 0, "zero": 0, "one": 1, "eins": 1, "ein": 1, "eine": 1, "two": 2, "zwei": 2,
          "three": 3, "drei": 3, "four": 4, "vier": 4, "five": 5, "fuenf": 5, "six": 6,
          "sechs": 6, "seven": 7, "sieben": 7, "eight": 8, "acht": 8, "nine": 9, "neun": 9,
          "ten": 10, "zehn": 10, "eleven": 11, "elf": 11, "twelve": 12, "zwoelf": 12,
          "fifteen": 15, "fuenfzehn": 15, "twenty": 20, "zwanzig": 20, "thirty": 30,
          "dreissig": 30, "forty": 40, "vierzig": 40, "fortyfive": 45, "fifty": 50,
          "fuenfzig": 50, "sixty": 60, "sechzig": 60, "seventy": 70, "siebzig": 70,
          "eighty": 80, "achtzig": 80, "ninety": 90, "neunzig": 90, "hundred": 100,
          "hundert": 100, "einhundert": 100, "hundertachtzig": 180, "hundredeighty": 180}


def word_number(w):
    """A number word in English or German (up to a few hundred), or None.
    "fuenfundvierzig" = 45, "hundertzwanzig" = 120, "fortyfive" = 45."""
    if w in _UNITS:
        return _UNITS[w]
    m = re.fullmatch(r"(\w+?)und(\w+)", w)                 # German: fuenf-und-vierzig
    if m and m.group(1) in _UNITS and m.group(2) in _UNITS and _UNITS[m.group(2)] >= 20:
        return _UNITS[m.group(1)] + _UNITS[m.group(2)]
    for head, val in (("hundert", 100), ("hundred", 100)):
        for pre, mul in (("", 1), ("ein", 1), ("one", 1), ("zwei", 2), ("two", 2),
                         ("drei", 3), ("three", 3)):
            if w.startswith(pre + head) and len(w) > len(pre + head):
                rest = word_number(w[len(pre + head):].removeprefix("and"))
                if rest is not None and rest < 100:
                    return mul * val + rest
    return None


def find_number(tokens):
    """The first number in the tokens (digits or words, "minus" in front), or None."""
    i = 0
    while i < len(tokens):
        t, sign = tokens[i], 1.0
        if t in ("minus", "negative") and i + 1 < len(tokens):
            sign, i = -1.0, i + 1
            t = tokens[i]
        if re.fullmatch(r"\d+(\.\d+)?", t):
            return sign * float(t)
        v = word_number(t)
        if v is None and i + 1 < len(tokens):              # "ninety five", "hundred eighty"
            v = word_number(t + tokens[i + 1])
            if v is not None:
                i += 1
        if v is not None:
            # "hundred and twenty", "one hundred eighty"
            if v in (1, 2, 3) and i + 1 < len(tokens) and tokens[i + 1] in ("hundred", "hundert"):
                v *= 100
                i += 1
            if v >= 100 and i + 1 < len(tokens):
                nxt = tokens[i + 2] if tokens[i + 1] in ("and", "und") and i + 2 < len(tokens) else tokens[i + 1]
                r = word_number(nxt)
                if r is not None and r < 100:
                    v += r
            return sign * float(v)
        i += 1
    return None


class Command:
    def __init__(self, name, arg=None):
        self.name, self.arg = name, arg

    def __eq__(self, other):
        return isinstance(other, Command) and (self.name, self.arg) == (other.name, other.arg)

    def __repr__(self):
        return "Command(%r%s)" % (self.name, "" if self.arg is None else ", %r" % self.arg)

    def label(self):
        if self.name == "turn":
            return "turn %d° %s" % (abs(self.arg), "right" if self.arg >= 0 else "left")
        return {"meeting_start": "start meeting", "meeting_stop": "stop meeting",
                "tracking_start": "start tracking", "tracking_stop": "stop tracking",
                "marking_start": "start marking", "marking_stop": "stop marking",
                "no_turns": "no turns", "look_at_me": "look at me", "stop": "stop",
                "language": "language %s" % self.arg, "filter": "speech filter %s"
                % ("on" if self.arg else "off"), "help": HELP}.get(self.name, self.name)


STOP_WORDS = {"stop", "stopp", "stoppe", "stoppen", "end", "ende", "beende", "beenden",
              "halt", "anhalten", "aus", "ausschalten", "off", "cancel", "abbrechen",
              "schluss", "finish", "quit", "pause"}
NO_WORDS = {"no", "kein", "keine", "nicht", "dont", "don", "do not", "nie"}


def has(tokens, *words):
    return any(w in tokens for w in words)


def parse_command(text):
    """The command in a (normalized) piece of text after or before the wake word, or None."""
    tokens = text.split()
    if not tokens:
        return None
    flat = "".join(tokens)                   # compounds: "startmarking", "meetingstarten"
    stop = bool(STOP_WORDS & set(tokens)) or flat.startswith(("stop", "beende"))
    neg = bool(NO_WORDS & set(tokens))
    meeting = any(w in flat for w in ("meeting", "besprechung", "sitzung", "protokoll", "mitschrift"))
    tracking = any(w in flat for w in ("tracking", "tracken", "verfolg", "followme", "folgemir", "folgmir"))
    marking = any(w in flat for w in ("marking", "markier", "markieren"))
    turnw = any(t.startswith(("turn", "dreh", "rotat", "schwenk")) for t in tokens)

    if meeting:
        return Command("meeting_stop" if stop else "meeting_start")
    if tracking:
        return Command("tracking_stop" if stop or neg else "tracking_start")
    if marking:
        return Command("marking_stop" if stop or neg else "marking_start")
    if (turnw or has(tokens, "turns", "turning", "drehung", "drehungen")) and (neg or stop):
        return Command("no_turns")
    if "turnaround" in flat or "drehdichum" in flat or has(tokens, "umdrehen", "umdrehung"):
        return Command("turn", 180.0)
    if re.search(r"\b(look|schau|guck|sieh)\w* (at )?(me|mich|her|hier|hierher)\b", text) \
            or has(tokens, "hierher") or "overhere" in flat or "lookhere" in flat:
        return Command("look_at_me")
    left = has(tokens, "left", "links", "linksrum", "counterclockwise", "gegen")
    right = has(tokens, "right", "rechts", "rechtsrum", "clockwise")
    num = find_number(tokens)
    if turnw or (num is not None and (has(tokens, "degrees", "degree", "grad") or left or right)) \
            or ((left or right) and len(tokens) <= 3):
        if num is None:
            if not (left or right):
                return None
            num = 90.0
        deg = -abs(num) if left else abs(num) if right else num
        deg = wrap180(deg) if abs(deg) > 180 else deg
        return Command("turn", float(deg))
    if has(tokens, "deutsch", "german", "germany"):
        return Command("language", "de")
    if has(tokens, "english", "englisch", "englich"):
        return Command("language", "en")
    if has(tokens, "filter", "filters"):
        if has(tokens, "on", "an", "ein", "einschalten", "start", "starten"):
            return Command("filter", True)
        if stop or neg:
            return Command("filter", False)
        return None
    if has(tokens, "help", "hilfe", "commands", "befehle"):
        return Command("help")
    if stop or has(tokens, "stand", "everything", "alles") and stop:
        return Command("stop")
    return None


def parse(text, min_ratio=0.82, need_wake=True):
    """(Command or None, wake word found) for one Whisper text."""
    tokens = normalize(text).split()
    w = find_wake(tokens, min_ratio)
    if w is None:
        if need_wake:
            return None, False
        return parse_command(" ".join(tokens)), False
    after, before = " ".join(tokens[w[1]:]), " ".join(tokens[:w[0]])
    cmd = parse_command(after) or parse_command(before)
    return cmd, True


# --------------------------------------------------------------------------- meeting log

class Meeting:
    """One meeting transcript: Markdown for people, JSON lines for programs."""

    def __init__(self, out_dir, sep_deg=25.0, clock=time.time):
        os.makedirs(out_dir, exist_ok=True)
        self.t0 = clock()
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(self.t0))
        self.name = "meeting_%s" % stamp
        self.md_path = os.path.join(out_dir, self.name + ".md")
        self.jsonl_path = os.path.join(out_dir, self.name + ".jsonl")
        self.sep, self.clock = sep_deg, clock
        self.speakers = []                 # [room bearing, n]: running mean per speaker
        self.lines = 0
        with open(self.md_path, "w", encoding="utf-8") as f:
            f.write("# Meeting %s\n\n" % time.strftime("%Y-%m-%d %H:%M", time.localtime(self.t0)))
            f.write("Speakers are told apart by the direction their voice came from "
                    "(room frame, degrees counterclockwise seen from above).\n\n")

    def speaker(self, room_deg):
        if room_deg is None:
            return "?"
        best = None
        for i, (deg, n) in enumerate(self.speakers):
            d = abs(wrap180(room_deg - deg))
            if d <= self.sep and (best is None or d < best[0]):
                best = (d, i)
        if best is None:
            self.speakers.append([room_deg % 360.0, 1])
            return "Person %d" % len(self.speakers)
        i = best[1]
        deg, n = self.speakers[i]
        n = min(n + 1, 20)                 # follow someone who moves, slowly
        self.speakers[i] = [(deg + wrap180(room_deg - deg) / n) % 360.0, n]
        return "Person %d" % (i + 1)

    def add(self, text, room_deg=None, source=None, t=None):
        t = self.clock() if t is None else t
        who = self.speaker(room_deg)
        if source == "tcp:5700":
            who = "Laptop mic"
        clock_s = time.strftime("%H:%M:%S", time.localtime(t))
        where = "" if room_deg is None else " (%.0f°)" % (room_deg % 360.0)
        with open(self.md_path, "a", encoding="utf-8") as f:
            f.write("**[%s] %s%s:** %s\n\n" % (clock_s, who, where, text.strip()))
        with open(self.jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(t, 3), "speaker": who, "room_deg": None if room_deg is None
                                else round(room_deg % 360.0, 1), "source": source,
                                "text": text.strip()}, ensure_ascii=False) + "\n")
        self.lines += 1
        return who

    def close(self):
        dur = self.clock() - self.t0
        with open(self.md_path, "a", encoding="utf-8") as f:
            f.write("---\nEnded %s, %d min, %d contributions, %d speakers.\n"
                    % (time.strftime("%H:%M", time.localtime(self.clock())), round(dur / 60),
                       self.lines, len(self.speakers)))


# --------------------------------------------------------------------------- actions

class Http:
    """POST/GET JSON to the camera receiver."""

    def __init__(self, base, dry_run=False):
        self.base, self.dry = base.rstrip("/"), dry_run

    def post(self, path, body):
        if self.dry:
            log.info("dry run: POST %s %s", path, json.dumps(body))
            return {}
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read() or b"{}")

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=3) as r:
            return json.loads(r.read() or b"{}")


class Voice:
    """Turns Whisper results into commands and commands into switches on the camera receiver."""

    def __init__(self, http, args, clock=time.time):
        self.http, self.a, self.clock = http, args, clock
        self.marking = self.meeting_on = False
        self.meeting = None
        self.done = {}                 # (source, utt) -> handled, so revised finals don't repeat
        self.recent = deque(maxlen=10)  # (t, command) to drop the same command from two mics
        self.history = deque(maxlen=50)  # what the status page lists
        self.deck = {"session": None, "deg": 0.0, "offset": 0.0}
        self.lock = threading.Lock()

    # input
    def on_event(self, ev):
        if ev.get("type") != "final" or ev.get("retracted"):
            return
        text = (ev.get("text") or "").strip()
        if not text:
            return
        key = (ev.get("source"), ev.get("utt"))
        cmd, wake = parse(text, self.a.wake_ratio)
        if wake:
            if key in self.done:
                return
            self.done[key] = True
            if len(self.done) > 500:
                for k in list(self.done)[:250]:
                    del self.done[k]
            self.handle(cmd, text, ev)
        elif self.meeting is not None and key not in self.done:
            if ev.get("revised"):          # a crosstalk fix of a line already written: skip
                return
            self.done[key] = True
            deg = ev.get("deg_now", ev.get("deg"))
            room = None if deg is None else self.to_room(float(deg))
            who = self.meeting.add(text, room, ev.get("source"))
            log.info("meeting: %s: %s", who, text)

    def say(self, text):
        """A typed command (--say, POST /command): wake word optional."""
        cmd, _ = parse(text, self.a.wake_ratio, need_wake=False)
        return self.handle(cmd, text, {})

    # the deck's turn, for room-frame speaker labels
    def to_room(self, deck_deg):
        try:
            d = self.http.get("/sound.json").get("deck") or {}
        except (urllib.error.URLError, OSError, ValueError):
            d = {}
        if d.get("session") is not None and d.get("deg") is not None:
            if d["session"] != self.deck["session"]:
                if self.deck["session"] is not None:      # new servo session starts at 0
                    self.deck["offset"] += self.deck["deg"]
                self.deck["session"] = d["session"]
            self.deck["deg"] = float(d["deg"])
        return (deck_deg + self.deck["offset"] + self.deck["deg"]) % 360.0

    # output
    def handle(self, cmd, heard, ev):
        now = self.clock()
        if cmd is not None and any(c == cmd and now - t < 3.0 for t, c in self.recent):
            log.info("same command again within 3 s (another mic): %s", cmd.label())
            return None
        ok, err = cmd is not None, None
        if ok:
            self.recent.append((now, cmd))
            try:
                self.run(cmd, ev)
            except (urllib.error.URLError, OSError, ValueError) as e:
                ok, err = False, str(e)
                log.warning("%s failed: %s", cmd.label(), e)
        label = cmd.label() if cmd is not None else "?"
        log.info("heard %r -> %s%s", heard, label, "" if err is None else " (failed: %s)" % err)
        entry = {"t": now, "heard": heard, "command": label if err is None else "%s (failed)" % label,
                 "ok": ok, "source": ev.get("source")}
        with self.lock:
            self.history.appendleft(entry)
        try:
            self.http.post("/modes", {"voice": {"heard": heard, "command": entry["command"], "ok": ok}})
        except (urllib.error.URLError, OSError, ValueError):
            pass
        return cmd

    def run(self, cmd, ev):
        n, h = cmd.name, self.http
        if n in ("meeting_start", "tracking_start", "marking_start"):
            self.set_modes(marking=True, meeting=True if n == "meeting_start" else None)
            if n == "tracking_start":
                h.post("/follow", {"enabled": True})
        elif n == "meeting_stop":
            self.set_modes(meeting=False)
        elif n == "tracking_stop":
            h.post("/follow", {"enabled": False, "turn": None})
            self.set_modes(marking=False)
        elif n == "marking_stop":
            self.set_modes(marking=False)
        elif n == "no_turns":
            h.post("/follow", {"enabled": False, "turn": None})
        elif n == "turn":
            h.post("/follow", {"enabled": False, "turn": cmd.arg})
        elif n == "look_at_me":
            deg = ev.get("deg_now", ev.get("deg"))
            if deg is None:
                raise ValueError("no direction for this voice (laptop mic?)")
            turn = round(wrap180(self.a.camera_deg - float(deg)), 1)    # + = right
            h.post("/follow", {"enabled": False, "turn": turn if abs(turn) >= 3 else None})
        elif n == "language":
            h.post("/settings", {"language": cmd.arg})
        elif n == "filter":
            h.post("/speech_filter", {"enabled": cmd.arg})
        elif n == "stop":
            h.post("/follow", {"enabled": False, "turn": None})
            self.set_modes(marking=False, meeting=False)
        elif n == "help":
            pass                           # the label (the command list) goes to the page

    def set_modes(self, marking=None, meeting=None):
        if meeting is True and self.meeting is None:
            self.meeting = Meeting(self.a.out_dir, self.a.speaker_sep)
            log.info("meeting started: %s", self.meeting.md_path)
        elif meeting is False and self.meeting is not None:
            self.meeting.close()
            log.info("meeting ended: %s (%d lines)", self.meeting.md_path, self.meeting.lines)
            self.meeting = None
        if marking is not None:
            self.marking = marking
        if meeting is not None:
            self.meeting_on = meeting
        body = {"marking": self.marking, "meeting": self.meeting is not None}
        self.http.post("/modes", body)

    def status(self):
        with self.lock:
            hist = list(self.history)
        files = []
        if os.path.isdir(self.a.out_dir):
            files = sorted((f for f in os.listdir(self.a.out_dir) if f.endswith(".md")), reverse=True)
        return {"marking": self.marking, "meeting": None if self.meeting is None else self.meeting.name,
                "meeting_lines": 0 if self.meeting is None else self.meeting.lines,
                "history": hist, "meetings": files[:50], "help": HELP}


# --------------------------------------------------------------------------- plumbing

def sse_reader(url, handle, stop):
    """Reads a server-sent-events stream, calls handle(json) per event; reconnects."""
    warned = False
    while not stop.is_set():
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                if warned:
                    log.info("%s: connected again", url)
                warned = False
                for line in r:
                    if stop.is_set():
                        return
                    if line.startswith(b"data: "):
                        try:
                            handle(json.loads(line[6:]))
                        except ValueError:
                            pass
                        except Exception:
                            log.exception("event")
        except (urllib.error.URLError, OSError) as e:
            if not warned:
                log.warning("%s not reachable (%s), retrying", url, e)
                warned = True
        stop.wait(2.0)


def add_wake_prompt(http):
    """Adds the wake word to Whisper's expected words, once, if it isn't there yet."""
    try:
        cur = str(http.get("/settings").get("values", {}).get("prompt") or "")
        if "keksimperium" in cur.lower():
            return
        new = (cur.rstrip(" ,") + ", " if cur.strip() else "") + WAKE_PROMPT
        http.post("/settings", {"prompt": new})
        log.info("Whisper expected words now: %r", new)
    except (urllib.error.URLError, OSError, ValueError) as e:
        log.warning("could not add the wake word to Whisper's expected words: %s", e)


PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>KIT2026 voice</title>
<style>body{font:15px system-ui,sans-serif;margin:24px;max-width:860px;background:#111;color:#eee}
h1{font-size:20px}h2{font-size:15px;margin-top:28px;color:#f80}a{color:#fb6}td{padding:3px 10px 3px 0;vertical-align:top}
.bad{color:#f66}small{color:#999}input{font:inherit;width:60%;padding:6px;background:#222;color:#eee;border:1px solid #555}
button{font:inherit;padding:6px 14px;background:#f80;border:0;color:#111;cursor:pointer}</style></head><body>
<h1>KIT2026 voice commands</h1><p id="modes">-</p>
<p><small>Say "Keksimperium" or "Cookie Empire", then: <span id="help"></span></small></p>
<form id="f"><input id="t" placeholder="type a command, e.g. turn left 45"> <button>Run</button></form>
<h2>Heard</h2><table id="hist"></table><h2>Meetings</h2><ul id="mt"></ul>
<script>
const $=id=>document.getElementById(id), esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function load(){const s=await (await fetch('status.json')).json();
 $('modes').textContent=`Marking ${s.marking?'on':'off'} · `+(s.meeting?`meeting running (${s.meeting}, ${s.meeting_lines} lines)`:'no meeting');
 $('help').textContent=s.help;
 $('hist').innerHTML=s.history.map(h=>`<tr><td><small>${new Date(h.t*1000).toLocaleTimeString()}</small></td><td>${esc(h.heard)}</td><td class="${h.ok?'':'bad'}">${esc(h.command)}</td></tr>`).join('')||'<tr><td>nothing yet</td></tr>';
 $('mt').innerHTML=s.meetings.map(m=>`<li><a href="meetings/${encodeURIComponent(m)}">${esc(m)}</a></li>`).join('')||'<li>none yet</li>';}
$('f').onsubmit=async e=>{e.preventDefault(); await fetch('command',{method:'POST',body:JSON.stringify({text:$('t').value})}); $('t').value=''; load();};
load(); setInterval(load,2000);
</script></body></html>"""


def make_handler(voice):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            log.debug("http: " + fmt, *a)

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urllib.request.unquote(self.path.split("?")[0])
            if path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/status.json":
                self._send(200, "application/json", json.dumps(voice.status()).encode())
            elif path.startswith("/meetings/"):
                name = os.path.basename(path)
                full = os.path.join(voice.a.out_dir, name)
                if not re.fullmatch(r"meeting_\d{8}_\d{6}\.(md|jsonl)", name) or not os.path.isfile(full):
                    return self._send(404, "text/plain", b"not found\n")
                with open(full, "rb") as f:
                    body = f.read()
                self._send(200, "text/markdown; charset=utf-8" if name.endswith(".md")
                           else "application/json", body)
            else:
                self._send(404, "text/plain", b"not found\n")

        def do_POST(self):
            if self.path != "/command":
                return self._send(404, "text/plain", b"not found\n")
            try:
                n = int(self.headers.get("Content-Length", 0))
                text = str(json.loads(self.rfile.read(n) or b"{}").get("text", ""))
            except (ValueError, AttributeError) as e:
                return self._send(400, "text/plain", ("%s\n" % html.escape(str(e))).encode())
            cmd = voice.say(text)
            self._send(200, "application/json", json.dumps(
                {"command": None if cmd is None else cmd.label()}).encode())
    return Handler


# --------------------------------------------------------------------------- self-test

def selftest():
    ok = True

    def check(text, want, need_wake=True):
        nonlocal ok
        got, _ = parse(text, need_wake=need_wake)
        good = got == want
        ok &= good
        print("%-52s %s  (got %s)" % (repr(text)[:52], "ok  " if good else "FAIL", got))

    C = Command
    # wake word spellings
    for w in ("Keksimperium", "Keks-Imperium", "Keks Imperium", "Kecks Imperium", "Kexemperium",
              "Cookie Empire", "Cookie-Empire", "Cooky Empire", "Kuki Empire", "Cookie Imperium",
              "Keks im Perium"):
        check("%s, start meeting." % w, C("meeting_start"))
    check("Das Imperium schlägt zurück, start meeting.", None)       # no wake word
    check("Start meeting.", None)
    check("Imperium, start tracking", None)
    # the commands
    check("Keksimperium, Start Tracking!", C("tracking_start"))
    check("Keksimperium startmarking", C("marking_start"))
    check("Keksimperium, Stop.", C("stop"))
    check("Keksimperium, stopp!", C("stop"))
    check("Cookie Empire, no turns.", C("no_turns"))
    check("Keksimperium, nicht mehr drehen.", C("no_turns"))
    check("Keksimperium, turn 30.", C("turn", 30.0))
    check("Keksimperium, turn 30 degrees.", C("turn", 30.0))
    check("Keksimperium, turn -45°", C("turn", -45.0))
    check("Keksimperium, turn left 45.", C("turn", -45.0))
    check("Keksimperium, turn ninety degrees to the left", C("turn", -90.0))
    check("Keksimperium, dreh dich 45 Grad nach links.", C("turn", -45.0))
    check("Keksimperium, dreh dich fünfundvierzig Grad nach rechts", C("turn", 45.0))
    check("Keksimperium, 20 Grad rechts.", C("turn", 20.0))
    check("Keksimperium, turn right.", C("turn", 90.0))
    check("Keksimperium, turn 250.", C("turn", -110.0))
    check("Keksimperium, turn one hundred twenty", C("turn", 120.0))
    check("Keksimperium, turn around.", C("turn", 180.0))
    check("Keksimperium, dreh dich um.", C("turn", 180.0))
    check("Keksimperium, look at me.", C("look_at_me"))
    check("Keksimperium, schau mich an!", C("look_at_me"))
    check("Keksimperium, stop meeting.", C("meeting_stop"))
    check("Keksimperium, Meeting beenden.", C("meeting_stop"))
    check("Keksimperium, starte die Besprechung.", C("meeting_start"))
    check("Keksimperium, stop tracking.", C("tracking_stop"))
    check("Keksimperium, stop marking.", C("marking_stop"))
    check("Keksimperium, Deutsch.", C("language", "de"))
    check("Keksimperium, speak English.", C("language", "en"))
    check("Keksimperium, filter on.", C("filter", True))
    check("Keksimperium, filter aus.", C("filter", False))
    check("Keksimperium, help.", C("help"))
    check("Start the meeting, Cookie Empire.", C("meeting_start"))          # wake word last
    check("Keksimperium, wie geht's?", None)
    check("turn left 30", C("turn", -30.0), need_wake=False)               # typed

    # actions, against a fake camera receiver
    import tempfile

    class FakeHttp:
        def __init__(self):
            self.calls = []

        def post(self, path, body):
            self.calls.append((path, body))
            return {}

        def get(self, path):
            return {"deck": {"session": "1-1", "deg": 0.0}}

    def act(name, want, got):
        nonlocal ok
        good = got == want
        ok &= good
        print("%-52s %s  (got %s)" % (name, "ok  " if good else "FAIL", got))

    with tempfile.TemporaryDirectory() as tmp:
        args = build_parser().parse_args(["--out-dir", tmp])
        fake = FakeHttp()
        tick = iter(range(10 ** 6))
        v = Voice(fake, args, clock=lambda: next(tick) * 0.1)
        ev = lambda text, utt, deg=None, src="tcp:5701": {"type": "final", "text": text, "utt": utt,
                                                         "source": src, "deg": deg, "deg_now": deg}
        posts = lambda: [c for c in fake.calls if "voice" not in c[1]]
        v.on_event(ev("Keksimperium, start tracking.", 1))
        act("start tracking: marking on, follow on", [("/modes", {"marking": True, "meeting": False}),
            ("/follow", {"enabled": True})], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, start tracking.", 1))
        act("same utterance again (revised final): ignored", [], fake.calls)
        v.on_event(ev("Keksimperium, turn left 30.", 2))
        act("turn left 30: follow off, turn -30", [("/follow", {"enabled": False, "turn": -30.0})], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, look at me.", 3, deg=300.0))
        act("look at me from deck 300: turn 30 left", [("/follow", {"enabled": False, "turn": -30.0})],
            posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, start meeting.", 4))
        v.on_event(ev("Hallo zusammen.", 5, deg=200.0))
        v.on_event(ev("Hallo, ich bin Tim.", 6, deg=320.0, src="tcp:5703"))
        v.on_event(ev("Schön, dass ihr da seid.", 7, deg=205.0))
        v.on_event(ev("Keksimperium, stop meeting.", 8))
        md = open(os.path.join(tmp, os.listdir(tmp)[0] if os.listdir(tmp)[0].endswith(".md")
                               else os.listdir(tmp)[1]), encoding="utf-8").read()
        act("meeting: 3 lines, 2 speakers, commands left out",
            (md.count("Person 1"), md.count("Person 2"), "Keksimperium" in md, "2 speakers" in md),
            (2, 1, False, True))
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop.", 9))
        act("stop: follow off and turn cancelled, marking off",
            [("/follow", {"enabled": False, "turn": None}), ("/modes", {"marking": False, "meeting": False})],
            posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop.", 10, src="tcp:5703"))
        act("the same command from the other mic within 3 s: once", [], posts())
    print("self-test", "passed" if ok else "FAILED")
    return ok


# --------------------------------------------------------------------------- main

def build_parser():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--receiver", default="http://127.0.0.1:8080",
                    help="camera receiver (software/comms): Whisper results in, switches out")
    ap.add_argument("--http-port", type=int, default=8083, help="status page; 0 = none")
    ap.add_argument("--out-dir", default=os.path.join(os.path.dirname(here), "meetings"),
                    help="where meeting transcripts go")
    ap.add_argument("--wake-ratio", type=float, default=0.82,
                    help="how close to the wake word Whisper's words must come (0-1)")
    ap.add_argument("--speaker-sep", type=float, default=25.0,
                    help="meeting: voices this many deg apart are different people")
    ap.add_argument("--camera-deg", type=float, default=CAMERA_DECK_DEG,
                    help="deck bearing the camera looks along (look at me)")
    ap.add_argument("--no-prompt", action="store_true",
                    help="don't add the wake word to Whisper's expected words")
    ap.add_argument("--dry-run", action="store_true", help="log the switches, change nothing")
    ap.add_argument("--say", default=None, help="run this one command and exit")
    ap.add_argument("--selftest", action="store_true", help="offline test, no network")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


def main():
    args = build_parser().parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.selftest:
        logging.getLogger().setLevel(logging.WARNING)
        sys.exit(0 if selftest() else 1)
    http = Http(args.receiver, args.dry_run)
    voice = Voice(http, args)
    if args.say is not None:
        sys.exit(0 if voice.say(args.say) is not None else 1)
    if not args.no_prompt and not args.dry_run:
        add_wake_prompt(http)
    stop = threading.Event()
    if args.http_port:
        ThreadingHTTPServer.daemon_threads = True
        srv = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_handler(voice))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log.info("status page on port %d", args.http_port)
    log.info("listening for \"Keksimperium\" / \"Cookie Empire\" in %s/speech?all%s",
             args.receiver, " (dry run)" if args.dry_run else "")
    try:
        sse_reader(args.receiver.rstrip("/") + "/speech?all", voice.on_event, stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        if voice.meeting is not None:
            voice.meeting.close()


if __name__ == "__main__":
    main()
