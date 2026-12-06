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

Wake word: "Keksimperium", "Cookie Empire" or just "Cookie", anywhere in the sentence. Whisper writes it
in many ways ("Keks-Imperium", "Kecks Imperium", "Cookie-Empire", "Kuki Empire"); one to
three words that together come close enough (difflib ratio >= --wake-ratio) count. "Cookie"
alone (SHORT_WAKE spellings, one word, exact, or "Cook me" as Whisper often hears it:
SHORT_WAKE_PAIRS) counts when a command comes with it; without
one the sentence is ordinary talk (in the meeting transcript, no red "?" on the page). On
start the two words are added to the transcriber's "Expected words" (camera page setting
"prompt"), which makes Whisper spell them right; --no-prompt leaves the setting alone.

Commands (English or German, after the wake word, or before it):

  start meeting      / Meeting starten     marking on + meeting transcript on + the deck
                                           turns to whoever speaks (Follow speaker)
  stop meeting       / Meeting beenden     meeting transcript off (the file is kept),
                                           turning off
  start transcript   / Transkript starten  only the transcript: file on, the page shows it;
                     (Mitschrift, Protokoll)  no turning, marking unchanged
  stop transcript    / Transkript beenden  transcript off (the file is kept)
  show transcript    / Transkript ausgeben  the camera page shows links to the last
  (export, zeig, gib ... aus)              transcript (open / download .md / .jsonl); it
                                           does so by itself when a meeting or transcript ends
  start tracking     / verfolgen           turn to whoever speaks + marking on
  follow speaker     / folge dem Sprecher  the same ("stop following the speaker": stop tracking)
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
  watch Anna         / beobachte Anna      keep that person in the picture: the deck turns
  watch person 3     (focus on, keep an    after them whenever they are more than
  watch me / follow me  eye on, follow)    --watch-deadband deg off centre; "watch me",
  folge mir                                "follow me", "watch person" alone: whoever said
                                           it, and it stays on them while others speak
                                           (camera receiver with --people: software/tracking)
  stop watching      / nicht beobachten    watching off, turning to the speaker off (also
  stop following                           ended by: stop, turn, look at me,
                                           tracking, meeting, no turns)
  german / english   / deutsch / englisch  the language Whisper listens for
  filter on / off                          the speech filter (only the speaker's direction)
  assign name Anna   / ich heiße Anna      the person who said it is called Anna from now on
  (also "my name is", "call me", "mein Name ist", "Name zuweisen")   (camera receiver
  I'm Anna / this is Anna / ich bin Anna   with --people: software/tracking)
  (also "I am", "here's", "hier ist": only a capitalized, uncommon name, and only when
  no other command is in the words)
  reset speakers     / Sprecher zurücksetzen  forget only the speakers: names, P1/P2..., who
  (forget everyone, vergiss alle)          said what (POST /people/reset). Following, the
                                           tracking and a meeting go on; the meeting's lines
                                           so far keep their names. "reset" alone: nothing
  zoom in            / reinzoomen          the camera page's digital zoom, one step (1x,
  zoom out           / rauszoomen          1.5x, 2x, 3x) about the middle; "zoom reset" /
                     (vergrößern, verkleinern)  "kein Zoom": 1x (POST /modes {"zoom"})
  up / down / left / right  (hoch, runter,  zoomed in: move the view a third of what is in
  links, rechts, move left, nach oben)     view (POST /modes {"pan"}); at 1x left / right
                                           turn the deck 90 deg, up / down fail
  heatmap out / off  / Heatmap aus         the camera page's sound display off (POST /modes
  heatmap on         / zeig die Heatmap    {"sound": "off" | "heat"}; the page's Band /
                                           Heatmap / Glow / Off picker)
  help               / Hilfe               the camera page lists the commands
  stop               / stopp, halt         turning, following and meeting off; mark speaker
                                           and speech bubbles stay on ("stop marking")

Turning and "look at me" switch following off first, otherwise the follower would turn
straight back to the loudest speaker.

Meeting transcript: while a meeting runs, every final Whisper result (except the commands
themselves) goes to meetings/meeting_<date>_<time>.md (and .jsonl) with the time, a
speaker label and the text. Speakers are told apart by direction: results within
--speaker-sep deg of a known speaker belong to them, others start "Person N". Directions
are kept in the room's frame (the deck's turn from the sound overlay's /sound "deck"), so
labels survive a turn of the deck, as far as the overlay knows the turn.

Status page: http://192.168.55.1:8084/ (commands heard, modes, meetings to download, a box
to type a command). POST /command {"text": "start meeting"} runs one (wake word optional).

What it switches on the camera receiver (software/comms/jetson/camera_receiver.py):
  POST /follow {"enabled": bool}       the page's "Follow speaker" switch
  POST /follow {"turn": deg | null}    a turn by deg; software/servo/follow_speaker.py does it
  POST /modes {"marking", "meeting", "voice"}   the page's "Mark speaker", "Speech bubbles"
                                       and "Transcript" checkboxes, and the last command
  POST /speech_filter, POST /settings  speech filter, Whisper language and prompt
  POST /people/name_speaker {"name", "source", "utt", "deg"}   names the person its speech bubble is on
  GET /people.json, GET /follow.json   watch: where the person is, whether a turn is on
  POST /people/reset                   reset speakers
Only the Python standard library.
"""

import argparse
import difflib
import html
import json
import logging
import math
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
              "cookiempire", "kukiempire", "kukiimperium", "kopeyempire", "copyempire")
WAKE_PROMPT = "Keksimperium, Cookie Empire"
# The short wake word "Cookie": one word, spelled one of these ways (no fuzzy match, it is
# short). Without a command next to it the sentence is ordinary talk ("I like cookies").
# "Cookie, up / down / left / right": move the zoomed view; only these words and fillers
PAN_DIRS = {"up": "up", "hoch": "up", "oben": "up", "rauf": "up", "nachoben": "up",
            "down": "down", "runter": "down", "unten": "down", "nachunten": "down",
            "left": "left", "links": "left", "nachlinks": "left",
            "right": "right", "rechts": "right", "nachrechts": "right"}
PAN_FILLER = {"move", "pan", "go", "nach", "the", "view", "bild", "a", "bit", "little", "bisschen",
              "ein", "more", "weiter", "mehr", "please", "bitte", "zoom", "schieb", "schiebe",
              "verschieb", "verschiebe", "and", "und", "etwas", "noch", "to", "der", "die", "das"}
# "turn all around", "full turn", "dreh dich einmal im Kreis": 360 deg
FULL_TURN = ("allaround", "allthewayaround", "fullturn", "fullcircle", "fullrotation", "imkreis",
             "ganzherum", "einmalherum", "einmalrum", "komplett", "rundherum", "einmalganz")
SHORT_WAKE = ("cookie", "cookies", "cooky", "cookey", "kuki", "kukie", "kookie", "cooki",
              "cookme")
# "Cook me": how Whisper often hears "Cookie"; two words that count as the short wake word
SHORT_WAKE_PAIRS = (("cook", "me"), ("cook", "mi"), ("kook", "me"), ("cook", "mee"))
_SHORT_JOINED = set(SHORT_WAKE) | {"".join(p) for p in SHORT_WAKE_PAIRS}


def short_wake_len(toks, i):
    """How many normalized tokens from toks[i] on make the short wake word: 0, 1 or 2."""
    if toks[i] in SHORT_WAKE:
        return 1
    if i + 1 < len(toks) and (toks[i], toks[i + 1]) in SHORT_WAKE_PAIRS:
        return 2
    return 0


def is_short_wake(words):
    """True when these (original) words are just the short wake word ("Cookie", "Cook me")."""
    return "".join(normalize(" ".join(words)).split()) in _SHORT_JOINED

HELP = ("start meeting · stop meeting · start transcript · start tracking · start marking · "
        "no turns · turn 30 / turn left 45 · turn around · look at me · watch Anna / watch me · "
        "stop watching · assign name Anna · reset speakers · heatmap on / out · zoom in / out · "
        "up / down / left / right (zoomed) · german / english · "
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
    if best is None:
        for i in range(len(tokens)):
            n = short_wake_len(tokens, i)
            if n:
                return (i, i + n)
        return None
    return (best[1], best[2])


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
        if self.name == "assign_name":
            return "name: %s%s" % (self.arg, " (was %s)" % self.was if getattr(self, "was", None) else "")
        if self.name == "turn":
            return "turn %d° %s" % (abs(self.arg), "right" if self.arg >= 0 else "left")
        if self.name == "pan":
            t = getattr(self, "turned", None)
            if t is not None:
                return "turn %d° %s" % (abs(t), "right" if t >= 0 else "left")
            return "view %s%s" % (self.arg, " (edge)" if getattr(self, "edge", False) else "")
        if self.name == "zoom":
            z = getattr(self, "factor", None)
            return {"in": "zoom in", "out": "zoom out"}.get(self.arg, "zoom 1x") +                 ("" if z is None or self.arg == "reset" else " (%gx)" % z)
        if self.name == "sound":
            return "heatmap off" if self.arg == "off" else "heatmap on"
        if self.name == "reset_speakers":
            forgot = getattr(self, "forgot", None)
            return "reset speakers" + ("" if forgot is None else " (forgot %d)" % len(forgot))
        if self.name == "watch":
            who = getattr(self, "who", None)
            return "watch %s" % (who or self.arg or "me")
        return {"meeting_start": "start meeting", "meeting_stop": "stop meeting",
                "transcript_start": "start transcript", "transcript_stop": "stop transcript",
                "transcript_show": "show transcript",
                "watch_stop": "stop watching", "tracking_start": "start tracking", "tracking_stop": "stop tracking",
                "marking_start": "start marking", "marking_stop": "stop marking",
                "no_turns": "no turns", "look_at_me": "look at me", "stop": "stop",
                "language": "language %s" % self.arg, "filter": "speech filter %s"
                % ("on" if self.arg else "off"), "help": HELP}.get(self.name, self.name)


STOP_WORDS = {"stop", "stopp", "stoppe", "stoppen", "end", "ende", "beende", "beenden",
              "halt", "anhalten", "aus", "ausschalten", "off", "cancel", "abbrechen",
              "schluss", "finish", "quit", "pause"}
# Words Whisper writes for a command word it misheard ("start trekking" = "start tracking"):
# one word for another, before parse_command looks at them. Compounds and the mode words
# (meeting, transcript, tracking, marking, heatmap) have their near misses in the lists below.
SOUND_ALIKE = {
    # stop
    "stob": "stop", "stops": "stop", "stopped": "stop", "stopping": "stop", "stup": "stop",
    "stahp": "stop", "shtop": "stop", "stoppt": "stop", "stopf": "stop",
    # turn / dreh
    "tern": "turn", "terns": "turns", "torn": "turn", "turm": "turn", "tirn": "turn",
    "tourn": "turn", "turned": "turn", "dre": "dreh", "drey": "dreh", "dray": "dreh",
    "trey": "dreh", "dreht": "dreh",
    "decrees": "degrees", "degreese": "degrees", "digrees": "degrees", "degris": "degrees",
    # zoom
    "zoo": "zoom", "zoon": "zoom", "soom": "zoom", "zooms": "zoom", "suum": "zoom",
    # help
    "hilf": "hilfe", "helb": "help", "halp": "help", "helps": "help", "hilfee": "hilfe",
    # language
    "dutch": "deutsch", "deutch": "deutsch", "deutsh": "deutsch", "doitsch": "deutsch",
    "doich": "deutsch", "deutschen": "deutsch", "inglish": "english", "inglisch": "english",
    "anglish": "english", "englisch": "english", "englis": "english",
    # filter
    "filta": "filter", "filder": "filter", "philter": "filter", "filtre": "filter",
    "fielter": "filter", "filtern": "filter",
    # speakers
    "speeker": "speaker", "speekers": "speakers", "spieker": "speaker", "spiker": "speaker",
    "spreacher": "sprecher", "sprecha": "sprecher",
    # look at me
    "luke": "look", "lock": "look", "lok": "look", "luk": "look", "mee": "me", "mi": "me",
    "ad": "at", "add": "at", "schaue": "schau", "schao": "schau",
}
# near misses of the mode words, looked for anywhere in the joined words (so "Start-Trekking"
# and "starttrekking" count). Not "mating" ("estimating"), not "making", not "submitting".
MEETING_WORDS = ("meeting", "besprechung", "sitzung", "recording", "aufnahme", "aufzeichnung",
                 "meetin", "meating", "meeding", "mieting", "meeten", "meetting", "miting")
TRANSCRIPT_WORDS = ("transcript", "transkript", "transcription", "protokoll", "mitschrift",
                    "transcr", "transkr", "transscr", "transgript", "protocol", "protokol",
                    "mitschrieb", "mittschrift")
TRACKING_WORDS = ("tracking", "tracken", "verfolg", "trackin", "trekk", "treking", "treck",
                  "traking", "tracing", "trucking", "trakking", "traccing", "trekin",
                  "verfolk", "ferfolg")
MARKING_WORDS = ("marking", "markier", "markieren", "markin", "marketing", "parkin", "barkin",
                 "marchin", "marcking", "markir", "markeer", "markking", "markiern")
NO_WORDS = {"no", "kein", "keine", "nicht", "dont", "don", "do not", "nie"}
# "heatmap" as Whisper may write it (normalized, no spaces): "Heatmap", "Heat-Map", "Hitmap"
SHOW_WORDS = ("show", "zeig", "ausgeb", "ausgabe", "export", "download", "print", "druck", "gib",
              "open", "oeffne", "send", "schick")
HEATMAP_WORDS = ("heatmap", "heatmep", "hitmap", "heetmap", "heatmaps", "waermebild",
                 "headmap", "heatnap", "hetmap", "hitmep", "heedmap", "heatmab", "hedmap",
                 "heatmop", "hitnap", "eatmap")
# commands that end "watch Anna" (they turn the deck themselves, or stop turning)
WATCH_ENDS = {"stop", "watch_stop", "turn", "look_at_me", "no_turns", "tracking_start",
              "tracking_stop", "meeting_start", "meeting_stop"}


def has(tokens, *words):
    return any(w in tokens for w in words)


def parse_command(text):
    """The command in a (normalized) piece of text after or before the wake word, or None."""
    tokens = [SOUND_ALIKE.get(t, t) for t in text.split()]   # "tern 30" = "turn 30"
    if not tokens:
        return None
    text = " ".join(tokens)
    flat = "".join(tokens)                   # compounds: "startmarking", "meetingstarten"
    stop = bool(STOP_WORDS & set(tokens)) or flat.startswith(("stop", "beende"))
    neg = bool(NO_WORDS & set(tokens))
    meeting = any(w in flat for w in MEETING_WORDS)
    transcript = any(w in flat for w in TRANSCRIPT_WORDS)
    tracking = any(w in flat for w in TRACKING_WORDS)
    marking = any(w in flat for w in MARKING_WORDS)
    turnw = any(t.startswith(("turn", "dreh", "rotat", "schwenk")) for t in tokens)

    if any(t.startswith(("reset", "zuruecksetz", "ruecksetz", "vergiss", "forget")) for t in tokens) \
            and any(w in flat for w in ("speaker", "sprecher", "people", "person", "leute", "names",
                                        "namen", "everyone", "everybody", "alle")):
        return Command("reset_speakers")             # only with "speakers" (or the like)
    if any(w in flat for w in HEATMAP_WORDS):
        off = stop or neg or has(tokens, "out", "weg", "hide", "verstecke", "verstecken", "ausblenden")
        return Command("sound", "off" if off else "heat")
    dirs = {PAN_DIRS[t] for t in tokens if t in PAN_DIRS}
    if len(dirs) == 1 and not turnw and find_number(tokens) is None \
            and all(t in PAN_DIRS or t in PAN_FILLER for t in tokens):
        return Command("pan", dirs.pop())     # "Cookie, left": the zoomed view (at 1x: turn)
    if any("zoom" in t for t in tokens) or any(t.startswith(("vergroesser", "verkleiner")) for t in tokens):
        if stop or neg or has(tokens, "reset", "normal", "zurueck", "zuruecksetzen"):
            return Command("zoom", "reset")                 # "zoom aus", "kein Zoom": back to 1x
        if has(tokens, "out", "raus", "heraus", "back") or "rauszoom" in flat or "herauszoom" in flat                 or any(t.startswith("verkleiner") for t in tokens):
            return Command("zoom", "out")
        return Command("zoom", "in")
    if (meeting or transcript) and any(t.startswith(SHOW_WORDS) for t in tokens):
        return Command("transcript_show")                   # "Transkript ausgeben"
    if meeting:
        return Command("meeting_stop" if stop else "meeting_start")
    if transcript:
        return Command("transcript_stop" if stop or neg else "transcript_start")
    if tracking:
        return Command("tracking_stop" if stop or neg else "tracking_start")
    if marking:
        return Command("marking_stop" if stop or neg else "marking_start")
    if (turnw or has(tokens, "turns", "turning", "drehung", "drehungen")) and (neg or stop):
        return Command("no_turns")
    if has(tokens, "turning", "drehen") and has(tokens, "start", "starte", "starten", "begin"):
        return Command("tracking_start")                     # "start turning"
    spin = any(t.startswith(("spin", "pirouette")) for t in tokens)
    if spin or (turnw and any(w in flat for w in FULL_TURN)):
        return Command("turn", 360.0)                # "turn all around", "dreh dich einmal im Kreis"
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
        if abs(deg) >= 355:                        # "turn 360": all the way round (up to twice)
            deg = math.copysign(min(abs(deg), 720.0), deg)
        else:
            deg = wrap180(deg) if abs(deg) > 180 else deg   # else the short way (250 = 110 left)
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


# "assign name Anna", "my name is Anna", "ich heiße Anna", ...: the name stays as Whisper
# wrote it (umlauts, capitals), so this works on the original text, not normalize()'s.
# Whisper hears "assign name" as "a sign name", "sign name", "assigned name", "assign a name".
NAME_RE = re.compile(
    r"(?:\b(?:a\s*)?(?:as)?(?:sign(?:ed|ing|s)?)(?:\s+(?:the|a|my))?\s*[,.]?\s+name|"
    r"\bas+ign?\s*name|\bset(?:\s+my)?\s+name|\bname\s+assign|\bmy\s+name\s+is|\bmy\s+name'?s|"
    r"\bcall\s+me|\bi\s+am\s+called|\bich\s+hei(?:ß|ss)e|\bmein\s+name\s+ist|\bnenn\s+mich|"
    r"\bname\s+zuweisen|\bweise?\s+(?:den\s+)?namen?\s+zu|\bnamen?\s+zuordnen)"
    r"\s*[:,.]?\s+([^\W\d_][\w'\-]*)([.,!?;:]?)(?:\s+([^\W\d_][\w'\-]*))?", re.I)
# Weaker forms, which ordinary talk uses too: "Cookie, I'm Hannes", "this is Anna", "ich bin
# Tim". Only a capitalized word that isn't a common one counts as the name ("I'm sorry", "ich
# bin fertig", "I'm German": no), and only when the words give no other command.
NAME_WEAK_RE = re.compile(
    r"(?:\bi\s*['’]\s*m|\bi\s+am|\bthis\s+is|\bhere\s+is|\bhere\s*['’]\s*s|"
    r"\bich\s+bin|\bhier\s+ist|\bhier\s+spricht)"
    r"\s*[:,.]?\s+([^\W\d_][\w'\-]*)([.,!?;:]?)(?:\s+([^\W\d_][\w'\-]*))?", re.I)
NAME_WEAK_STOP = {
    "sorry", "back", "here", "ready", "done", "fine", "good", "okay", "ok", "not", "so", "just",
    "english", "englisch", "german", "deutsch", "swiss", "schweizer", "student",
    "studentin", "meeting", "tracking", "cookie", "hier", "da", "wieder", "fertig", "zurueck",
    "zurück", "bereit", "dran", "doch", "jetzt", "auch", "noch", "nicht", "kein", "keine",
    "also", "really", "very", "still", "going", "the", "a", "an", "me", "him", "her",
    "start", "stop", "zoom", "turn", "help", "hilfe"}
NAME_FILLER = {"please", "bitte", "now", "jetzt", "and", "und", "the", "der", "die", "das"}
# words Whisper often puts right after the name: never a second name word
NAME_STOP = NAME_FILLER | {
    "hello", "hi", "hey", "yeah", "yes", "no", "ok", "okay", "thanks", "thank", "so", "is",
    "it", "it's", "i", "this", "that", "hallo", "ja", "nein", "danke", "also", "kann", "ist",
    "das", "es", "ich", "wir", "so", "mal", "jetzt", "gut"}
NAME_PRONOUNS = {"you", "me", "i", "him", "her", "them", "it", "your", "my", "we", "us",
                 "du", "dich", "dir", "mich", "mir", "ich", "er", "sie", "es", "wir", "uns"}


def parse_name(text, min_ratio=0.82, weak=False):
    """The name in "assign name Anna" (and the other forms), or None. One word, or two
    when the second is capitalized and not a common word ("Anna Lena", not "Hannes Hello");
    the wake word and fillers ("bitte", "please") are left out. weak: the NAME_WEAK_RE forms
    ("I'm Anna", "ich bin Tim") instead, which need a capitalized, uncommon name."""
    m = (NAME_WEAK_RE if weak else NAME_RE).search(text)
    if not m:
        return None
    if weak and (not m.group(1)[0].isupper() or m.group(1).lower() in NAME_WEAK_STOP):
        return None

    def bad(w):
        return w.lower() in NAME_FILLER or find_wake(normalize(w).split(), min_ratio) is not None

    first, punct, second = m.group(1), m.group(2), m.group(3)
    if bad(first) or first.lower() in NAME_PRONOUNS | NAME_STOP:   # "...my name, you can..."
        return None
    words = [first if not first.islower() else first.capitalize()]
    if second and not punct and second[0].isupper() and second.lower() not in NAME_STOP \
            and not bad(second):
        words.append(second)
    return " ".join(words)


# "watch Anna", "watch person 3", "watch me", "beobachte Anna", "stop watching": keep one
# person in the picture. Works on the original text (the name as Whisper wrote it).
WATCH_RE = re.compile(
    r"\b(?:watch(?:ing)?|wa(?:tsch|sch|sh)|wotch|beobacht\w*|beobach|beowacht\w*|"
    r"f[oa]c?[ck]us(?:\s+on)?|fokussier\w*|keep\s+an\s+eye\s+on)\b"
    r"(\s+(?:the\s+|die\s+|den\s+|der\s+)?person\b)?\s*[:,.]?\s*(.*)", re.I | re.S)
# "follow me", "folge mir", "follow Anna": the same, it stays on that person (not on whoever
# speaks; that is "start tracking"). Needs a target: "follow the speaker" is not a watch.
FOLLOW_RE = re.compile(
    r"\b(?:f[oa]llow(?:s|ing)?|follo|folge?|folgt|volge?)\b"
    r"(\s+(?:the\s+|die\s+|den\s+|der\s+)?person\b)?\s*[:,.]?\s*(.*)", re.I | re.S)
# "follow speaker", "follow the speaker", "folge dem Sprecher": start tracking (whoever speaks)
FOLLOW_SPEAKER = ("speaker", "sprecher", "redner", "whoever", "werspricht", "wergeradespricht")
WATCH_ME = {"me", "mich", "mir", "myself", "us", "uns"}
WATCH_SKIP = {"a", "an", "ein", "eine", "einen", "this", "that", "diese", "diesen", "person"}


def parse_watch(text, min_ratio=0.82):
    """Command("watch", name, "P3" or None = whoever said it), Command("watch_stop") or None."""
    m, follow = WATCH_RE.search(text), False
    if not m:
        m, follow = FOLLOW_RE.search(text), True
    if not m:
        return None
    stopped = bool((STOP_WORDS | NO_WORDS) & set(normalize(text).split()))
    if follow and any(w in normalize(m.group(2)).replace(" ", "") for w in FOLLOW_SPEAKER):
        return Command("tracking_stop" if stopped else "tracking_start")   # "follow speaker"
    if stopped:
        return Command("watch_stop")
    rest = normalize(m.group(2)).split()
    if rest and (m.group(1) or rest[0].isdigit()):          # "watch person 3", "watch 3"
        num = find_number(rest[:2])
        if num is not None and num == int(num) and 0 < num < 1000:
            return Command("watch", "P%d" % num)
    words, me = [], False
    for w in re.findall(r"[^\W\d_][\w'\-]*", m.group(2)):
        lw = w.lower()
        if not words and lw in WATCH_SKIP:
            continue
        me = lw in WATCH_ME
        if me or lw in NAME_FILLER or find_wake(normalize(w).split(), min_ratio) is not None:
            break
        words.append(w if not w.islower() else w.capitalize())
        if len(words) == 2:
            break
    if follow and not words and not me and not m.group(1):
        return None                        # "follow the speaker", "folgen": not one person
    return Command("watch", " ".join(words) or None)


WAKE_AFTER, WAKE_BEFORE = 8, 5         # words looked at after / before the wake word
SENT_END = (".", "!", "?")


def find_wakes(words, min_ratio=0.82):
    """[(first, end)] word index ranges of every wake word in the (original) words, in order.
    Words are normalized one by one, so a range maps back onto the text as Whisper wrote it."""
    toks, owner = [], []
    for i, w in enumerate(words):
        for t in normalize(w).split():
            toks.append(t)
            owner.append(i)
    cands = []
    for n in (1, 2, 3):
        for i in range(len(toks) - n + 1):
            joined = "".join(toks[i:i + n])
            if not 8 <= len(joined) <= 18:
                continue
            r = max(difflib.SequenceMatcher(None, joined, w).ratio() for w in WAKE_FORMS)
            if r >= min_ratio:
                cands.append((r, owner[i], owner[i + n - 1] + 1))
    for i in range(len(toks)):             # "Cookie": below every long match, so "Cookie Empire" wins
        n = short_wake_len(toks, i)
        if n:
            cands.append((min_ratio - 0.01, owner[i], owner[i + n - 1] + 1))
    picked = []
    for r, a, b in sorted(cands, reverse=True):
        if all(b <= pa or a >= pb for pa, pb in picked):
            picked.append((a, b))
    return sorted(picked)


def wake_windows(words, a, b):
    """(after, before) text next to the wake word at words[a:b]: up to WAKE_AFTER words
    after it, ending with the first sentence, and up to WAKE_BEFORE words before it, from the
    last sentence end on. Talk further away is not a command ("...no, he's tracking us")."""
    after = []
    for w in words[b:b + WAKE_AFTER]:
        after.append(w)
        if w.endswith(SENT_END) and normalize(w):
            break
    before = []
    for w in reversed(words[max(0, a - WAKE_BEFORE):a]):
        if w.endswith(SENT_END):
            break
        before.insert(0, w)
    return " ".join(after), " ".join(before)


def parse_piece(text, min_ratio=0.82):
    """The command in one piece of text (no wake word needed), or None."""
    name = parse_name(text, min_ratio)
    if name:
        return Command("assign_name", name)
    cmd = parse_watch(text, min_ratio) or parse_command(normalize(text))
    if cmd is None:
        name = parse_name(text, min_ratio, weak=True)
        if name:
            return Command("assign_name", name)
    return cmd


def parse(text, min_ratio=0.82, need_wake=True):
    """(Command or None, wake word found) for one Whisper text. With a wake word only the
    words right next to it count; with several, the last one that gives a command wins."""
    words = text.split()
    wakes = find_wakes(words, min_ratio)
    if not wakes:
        return (None if need_wake else parse_piece(text, min_ratio)), False
    for a, b in reversed(wakes):
        after, before = wake_windows(words, a, b)
        cmd = parse_piece(after, min_ratio) if after else None
        if cmd is None and before:
            cmd = parse_piece(before, min_ratio)
        if cmd is not None:
            return cmd, True
    if all(is_short_wake(words[a:b]) for a, b in wakes):
        return None, False                 # only "cookie" and no command: ordinary talk
    return None, True


def commands_in(text, min_ratio=0.82):
    """[(Command, trailing)] for every wake word in text with a command next to it, in order.
    Each wake word only looks up to the next one (and before itself only when the one before
    gave nothing), so "Cookie zoom in, Cookie up" is two commands. trailing: fewer than two
    words follow the command at the end of the text: in a partial result the speaker may not
    have finished it yet ("Cookie, stop" ... "meeting", "turn left 3" ... "0")."""
    words = text.split()
    wakes = find_wakes(words, min_ratio)
    out, prev_end, prev_cmd = [], 0, None
    for i, (a, b) in enumerate(wakes):
        nxt = wakes[i + 1][0] if i + 1 < len(wakes) else len(words)
        after, before = wake_windows(words[:nxt], a, b)
        if before and prev_cmd is not None:
            before = ""
        elif before:
            before = " ".join(before.split()[-(a - prev_end):]) if a > prev_end else ""
        cmd = parse_piece(after, min_ratio) if after else None
        if cmd is None and before:
            cmd = parse_piece(before, min_ratio)
        trailing = False
        if cmd is not None and after and nxt == len(words):
            aw = after.split()                 # the shortest start of the window that gives it
            k = next((k for k in range(1, len(aw) + 1)
                      if parse_piece(" ".join(aw[:k]), min_ratio) == cmd), len(aw))
            trailing = b + len(aw) == len(words) and len(aw) - k < 2   # < 2 words follow it
        if cmd is not None:
            out.append((cmd, trailing))
        prev_end, prev_cmd = b, cmd
    return out


START_WORDS = {"start", "starte", "starten", "startet", "begin", "beginne", "beginnen", "los",
               "on", "an", "ein", "einschalten", "activate", "aktiviere", "aktivieren"}
FOLLOW_WORDS = {"follow", "follows", "folge", "folg", "folgt"}
MODE_CMDS = {"meeting_start", "meeting_stop", "transcript_start", "transcript_stop",
             "tracking_start", "tracking_stop", "marking_start", "marking_stop"}
SETTLED_CMDS = {"transcript_show", "no_turns", "look_at_me", "watch_stop", "help",
                "reset_speakers", "language"}


def settled(cmd, tail):
    """True when cmd, the last words of a partial result (tail: the words after the wake
    word), can't turn into another command with more words, so it may run at once:
    "start meeting", "look at me", "zoom out". Not "Cookie, Meeting" (... "beenden"),
    "stop" (... "meeting"), "turn left 3" (... "0"), a name (... a second name word)."""
    toks = set(SOUND_ALIKE.get(t, t) for t in normalize(tail).split())
    flat = "".join(normalize(tail).split())
    if cmd.name in SETTLED_CMDS:
        return True
    if cmd.name in MODE_CMDS:         # a verb said, the German one comes last: "Meeting beenden"
        return bool(toks & (START_WORDS | STOP_WORDS | NO_WORDS | FOLLOW_WORDS))
    if cmd.name == "sound":
        return bool(toks & {"on", "an", "ein", "show", "zeig", "zeige", "off", "aus", "out",
                            "weg", "hide", "verstecke", "verstecken", "ausblenden"})
    if cmd.name == "zoom":
        return bool(toks & {"in", "rein", "herein", "out", "raus", "heraus", "back", "reset",
                            "normal", "zurueck", "aus", "kein"}) \
            or any(w in flat for w in ("reinzoom", "rauszoom", "vergroesser", "verkleiner"))
    if cmd.name == "filter":
        return True                   # "filter on" / "filter off": both words said already
    if cmd.name == "watch" and cmd.arg is None:
        return bool(toks & WATCH_ME)  # "follow me", not "watch person" (... "3")
    return False


def mentions_wake(text, min_ratio=0.82):
    """True when the line speaks to the deck: a wake word anywhere, or the short "Cookie"
    among its first two words ("Cookie, mach ..."). Such lines never go into the meeting
    transcript, even when no command came of them; "I like cookies" stays."""
    words = text.split()
    return any(not is_short_wake(words[a:b]) or a < 2
               for a, b in find_wakes(words, min_ratio))


def wake_tail(text, min_ratio=0.82, max_words=3):
    """The few words after the last wake word when Whisper cut the sentence there
    ("Cookie Empire, start." + next final "tracking"), else None."""
    words = text.split()
    wakes = find_wakes(words, min_ratio)
    if not wakes:
        return None
    rest = words[wakes[-1][1]:]
    if len(rest) > max_words:
        return None
    return " ".join(rest).rstrip(".!?, ")


CROSS_TAIL = 12        # words at the end of the utterance before that are looked at
CROSS_HEAD = 4         # words at the start of the next one (its first sentence, at most)
CROSS_GAP_S = 3.0      # at most this much silence between the two


def across(prev, text, min_ratio=0.82, prev_spent=False):
    """[(Command, after, complete)] for phrases that run over the end of one utterance into the next,
    which Whisper wrote as two: the wake word at the end of one and the command at the start
    of the next ("... Cookie." + "Start meeting."), the command cut ("Cookie Empire, start." +
    "tracking", "Cookie, turn." + "left 45"), the wake word cut ("Cookie" + "Empire, start
    meeting"), or the command first ("Start the meeting." + "Cookie."). Only commands neither
    utterance gives alone. after: the words after the wake word (for settled()); complete:
    at least two more words of the next utterance follow the command, or the command is all
    in the utterance before, so a partial result of the next one may run it at once.

    The next utterance counts with its first CROSS_HEAD words, up to its first sentence end,
    so talk further on is no command ("Cookie Empire, hello." + "Nice weather today, we should
    stop soon."). A wake word in the utterance before that already gave a command there gives
    none here ("Cookie, turn left." + "45": the turn ran already). With the wake word in the
    next utterance, the command before it only counts when the wake word is one of its first
    two words with at most one word after it ("start meeting" + "Cookie, what do you think":
    no), and not when the utterance before gave a command already (prev_spent: the "left 45"
    of "Cookie, turn." + "left 45" isn't also the command of a "Cookie, hello." after it)."""
    pw, nw = prev.split()[-CROSS_TAIL:], text.split()
    if not pw or not nw:
        return []
    head = []
    for w in nw[:CROSS_HEAD]:
        head.append(w)
        if w.endswith(SENT_END) and normalize(w):
            break
    n = len(pw)
    # the end of an utterance isn't the end of a sentence here, though Whisper puts a "." there
    joined = pw[:-1] + [pw[-1].rstrip(".!?")] + head
    if not normalize(joined[n - 1]):
        joined[n - 1] = pw[-1]
    wakes = find_wakes(joined, min_ratio)
    out = []
    for i, (a, b) in enumerate(wakes):
        nxt = wakes[i + 1][0] if i + 1 < len(wakes) else len(joined)
        after, before = wake_windows(joined[:nxt], a, b)
        cmd, complete = None, False
        if b <= n:                                   # the wake word ends the utterance before
            if b + len(after.split()) <= n:          # its command ends there: nothing new
                continue
            pa, pb = wake_windows(pw, a, b)          # the utterance before, alone
            if (pa and parse_piece(pa, min_ratio)) or (pb and parse_piece(pb, min_ratio)):
                continue
            cmd = parse_piece(after, min_ratio) if after else None
        elif a < n:                                  # the wake word cut in two
            cmd = (parse_piece(after, min_ratio) if after else None) \
                or (parse_piece(before, min_ratio) if before else None)
        else:                                        # the wake word starts the next utterance
            na, _ = wake_windows(nw, a - n, b - n)
            if prev_spent or a - n > 1 or len(normalize(na).split()) > 1 or not before \
                    or a - len(before.split()) >= n or (na and parse_piece(na, min_ratio)):
                continue
            cmd, complete = parse_piece(before, min_ratio), True
        if cmd is None:
            continue
        if not complete:                             # the fewest words of the next one it needs
            aw = after.split()
            used = next((j for j in range(1, len(head) + 1)
                         if parse_piece(" ".join(aw[:max(0, n + j - b)]), min_ratio) == cmd),
                        len(head))
            complete = len(nw) - used >= 2
        out.append((cmd, after, complete))
    return out


# --------------------------------------------------------------------------- meeting log

LAPTOP_SOURCE = "tcp:5700"


class Meeting:
    """One meeting transcript: Markdown for people, JSON lines for programs.

    Who said each line comes from one place, the camera receiver's people service
    (software/tracking, `--people`): it gives every Whisper sentence to the person who said
    it (P1, P2, ... or the name they were given). A voice it has heard but never seen gets
    "Voice 1", "Voice 2", ... for its track. Only while the people service can't be reached
    are lines told apart here, by the direction of the voice ("Person N", within sep_deg).

    Lines are held until the people service has judged them (at most hold_s), then written
    in order. At the end both files are written again with the names known then, so a name
    given later ("assign name Anna") and a voice seen later count for earlier lines too."""

    def __init__(self, out_dir, sep_deg=25.0, clock=time.time, hold_s=3.0):
        os.makedirs(out_dir, exist_ok=True)
        self.t0 = clock()
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(self.t0))
        self.name = "meeting_%s" % stamp
        self.md_path = os.path.join(out_dir, self.name + ".md")
        self.jsonl_path = os.path.join(out_dir, self.name + ".jsonl")
        self.sep, self.clock, self.hold_s = sep_deg, clock, hold_s
        self.speakers = []                 # [room bearing, n]: running mean per speaker (fallback)
        self.lines = 0
        self.rows = []                     # every line, for the rewrite at the end
        self.written = 0                   # rows[:written] are in the files
        self.voices = {}                   # heard-only track id -> "Voice N"
        self.people_ok = None              # could the people service be reached last time?
        with open(self.md_path, "w", encoding="utf-8") as f:
            f.write("# Meeting %s\n\n" % time.strftime("%Y-%m-%d %H:%M", time.localtime(self.t0)))
            f.write(self.HEAD)

    HEAD = ("Speakers: the people the camera's people tracking gave each line to (P1, P2, ... or "
            "their names); \"Voice N\" for a voice it heard but has not seen; \"Person N\" only "
            "where people tracking was off, told apart by the direction of the voice.\n\n")

    def speaker(self, room_deg):
        """Fallback without the people service: the speaker by the direction of the voice."""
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

    def voice(self, track):
        if track not in self.voices:
            self.voices[track] = "Voice %d" % (len(self.voices) + 1)
        return self.voices[track]

    def add(self, text, room_deg=None, source=None, t=None, utt=None):
        """A line, held until settle() writes it."""
        t = self.clock() if t is None else t
        self.rows.append({"t": t, "added": self.clock(), "room_deg": room_deg, "source": source,
                          "utt": utt, "text": text.strip(), "pid": None, "label": None,
                          "track": None, "judged": False, "fixed": None, "who": None})
        self.lines += 1

    def learn(self, conv):
        """conv: the people service's lines (/conversation.json: source, utt, pid, label,
        track), or None when it couldn't be reached."""
        self.people_ok = conv is not None
        if not conv:
            return
        by = {(x.get("source"), x.get("utt")): x for x in conv}
        for r in self.rows:
            x = by.get((r["source"], r["utt"]))
            if x is None:
                continue
            wt = x.get("wall_time")        # utt numbers start again when the transcriber restarts
            if isinstance(wt, (int, float)) and abs(wt - r["t"]) > 20.0:
                continue
            r["judged"] = True
            if x.get("track") is not None:
                r["track"] = x["track"]
            if x.get("pid") is not None:
                r["pid"], r["label"] = x["pid"], x.get("label")

    def freeze(self, names):
        """Before "reset speakers": the lines so far keep the names they have now (the people
        service starts its ids again at P1, which must not rename them)."""
        self.settle(force=True)
        for r in self.rows:
            if r["fixed"] is None and r["source"] != LAPTOP_SOURCE:
                r["fixed"] = (names.get(r["pid"]) if r["pid"] is not None else None)                     or r["label"] or r["who"]
        self.voices = {}                   # its track ids start again too

    def label(self, r):
        if r["fixed"]:
            return r["fixed"]
        if r["source"] == LAPTOP_SOURCE:
            return "Laptop mic"
        if r["pid"] is not None:
            return r["label"] or "P%s" % r["pid"]
        if r["track"] is not None:
            return self.voice(r["track"])
        if self.people_ok:
            return "?"                     # the people service had nobody near that voice
        return self.speaker(r["room_deg"])

    def settle(self, force=False):
        """Writes the lines that are ready, in order: judged by the people service, or held
        hold_s, or the people service can't be reached. Returns how many it wrote. (A voice
        judged as heard-only that turns out to be someone is renamed by close().)"""
        now, n = self.clock(), 0
        while self.written < len(self.rows):
            r = self.rows[self.written]
            ready = (force or r["judged"] or r["source"] == LAPTOP_SOURCE
                     or self.people_ok is False or now - r["added"] >= self.hold_s)
            if not ready:
                break
            r["who"] = self.label(r)
            self._append(r)
            self.written += 1
            n += 1
        return n

    def _append(self, r):
        clock_s = time.strftime("%H:%M:%S", time.localtime(r["t"]))
        where = "" if r["room_deg"] is None else " (%.0f°)" % (r["room_deg"] % 360.0)
        with open(self.md_path, "a", encoding="utf-8") as f:
            f.write("**[%s] %s%s:** %s\n\n" % (clock_s, r["who"], where, r["text"]))
        with open(self.jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(r["t"], 3), "speaker": r["who"], "pid": r["pid"],
                                "room_deg": None if r["room_deg"] is None else round(r["room_deg"] % 360.0, 1),
                                "source": r["source"], "text": r["text"]}, ensure_ascii=False) + "\n")

    def close(self, names=None):
        """Writes both files again with the names known now (names: pid -> label now), and
        the summary at the end."""
        names = names or {}
        self.settle(force=True)
        dur = self.clock() - self.t0
        who_all = set()
        with open(self.md_path, "w", encoding="utf-8") as md, \
                open(self.jsonl_path, "w", encoding="utf-8") as js:
            md.write("# Meeting %s\n\n" % time.strftime("%Y-%m-%d %H:%M", time.localtime(self.t0)))
            md.write(self.HEAD)
            for r in self.rows:
                if r["fixed"] is None and r["pid"] is not None:
                    r["who"] = names.get(r["pid"]) or self.label(r)
                elif r["fixed"] is None and r["source"] != LAPTOP_SOURCE and r["track"] is not None:
                    r["who"] = self.label(r)
                else:
                    r["who"] = r["fixed"] or r["who"]
                who_all.add(r["who"])
                clock_s = time.strftime("%H:%M:%S", time.localtime(r["t"]))
                where = "" if r["room_deg"] is None else " (%.0f°)" % (r["room_deg"] % 360.0)
                md.write("**[%s] %s%s:** %s\n\n" % (clock_s, r["who"], where, r["text"]))
                js.write(json.dumps({"t": round(r["t"], 3), "speaker": r["who"], "pid": r["pid"],
                                     "track": r["track"],
                                     "room_deg": None if r["room_deg"] is None else round(r["room_deg"] % 360.0, 1),
                                     "source": r["source"], "text": r["text"]}, ensure_ascii=False) + "\n")
            who_all.discard("?")
            md.write("---\nEnded %s, %d min, %d contributions, %d speakers%s.\n"
                     % (time.strftime("%H:%M", time.localtime(self.clock())), round(dur / 60),
                        self.lines, len(who_all), ": " + ", ".join(sorted(who_all)) if who_all else ""))


# --------------------------------------------------------------------------- actions

class Http:
    """POST/GET JSON to the camera receiver."""

    def __init__(self, base, dry_run=False):
        self.base, self.dry = base.rstrip("/"), dry_run

    def post(self, path, body, timeout=3):
        if self.dry:
            log.info("dry run: POST %s %s", path, json.dumps(body))
            return {}
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=3) as r:
            return json.loads(r.read() or b"{}")


class Voice:
    """Turns Whisper results into commands and commands into switches on the camera receiver."""

    def __init__(self, http, args, clock=time.time, people_http=None):
        self.http, self.a, self.clock = http, args, clock
        self.phttp = people_http or http   # the people service (camera_receiver --people, :8083)
        self.mlock = threading.RLock()     # the meeting: Whisper's thread and the sync loop
        self.marking = self.meeting_on = False
        self.meeting = None
        self.done = {}                 # (source, utt) -> handled, so revised finals don't repeat
        self.recent = deque(maxlen=10)  # (t, command, source) to drop the same command from two mics
        self.history = deque(maxlen=50)  # what the status page lists
        self.deck = {"session": None, "deg": 0.0, "offset": 0.0}
        self.watch = None              # {"pid", "label", "t_turn", "lost"}: "watch Anna"
        self.last_meeting = None       # name of the last meeting/transcript that ended
        self.last_final = {}           # source -> {"text", "key", "t_end", "t"}: for across()
        self.fired = {}                # (source, utt) -> {(name, arg)}: commands run from it already
        self.trail = {}                # (source, utt) -> (name, arg) last partial ended with
        self.lock = threading.Lock()

    # input
    def fire_new(self, key, cmds, text, ev):
        """Runs the commands not run from this utterance yet (one each per utterance)."""
        done = self.fired.setdefault(key, set())
        while len(self.fired) > 200:
            del self.fired[next(iter(self.fired))]
        n = 0
        for cmd in cmds:
            ck = (cmd.name, cmd.arg)
            if ck in done:
                continue
            done.add(ck)
            self.handle(cmd, text, ev)
            n += 1
        return n

    def on_partial(self, ev, text, key):
        """A command as soon as Whisper's partial result has it, not only after the speaker's
        pause: at once when more words follow it or when more words can't change it ("start
        meeting", "follow me", settled()); else, as the partial's last words, only when the
        partial before ended with it too (about 1 s later), so a half-said one ("Cookie, stop"
        of "stop meeting", "turn left 3" of "30") doesn't run."""
        found = commands_in(text, self.a.wake_ratio)
        ready = [c for c, trailing in found if not trailing]
        last = next(((c.name, c.arg) for c, trailing in found if trailing), None)
        tail = wake_tail(text, self.a.wake_ratio, WAKE_AFTER) or ""
        if last is not None and (self.trail.get(key) == last
                                 or all(settled(c, tail) for c, trailing in found if trailing)):
            ready += [c for c, trailing in found if trailing]
        self.trail[key] = last
        while len(self.trail) > 200:
            del self.trail[next(iter(self.trail))]
        if ready and self.fire_new(key, ready, text, ev):
            log.info("from a partial: %r", text)

    def on_across(self, ev, text, key, final):
        """Commands in a phrase over the end of the utterance before (same source) and the
        start of this one (across()). From a partial only when the command is complete or
        settled(); from the final all. True when one ran from this utterance's first words."""
        last = self.last_final.get(ev.get("source"))
        if not last or last["key"] == key:
            return False
        if ev.get("t_start_ns") is not None and last["t_end"] is not None:
            if (ev["t_start_ns"] - last["t_end"]) / 1e9 > CROSS_GAP_S:   # silence between them
                return False
        elif self.clock() - last["t"] > 6.0:         # no speech times: when the results came
            return False
        found = across(last["text"], text, self.a.wake_ratio, bool(self.fired.get(last["key"])))
        ready = [c for c, after, complete in found if final or complete or settled(c, after)]
        if ready and self.fire_new(key, ready, "%s | %s" % (last["text"], text), ev):
            log.info("across two utterances: %r | %r", last["text"], text)
        return bool(found)

    def on_event(self, ev):
        if ev.get("retracted"):
            return
        text = (ev.get("text") or "").strip()
        if not text:
            return
        key = (ev.get("source"), ev.get("utt"))
        if ev.get("type") == "partial":
            if self.a.partial_commands and key not in self.done:
                self.on_partial(ev, text, key)
                self.on_across(ev, text, key, final=False)
            return
        if ev.get("type") != "final":
            return
        cmd, wake = parse(text, self.a.wake_ratio)
        crossed = key not in self.done and self.on_across(ev, text, key, final=True)
        last = self.last_final.get(ev.get("source"))
        if last is None or not isinstance(ev.get("utt"), int) or not isinstance(last["key"][1], int) \
                or ev["utt"] >= last["key"][1]:      # not a late revision of an older one
            self.last_final[ev.get("source")] = {"text": text, "key": key, "t": self.clock(),
                                                 "t_end": ev.get("t_end_ns")}
        if wake:
            if key in self.done:
                return
            self.done[key] = True
            if len(self.done) > 500:
                for k in list(self.done)[:250]:
                    del self.done[k]
            found = [c for c, _ in commands_in(text, self.a.wake_ratio)] or ([cmd] if cmd else [])
            if self.fire_new(key, found, text, ev) == 0 and not self.fired.get(key):
                self.handle(None, text, ev)     # a wake word but no command: "?" on the page
        elif self.meeting is not None and key not in self.done:
            if ev.get("revised"):          # a crosstalk fix of a line already written: skip
                return
            if crossed and len(text.split()) <= CROSS_HEAD:   # "tracking.": the rest of a command
                self.done[key] = True
                return
            self.done[key] = True
            if mentions_wake(text, self.a.wake_ratio):     # spoke to the deck, no command came of it
                log.info("meeting: left out (wake word, no command): %s", text)
                return
            deg = ev.get("deg_now", ev.get("deg"))
            room = None if deg is None else self.to_room(float(deg))
            with self.mlock:
                if self.meeting is not None:
                    self.meeting.add(text, room, ev.get("source"), utt=ev.get("utt"))
            log.info("meeting: %s", text)
            self.meeting_sync()            # written once the people service has judged it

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
        src = ev.get("source")             # from the same mic it is said again on purpose ("up", "up")
        if cmd is not None and any(c == cmd and now - t < 3.0 and s != src for t, c, s in self.recent):
            log.info("same command again within 3 s (another mic): %s", cmd.label())
            return None
        ok, err = cmd is not None, None
        if ok:
            self.recent.append((now, cmd, src))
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
        if n in WATCH_ENDS and self.watch is not None:
            log.info("watching %s off (%s)", self.watch["label"], cmd.label())
            self.watch = None
            h.post("/modes", {"watch": None})          # their bubble takes everyone's words again
        if n in ("meeting_start", "tracking_start", "marking_start"):
            self.set_modes(marking=True, meeting=True if n == "meeting_start" else None)
            if n in ("tracking_start", "meeting_start"):
                h.post("/follow", {"enabled": True})
        elif n == "meeting_stop":
            h.post("/follow", {"enabled": False, "turn": None})
            self.set_modes(meeting=False)
        elif n == "tracking_stop":
            h.post("/follow", {"enabled": False, "turn": None})
            self.set_modes(marking=False)
        elif n == "marking_stop":
            self.set_modes(marking=False)
        elif n == "transcript_start":
            self.set_modes(meeting=True)
        elif n == "transcript_stop":
            self.set_modes(meeting=False)
        elif n == "transcript_show":
            name = self.newest_meeting()
            if name is None:
                raise ValueError("no transcript yet")
            h.post("/modes", {"transcript": self.meeting_info(name)})
        elif n == "watch":
            pid, label = self.watch_target(cmd.arg, ev)
            h.post("/follow", {"enabled": False})       # the follower would turn to the speaker
            self.watch = {"pid": pid, "label": label, "t_turn": None, "lost": False}
            h.post("/modes", {"watch": {"pid": pid, "label": label}})   # bubble: only their words
            cmd.who = label
            log.info("watching %s (person %s)", label, pid)
        elif n == "watch_stop":            # "stop following": the deck stops turning after anyone
            h.post("/follow", {"enabled": False, "turn": None})
        elif n == "reset_speakers":        # only who is who: following and the meeting go on
            if self.meeting is not None:   # the lines so far keep the names they had
                try:
                    names = self.meeting_sync(names=True)
                except (urllib.error.URLError, OSError, ValueError):
                    names = {}
                with self.mlock:
                    if self.meeting is not None:
                        self.meeting.freeze(names)
            if self.watch is not None:     # the same person gets a new id: found by their track
                self.watch["remap"] = True
            try:
                cmd.forgot = h.post("/people/reset", {}).get("forgot", [])
            except urllib.error.HTTPError as e:
                if e.code != 404 or self.meeting is None:
                    raise ValueError("could not reset: %s" % ("no people tracking (camera receiver "
                                     "without --people)" if e.code == 404 else e))
        elif n == "sound":
            h.post("/modes", {"sound": cmd.arg})      # the camera page's sound display
        elif n == "zoom":                  # the camera page's digital zoom: 1, 1.5, 2, 3
            cmd.factor = h.post("/modes", {"zoom": 1 if cmd.arg == "reset" else cmd.arg}).get("zoom")
        elif n == "no_turns":
            h.post("/follow", {"enabled": False, "turn": None})
        elif n == "turn":
            h.post("/follow", {"enabled": False, "turn": cmd.arg})
        elif n == "pan":                   # zoomed in: move the view; at 1x left / right turn
            z = float(h.get("/modes.json").get("zoom") or 1.0)
            if z > 1.0:
                r = h.post("/modes", {"pan": cmd.arg})
                cmd.edge = bool(r.get("pan_at_edge"))
            elif cmd.arg in ("left", "right"):
                if self.watch is not None:     # a turn ends watching, as "turn left" does
                    log.info("watching %s off (%s)", self.watch["label"], cmd.label())
                    self.watch = None
                    h.post("/modes", {"watch": None})
                cmd.turned = -90.0 if cmd.arg == "left" else 90.0
                h.post("/follow", {"enabled": False, "turn": cmd.turned})
            else:
                raise ValueError("not zoomed in (say \"zoom in\" first)")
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
        elif n == "stop":                  # mark speaker and speech bubbles stay as they are
            h.post("/follow", {"enabled": False, "turn": None})
            self.set_modes(meeting=False)
        elif n == "assign_name":
            body = {"name": cmd.arg, "source": ev.get("source"), "utt": ev.get("utt"),
                    "deg": ev.get("deg_now", ev.get("deg"))}
            try:
                # names the person the sentence's speech bubble is on; the service waits up to
                # 2 s for the sentence to reach it, so give it more than that
                r = h.post("/people/name_speaker", body, timeout=6)
            except urllib.error.HTTPError as e:
                try:
                    why = json.loads(e.read() or b"{}").get("how") or str(e)
                except ValueError:
                    why = str(e)
                raise ValueError("could not name the speaker: %s" % why)
            cmd.was = r.get("was")
        elif n == "help":
            pass                           # the label (the command list) goes to the page

    # "watch Anna": keep one person in the picture
    def people(self):
        try:
            return self.http.get("/people.json")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise ValueError("no people tracking (camera receiver without --people)")
            raise

    def watch_target(self, name, ev, wait=3.0):
        """(pid, label) of the person to watch: by name ("Anna", "P3"), or None = whoever said
        the command (the person the people service gave that sentence to; else the person
        nearest the voice's direction, within 25 deg). Waits up to `wait` s for the sentence."""
        t_end = time.monotonic() + wait
        while True:
            snap = self.people()
            ppl = [p for p in snap.get("people") or [] if p.get("pid") is not None]
            if name is not None:
                m = re.fullmatch(r"[Pp](\d+)", name)
                for p in ppl:
                    if (m and p["pid"] == int(m.group(1))) or str(p.get("label") or "").casefold() == name.casefold():
                        return p["pid"], p.get("label") or name
                close = [(difflib.SequenceMatcher(None, str(p.get("label") or "").lower(), name.lower()).ratio(), p)
                         for p in ppl]
                close = [c for c in close if c[0] >= 0.75]
                if close:
                    p = max(close, key=lambda c: c[0])[1]
                    return p["pid"], p.get("label") or name
                known = sorted({str(p.get("label")) for p in ppl})
                raise ValueError("nobody called %s (known: %s)" % (name, ", ".join(known) or "nobody"))
            for x in snap.get("said") or []:
                if x.get("source") == ev.get("source") and x.get("utt") == ev.get("utt") \
                        and x.get("pid") is not None:
                    return x["pid"], x.get("label") or "P%s" % x["pid"]
            deg = ev.get("deg_now", ev.get("deg"))
            if deg is not None and (ev.get("source") is None or time.monotonic() >= t_end):
                best = min(((abs(wrap180(float(p["deck_deg"]) - float(deg))), p) for p in ppl
                            if p.get("deck_deg") is not None), key=lambda c: c[0], default=None)
                if best is not None and best[0] <= 25.0:
                    return best[1]["pid"], best[1].get("label") or "P%s" % best[1]["pid"]
            if time.monotonic() >= t_end or (ev.get("source") is None and deg is None):
                raise ValueError("don't know who said it (not seen by the camera yet?)")
            time.sleep(0.2)

    def watch_step(self):
        """One look at the watched person: turn the deck after them if they are more than
        --watch-deadband deg off the camera's centre, no turn is on the way, and the last
        turn is --watch-gap s ago. Returns the turn asked for (deg, + = right) or None."""
        w = self.watch
        if w is None:
            return None
        snap = self.people()
        people = snap.get("people") or []
        if w.get("remap"):                 # after "reset speakers": the same track, a new id
            p = next((p for p in people if p.get("id") == w.get("track")), None) \
                if w.get("track") is not None else None
            if p is not None and p.get("pid") is None:
                return None                # not bound to a new id yet
            w["remap"] = False
            if p is not None:
                w["pid"] = p["pid"]
                self.http.post("/modes", {"watch": {"pid": p["pid"], "label": p.get("label") or w["label"]}})
                log.info("watching: after the reset %s is %s", w["label"], p.get("label"))
        p = next((p for p in people if p.get("pid") == w["pid"]), None)
        if p is not None:
            w["track"] = p.get("id")
        if p is None or p.get("deck_deg") is None or (p.get("sigma") or 0) > 30:
            if not w["lost"]:
                log.info("watching %s: not tracked right now", w["label"])
            w["lost"] = True
            return None
        if w["lost"]:
            log.info("watching %s: back (%s)", w["label"], p.get("kind"))
        w["lost"] = False
        w["label"] = p.get("label") or w["label"]
        off = round(wrap180(self.a.camera_deg - float(p["deck_deg"])), 1)    # + = right
        now = self.clock()
        if abs(off) < self.a.watch_deadband:
            return None
        if w["t_turn"] is not None and now - w["t_turn"] < self.a.watch_gap:
            return None
        fol = self.http.get("/follow.json")
        if fol.get("enabled"):
            # "Turn to the speaker" was switched on (the page, "start following") while
            # watching: that ends watching. Before 2026-12-06 the next watch turn switched
            # it off again, about a second after it was switched on.
            log.info("watching %s off (turn to the speaker switched on)", w["label"])
            self.watch = None
            self.http.post("/modes", {"watch": None})
            return None
        if fol.get("turning_by_request"):
            return None
        self.http.post("/follow", {"enabled": False, "turn": off})
        w["t_turn"] = now
        log.info("watching %s: turn %+.0f deg", w["label"], off)
        return off

    def watch_loop(self, stop, period=0.4):
        warned, n = False, 0
        while not stop.wait(period):
            n += 1
            self.meeting_sync()            # who said the meeting's lines; write the ready ones
            try:
                self.watch_step()
                warned = False
            except (urllib.error.URLError, OSError, ValueError) as e:
                if not warned:
                    log.warning("watch / meeting names: %s", e)
                warned = True

    def conversation(self):
        """The people service's lines (who said what: source, utt, pid, label, track), or
        None when it can't be reached (receiver without --people, or restarting)."""
        try:
            got = self.phttp.get("/conversation.json")
        except (urllib.error.URLError, OSError, ValueError):
            return None
        return got if isinstance(got, list) else None

    def meeting_sync(self, names=False):
        """The meeting learns who the people service gave its lines to (its last 100) and
        writes the lines that are ready. names: also returns {pid: label now} of everyone it
        knows (from /people.json; raises when that can't be reached)."""
        if self.meeting is None:
            return {}
        conv = self.conversation()
        with self.mlock:
            m = self.meeting
            if m is None:
                return {}
            try:
                m.learn(conv)
                m.settle()
            except OSError as e:
                log.warning("meeting: can't write the transcript: %s", e)
        if not names:
            return {}
        snap = self.people()
        names = {i["pid"]: i.get("label") for i in snap.get("identities") or [] if i.get("pid") is not None}
        for p in snap.get("people") or []:
            if p.get("pid") is not None and p.get("label"):
                names.setdefault(p["pid"], p["label"])
        return names

    def set_modes(self, marking=None, meeting=None):
        if meeting is True and self.meeting is None:
            self.meeting = Meeting(self.a.out_dir, self.a.speaker_sep)
            log.info("meeting started: %s", self.meeting.md_path)
        ended = None
        if meeting is False and self.meeting is not None:
            try:
                names = self.meeting_sync(names=True)
            except (urllib.error.URLError, OSError, ValueError) as e:
                names = {}
                log.info("meeting: no names from the people service (%s)", e)
            with self.mlock:
                self.meeting.close(names)
            log.info("meeting ended: %s (%d lines)", self.meeting.md_path, self.meeting.lines)
            ended, self.last_meeting = self.meeting.name, self.meeting.name
            self.meeting = None
        if marking is not None:
            self.marking = marking
        if meeting is not None:
            self.meeting_on = meeting
        body = {"marking": self.marking, "meeting": self.meeting is not None}
        if ended is not None:              # the camera page offers the transcript
            body["transcript"] = self.meeting_info(ended)
        self.http.post("/modes", body)

    def meeting_info(self, name):
        """{"name", "lines", "speakers"} of a transcript in --out-dir (from its .jsonl)."""
        lines, who = 0, set()
        try:
            with open(os.path.join(self.a.out_dir, name + ".jsonl"), encoding="utf-8") as f:
                for row in f:
                    try:
                        who.add(json.loads(row).get("speaker"))
                        lines += 1
                    except ValueError:
                        pass
        except OSError:
            pass
        who.discard(None)
        who.discard("?")
        return {"name": name, "lines": lines, "speakers": len(who)}

    def newest_meeting(self):
        """The running meeting, else the last one ended, else the newest file, or None."""
        if self.meeting is not None:
            return self.meeting.name
        if self.last_meeting:
            return self.last_meeting
        if os.path.isdir(self.a.out_dir):
            names = sorted(f[:-3] for f in os.listdir(self.a.out_dir)
                           if re.fullmatch(r"meeting_\d{8}_\d{6}\.md", f))
            if names:
                return names[-1]
        return None

    def status(self):
        with self.lock:
            hist = list(self.history)
        files = []
        if os.path.isdir(self.a.out_dir):
            files = sorted((f for f in os.listdir(self.a.out_dir) if f.endswith(".md")), reverse=True)
        w = self.watch
        return {"marking": self.marking, "meeting": None if self.meeting is None else self.meeting.name,
                "watching": None if w is None else w["label"],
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

        def _send(self, code, ctype, body, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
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
                extra = {}
                if "download=1" in self.path:      # the camera page's "Download" link
                    extra["Content-Disposition"] = 'attachment; filename="%s"' % name
                # .md as text/plain: browsers show it ("Open") instead of downloading it
                self._send(200, "text/plain; charset=utf-8" if name.endswith(".md")
                           else "application/json; charset=utf-8", body, extra)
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
    check("Keksimperium, assign name Hannes.", C("assign_name", "Hannes"))
    check("Cookie Assigname Hannes", C("assign_name", "Hannes"))
    check("Keksimperium, assign the name hannes", C("assign_name", "Hannes"))
    check("Cookie Empire, my name is Anna Lena.", C("assign_name", "Anna Lena"))
    check("Keksimperium, ich heiße Jürgen.", C("assign_name", "Jürgen"))
    check("Keksimperium, mein Name ist Tim, bitte.", C("assign_name", "Tim"))
    check("Keksimperium, Name zuweisen: Kai", C("assign_name", "Kai"))
    check("Call me Kai, Keksimperium.", C("assign_name", "Kai"))
    check("Call me Kai Keksimperium", C("assign_name", "Kai"))
    # what Whisper really wrote on 2026-12-06 for "assign name Hannes"
    check("Yeah, that's problems like... oh yeah, Cookie Empire, sign name Hannes.",
          C("assign_name", "Hannes"))
    check("The speaker... wait give me a second... yeah, it should... Cookie Empire, sign name, "
          "Hannes", C("assign_name", "Hannes"))
    check("Cookie Empire, start meeting, ah yeah Assigned name, Hannes Hello",
          C("assign_name", "Hannes"))
    check("Cookie Empire, a sign name Hannes Yeah, it's", C("assign_name", "Hannes"))
    check("Keksimperium, assign a name Tim", C("assign_name", "Tim"))
    check("Keksimperium, design name Tim", None)
    check("Why is it not working? Cookie Empire, a sign", None)
    # only the words next to the wake word count (2026-12-06: talk switched tracking off)
    check("Cook Empire your name and so I'm called you now No you're called Right now he's "
          "tracking us", None)
    check("Okay, now it registered you as person too And it also assigned my name, you can also "
          "now say like Cookie Empire assign name and then your name or my name is, yeah, "
          "Cookie Empire", None)
    check("this year. Cook Empire. Okay. So I'm Cookie Empire, sign name, Hannes.",
          C("assign_name", "Hannes"))
    check("start tracking. Cookie Empire start tracking.", C("tracking_start"))
    check("Cookie Empire, stop. Ich habe den Reset nicht eingefüllt.", C("stop"))
    check("We are not tracking anything. Keksimperium, start meeting.", C("meeting_start"))
    check("Kopey Empire, start tracking", C("tracking_start"))
    check("Cookie Empire, start turning", C("tracking_start"))
    check("Cookie Empire follows speaker", C("tracking_start"))
    check("Cookie Empire, start recording", C("meeting_start"))
    check("Cookie Empire, stop recording", C("meeting_stop"))
    check("My name is Hannes.", None)                                       # no wake word
    check("assign name Tim", C("assign_name", "Tim"), need_wake=False)       # typed
    check("Keksimperium, wie geht's?", None)
    check("turn left 30", C("turn", -30.0), need_wake=False)               # typed
    check("Keksimperium, start transcript.", C("transcript_start"))
    check("Keksimperium, Transkript starten.", C("transcript_start"))
    check("Keksimperium, starte die Mitschrift.", C("transcript_start"))
    check("Keksimperium, stop transcript.", C("transcript_stop"))
    check("Keksimperium, Protokoll beenden.", C("transcript_stop"))
    check("Keksimperium, watch Anna.", C("watch", "Anna"))
    check("Keksimperium, watch person anna", C("watch", "Anna"))
    check("Keksimperium, watch the person Anna Lena, please", C("watch", "Anna Lena"))
    check("Keksimperium, beobachte Jürgen!", C("watch", "Jürgen"))
    check("Keksimperium, keep an eye on Tim.", C("watch", "Tim"))
    check("Watch Kai, Keksimperium.", C("watch", "Kai"))
    check("Keksimperium, watch person 3.", C("watch", "P3"))
    check("Keksimperium, watch person three", C("watch", "P3"))
    check("Keksimperium, watch P2", C("watch", "P2"))
    check("Keksimperium, watch me.", C("watch", None))
    check("Keksimperium, beobachte mich.", C("watch", None))
    check("Keksimperium, watch person.", C("watch", None))
    check("Keksimperium, stop watching.", C("watch_stop"))
    check("Keksimperium, nicht mehr beobachten.", C("watch_stop"))
    check("Keksimperium, follow me.", C("watch", None))                    # stays on that person
    check("Keksimperium, folge mir!", C("watch", None))
    check("Follow me, Cookie Empire.", C("watch", None))
    check("Keksimperium, follow Anna.", C("watch", "Anna"))
    check("Keksimperium, follow person 2", C("watch", "P2"))
    check("Keksimperium, stop following.", C("watch_stop"))
    check("Keksimperium, folge mir nicht mehr.", C("watch_stop"))
    check("Keksimperium, follow the speaker.", C("tracking_start"))
    check("Keksimperium, follow speaker", C("tracking_start"))
    check("Keksimperium, folge dem Sprecher.", C("tracking_start"))
    check("Keksimperium, follow whoever speaks", C("tracking_start"))
    check("Keksimperium, stop following the speaker.", C("tracking_stop"))
    check("Keksimperium, follow.", None)
    check("Keksimperium, verfolgen.", C("tracking_start"))                 # whoever speaks
    check("watch Anna", C("watch", "Anna"), need_wake=False)               # typed
    check("Keksimperium, reset speakers.", C("reset_speakers"))
    check("Keksimperium, reset the speaker list", C("reset_speakers"))
    check("Keksimperium, Sprecher zurücksetzen.", C("reset_speakers"))
    check("Keksimperium, vergiss alle!", C("reset_speakers"))
    check("Cookie Empire, forget everyone.", C("reset_speakers"))
    check("Keksimperium, reset.", None)                                     # only "reset speakers"
    check("Cookie reset!", None)
    check("Cookie, reset speakers!", C("reset_speakers"))
    check("Cookie, zoom reset.", C("zoom", "reset"))                          # still the zoom
    check("Keksimperium, forget it.", None)
    check("Keksimperium, show transcript.", C("transcript_show"))
    check("Keksimperium, Transkript ausgeben.", C("transcript_show"))
    check("Keksimperium, gib das Protokoll aus.", C("transcript_show"))
    check("Keksimperium, export the meeting transcript", C("transcript_show"))
    check("Keksimperium, zeig die Mitschrift.", C("transcript_show"))
    check("Cookie up.", C("pan", "up"))                                     # the zoomed view
    check("Cookie, down!", C("pan", "down"))
    check("Cookie, nach links.", C("pan", "left"))
    check("Cookie, move right a bit", C("pan", "right"))
    check("Cookie, weiter nach oben.", C("pan", "up"))
    check("Keksimperium, rechts.", C("pan", "right"))                       # at 1x: turn 90
    check("Cookie, turn left.", C("turn", -90.0))                           # still the deck
    check("Cookie, turn 360 degrees.", C("turn", 360.0))                     # once round
    check("Cookie, turn 360 left", C("turn", -360.0))
    check("Cookie, dreh dich dreihundertsechzig Grad", C("turn", 360.0))
    check("Cookie, turn all around.", C("turn", 360.0))
    check("Cookie, full turn!", C("turn", 360.0))
    check("Cookie, dreh dich einmal im Kreis.", C("turn", 360.0))
    check("Cookie, spin around", C("turn", 360.0))
    check("Cookie, turn 720", C("turn", 720.0))
    check("Cookie, turn around.", C("turn", 180.0))                         # still half
    check("Cookie, 20 Grad rechts.", C("turn", 20.0))
    check("Cookie, start meeting.", C("meeting_start"))                    # short wake word
    check("Cookie zoom in", C("zoom", "in"))
    check("Kuki, follow me!", C("watch", None))
    check("Cookies, stop.", C("stop"))
    check("Turn left 30, cookie.", C("turn", -30.0))
    check("Cookie Empire, stop tracking.", C("tracking_stop"))              # the long one still
    check("I really like cookies.", None)                                   # talk, not a command
    check("Cookie, wie geht's?", None)
    check("Keksimperium, zoom in.", C("zoom", "in"))
    check("Keksimperium, zoom out!", C("zoom", "out"))
    check("Keksimperium, reinzoomen.", C("zoom", "in"))
    check("Keksimperium, rauszoomen.", C("zoom", "out"))
    check("Keksimperium, zoom rein", C("zoom", "in"))
    check("Keksimperium, Bild vergrößern.", C("zoom", "in"))
    check("Keksimperium, verkleinern", C("zoom", "out"))
    check("Keksimperium, zoom reset.", C("zoom", "reset"))
    check("Keksimperium, kein Zoom.", C("zoom", "reset"))
    check("Keksimperium, heatmap out.", C("sound", "off"))
    check("Keksimperium, Heatmap off!", C("sound", "off"))
    check("Keksimperium, heat map aus.", C("sound", "off"))
    check("Keksimperium, turn the heatmap off.", C("sound", "off"))
    check("Keksimperium, hide the heatmap", C("sound", "off"))
    check("Keksimperium, heatmap on.", C("sound", "heat"))
    check("Keksimperium, zeig die Heatmap.", C("sound", "heat"))
    check("Keksimperium, Heat-Map an.", C("sound", "heat"))
    # near misses Whisper writes for the command words
    check("Cookie, stop trekking Er muss noch nachdenken", C("tracking_stop"))   # 2026-12-06
    check("Cookie, start trekking", C("tracking_start"))
    check("Cookie, Start-Trekking!", C("tracking_start"))
    check("Cookie, start tracing", C("tracking_start"))
    check("Cookie, start trucking.", C("tracking_start"))
    check("Cookie, start marketing", C("marking_start"))
    check("Cookie, stop parking.", C("marking_stop"))
    check("Cookie, start meating", C("meeting_start"))
    check("Cookie, stop the meetin'", C("meeting_stop"))
    check("Cookie, start trans script", C("transcript_start"))
    check("Cookie, start transcribing", C("transcript_start"))
    check("Cookie, stop the protocol", C("transcript_stop"))
    check("Cookie, tern 30", C("turn", 30.0))
    check("Cookie, torn left 45", C("turn", -45.0))
    check("Cookie, turn 30 decrees", C("turn", 30.0))
    check("Cookie, dre dich um", C("turn", 180.0))
    check("Cookie, no terns", C("no_turns"))
    check("Cookie, luke at me", C("look_at_me"))
    check("Cookie, look add me", C("look_at_me"))
    check("Cookie, look at mi", C("look_at_me"))
    check("Cookie, zoo in", C("zoom", "in"))
    check("Cookie, zoon out", C("zoom", "out"))
    check("Cookie, head map off", C("sound", "off"))
    check("Cookie, stob", C("stop"))
    check("Cookie, Dutch", C("language", "de"))
    check("Cookie, inglish", C("language", "en"))
    check("Cookie, philter on", C("filter", True))
    check("Cookie, reset speekers", C("reset_speakers"))
    check("Cookie, hilf mir", C("help"))
    check("Cookie, wash Anna", C("watch", "Anna"))
    check("Cookie, fokus on Tim", C("watch", "Tim"))
    check("Cookie, fallow me", C("watch", None))
    # but not ordinary words that only contain one
    check("Cookie, we are estimating the cost", None)
    check("Cookie, I am submitting it", None)
    # "Cookie, I'm Hannes" and the other weak name forms: a capitalized, uncommon name only
    check("Cookie, I'm Hannes.", C("assign_name", "Hannes"))
    check("Cookie, I’m Anna Lena", C("assign_name", "Anna Lena"))
    check("Cookie I am Tim", C("assign_name", "Tim"))
    check("Cookie, this is Hannes speaking.", C("assign_name", "Hannes"))
    check("Cookie, here's Kai.", C("assign_name", "Kai"))
    check("Cookie, ich bin Jürgen.", C("assign_name", "Jürgen"))
    check("Cookie, hier ist Tim.", C("assign_name", "Tim"))
    check("I'm Hannes, Cookie.", C("assign_name", "Hannes"))                   # wake word last
    check("Cookie, I'm sorry.", None)
    check("Cookie, I'm Sorry.", None)
    check("Cookie, ich bin fertig.", None)
    check("Cookie, I'm Swiss.", None)
    check("Cookie, I'm the one who talks", None)
    check("I'm Hannes.", None)                                                  # no wake word
    check("Cookie, I'm back, start meeting.", C("meeting_start"))              # the command wins
    # "Cook me": how Whisper hears "Cookie"
    check("Cook me, start meeting.", C("meeting_start"))
    check("Cook me zoom in", C("zoom", "in"))
    check("Cookme, stop.", C("stop"))
    check("Cook-me, follow me", C("watch", None))
    check("Turn left 30, cook me.", C("turn", -30.0))
    check("Cook me, I'm Hannes.", C("assign_name", "Hannes"))
    check("Can you cook me some pasta tonight?", None)                         # ordinary talk
    check("I like to cook meat.", None)

    # phrases over the end of one utterance and the start of the next
    def xcheck(prev, text, want, complete=None, spent=False):
        nonlocal ok
        found = across(prev, text, prev_spent=spent)
        got = [c for c, _, _ in found]
        good = got == want and (complete is None or [x for _, _, x in found] == complete)
        ok &= good
        print("%-52s %s  (got %s)" % (repr(prev + " | " + text)[:52], "ok  " if good else "FAIL",
                                       [(c, x) for c, _, x in found]))

    xcheck("So now we try it. Cookie.", "Start meeting.", [C("meeting_start")])
    xcheck("So now we try it, Cookie Empire", "start tracking", [C("tracking_start")])
    xcheck("Cookie Empire, start.", "Tracking.", [C("tracking_start")])
    xcheck("Why isn't he listening? Cookie Empire, turn.", "left 45", [C("turn", -45.0)])
    xcheck("Okay, Cookie", "Empire, start meeting.", [C("meeting_start")])
    xcheck("Keks", "imperium, zoom in", [C("zoom", "in")])
    xcheck("Start the meeting.", "Cookie.", [C("meeting_start")])
    xcheck("Cookie,", "my name is Hannes.", [C("assign_name", "Hannes")])
    xcheck("Cookie,", "follow me", [C("watch", None)])
    xcheck("Cookie,", "start trekking and then we talk about the budget", [C("tracking_start")], [True])
    xcheck("Cookie,", "start trekking", [C("tracking_start")], [False])   # a partial: settled() decides
    xcheck("Cookie, turn left.", "45", [])                   # the turn ran already
    xcheck("Cookie, stop", "meeting", [])                    # "stop" ran already
    xcheck("Cookie Empire, hello.", "Nice weather today, we should stop soon.", [])
    xcheck("We should start the meeting soon.", "Cookie, what do you think?", [])
    xcheck("Start meeting.", "Cookie, stop.", [])            # the wake word has its own command
    xcheck("left 45", "Cookie Empire, hello.", [], spent=True)
    xcheck("Cookie Empire, start meeting.", "Tracking is fun", [])   # the meeting ran already
    xcheck("I like it.", "It works.", [])
    xcheck("Cookie, start meeting", "Cookie, zoom in", [])   # each one alone gives its own

    # actions, against a fake camera receiver
    import tempfile

    class FakeHttp:
        def __init__(self):
            self.calls = []

        def post(self, path, body, timeout=3):
            self.calls.append((path, body))
            return {}

        people = {"people": [], "said": []}
        follow = {}

        modes = {}

        def get(self, path):
            if path == "/modes.json":
                return self.modes
            if path == "/people.json":
                return self.people
            if path == "/conversation.json":    # the people service's lines; none = it is off
                return self.people.get("said") or None
            if path == "/follow.json":
                return self.follow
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
        act("start meeting: marking and meeting on, follow on", [("/modes", {"marking": True, "meeting": True}),
            ("/follow", {"enabled": True})], posts())
        v.on_event(ev("Hallo zusammen.", 5, deg=200.0))
        v.on_event(ev("Hallo, ich bin Tim.", 6, deg=320.0, src="tcp:5703"))
        v.on_event(ev("Schön, dass ihr da seid.", 7, deg=205.0))
        v.on_event(ev("Cookie, mach mal das Fenster zu.", 71, deg=205.0))   # no command: left out
        v.on_event(ev("Cookie Assignim Hannes", 72, deg=205.0))             # misheard command: left out
        v.on_event(ev("Ich mag Cookies sehr.", 73, deg=200.0))             # ordinary talk: kept
        fake.calls.clear()
        mname = v.meeting.name
        v.on_event(ev("Keksimperium, stop meeting.", 8))
        act("stop meeting: follow off, meeting off, the transcript offered", [("/follow", {"enabled": False, "turn": None}),
            ("/modes", {"marking": True, "meeting": False,
                        "transcript": {"name": mname, "lines": 4, "speakers": 2}})], posts())
        md = open(os.path.join(tmp, os.listdir(tmp)[0] if os.listdir(tmp)[0].endswith(".md")
                               else os.listdir(tmp)[1]), encoding="utf-8").read()
        act("meeting: 4 lines, 2 speakers, commands and wake words left out",
            (md.count("Person 1 ("), md.count("Person 2 ("), "Keksimperium" in md, "Cookie," in md,
             "Assignim" in md, "Ich mag Cookies" in md, "2 speakers" in md),
            (3, 1, False, False, False, True, True))
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop.", 9))
        act("stop: follow off and turn cancelled, marking stays on",
            [("/follow", {"enabled": False, "turn": None}), ("/modes", {"marking": True, "meeting": False})],
            posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop.", 10, src="tcp:5703"))
        act("the same command from the other mic within 3 s: once", [], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, assign name Hannes.", 11, deg=280.0))
        act("assign name: names the person the speech bubble is on", [("/people/name_speaker",
            {"name": "Hannes", "source": "tcp:5701", "utt": 11, "deg": 280.0})], posts())
        fake.calls.clear()
        v.on_event(ev("Why isn't he listening? Cookie Empire, turn.", 101))
        v.on_event(ev("left 45", 102))
        act("'Cookie Empire, turn.' + 'left 45': joined", True,
            ("/follow", {"enabled": False, "turn": -45.0}) in posts())
        fake.calls.clear()
        v.on_event(ev("Cookie Empire, hello.", 103))
        v.on_event(ev("Nice weather today, we should stop soon.", 104))
        act("a cut-off wake word + normal talk: nothing", [], [c for c in posts()
                                                             if c[0] != "/modes"])
        v.on_event(ev("Keksimperium, stop.", 105))
        fake.calls.clear()
        v.on_event(ev("Keksimperium, start transcript.", 12))
        act("start transcript: meeting file on, no follow, marking as it was",
            ([("/modes", {"marking": True, "meeting": True})], v.meeting is not None), (posts(), True))
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop transcript.", 13))
        p = posts()
        act("stop transcript: meeting file off, the transcript offered",
            (len(p), p[0][1]["meeting"], "transcript" in p[0][1], v.meeting), (1, False, True, None))
        FakeHttp.people = {"people": [
            {"id": 5, "pid": 2, "label": "Anna", "deck_deg": 300.0, "kind": "seen", "sigma": 3.0},
            {"id": 6, "pid": 4, "label": "P4", "deck_deg": 200.0, "kind": "seen", "sigma": 3.0}],
            "said": [{"source": "tcp:5701", "utt": 16, "pid": 4, "label": "P4"}]}
        fake.calls.clear()
        v.on_event(ev("Keksimperium, watch Anna.", 14))
        act("watch Anna: follow off, watching person 2", ([("/follow", {"enabled": False}),
            ("/modes", {"watch": {"pid": 2, "label": "Anna"}})],
            v.watch and v.watch["pid"]), (posts(), 2))
        fake.calls.clear()
        r = v.watch_step()
        act("watch: Anna at deck 300: turn 30 left", (-30.0, [("/follow", {"enabled": False, "turn": -30.0})]),
            (r, posts()))
        act("watch: right after a turn: wait", None, v.watch_step())
        FakeHttp.follow = {"turning_by_request": True}
        v.watch["t_turn"] = -100.0
        act("watch: a turn on the way: wait", None, v.watch_step())
        FakeHttp.follow = {}
        FakeHttp.people["people"][0]["deck_deg"] = 275.0
        act("watch: Anna within the dead band: no turn", None, v.watch_step())
        v.on_event(ev("Keksimperium, watch Bob.", 15))
        act("watch Bob (unknown): fails, keeps watching Anna", (v.history[0]["ok"], v.watch["label"]),
            (False, "Anna"))
        v.on_event(ev("Keksimperium, watch me.", 16, deg=200.0))
        act("watch me: the person who said it", v.watch["pid"], 4)
        v.on_event(ev("Keksimperium, watch person 2.", 17))
        act("watch person 2: by number", v.watch["label"], "Anna")
        v.on_event(ev("Keksimperium, turn left 10.", 18))
        act("a turn ends watching (and tells the page)", (v.watch, ("/modes", {"watch": None}) in fake.calls),
            (None, True))
        v.recent.clear()                   # the fake clock is slow: not "the same command again"
        v.on_event(ev("Keksimperium, start transcript.", 19))
        v.on_event(ev("Hallo.", 20, deg=300.0))
        FakeHttp.people["said"] = [{"source": "tcp:5701", "utt": 20, "pid": 2, "label": "Anna"}]
        v.on_event(ev("Keksimperium, watch Anna.", 21))
        v.watch_step()                     # notes Anna's track (#5)
        fake.calls.clear()
        v.on_event(ev("Keksimperium, reset speakers.", 22))
        act("reset speakers: only POST /people/reset, following goes on",
            ([("/people/reset", {})], 2), (posts(), v.watch and v.watch["pid"]))
        # the people service starts its ids again: Anna's track is P1 now, the other one P2
        FakeHttp.people = {"people": [
            {"id": 5, "pid": 1, "label": "P1", "deck_deg": 300.0, "kind": "seen", "sigma": 3.0},
            {"id": 6, "pid": 2, "label": "P2", "deck_deg": 200.0, "kind": "seen", "sigma": 3.0}],
            "said": [{"source": "tcp:5701", "utt": 23, "pid": 2, "label": "P2"}],
            "identities": [{"pid": 1, "label": "P1"}, {"pid": 2, "label": "P2"}]}
        fake.calls.clear()
        v.watch_step()
        act("after the reset: still following the same person (track #5, now P1)",
            (v.watch["pid"], ("/modes", {"watch": {"pid": 1, "label": "P1"}}) in fake.calls), (1, True))
        v.on_event(ev("Hallo nochmal.", 23, deg=200.0))
        v.recent.clear()
        v.on_event(ev("Keksimperium, stop transcript.", 24))
        md = open(os.path.join(tmp, v.last_meeting + ".md"), encoding="utf-8").read()
        act("reset speakers: earlier lines keep their names (not the new P2)",
            ("Anna (300" in md, "P2 (200" in md, "Anna (200" not in md), (True, True, True))
        v.on_event(ev("Keksimperium, stop watching.", 60))
        fake.calls.clear()
        v.on_event(ev("Keksimperium, heatmap out.", 25))
        act("heatmap out: the page's sound display off", [("/modes", {"sound": "off"})], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, zoom in.", 27))
        act("zoom in: one step on the page", [("/modes", {"zoom": "in"})], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, kein Zoom.", 28))
        act("kein Zoom: back to 1x", [("/modes", {"zoom": 1})], posts())
        # the meeting transcript with the people service's names (given later, too)
        v.recent.clear()
        FakeHttp.people = {"people": [], "said": [], "identities": []}
        v.on_event(ev("Keksimperium, start meeting.", 50))
        v.on_event(ev("Guten Morgen.", 51, deg=200.0))
        v.on_event(ev("Hallo Anna.", 52, deg=320.0, src="tcp:5703"))
        v.on_event(ev("Wo ist der Kaffee?", 53, deg=10.0))
        FakeHttp.people = {"people": [], "identities": [{"pid": 2, "label": "P2"}, {"pid": 4, "label": "Tim"}],
                           "said": [{"source": "tcp:5701", "utt": 51, "pid": 2, "label": "P2"},
                                    {"source": "tcp:5703", "utt": 52, "pid": 4, "label": "Tim"}]}
        v.meeting_sync()                   # the background loop does this every 2 s
        FakeHttp.people["identities"][0]["label"] = "Anna"     # "assign name Anna" later
        v.on_event(ev("Keksimperium, stop meeting.", 54))
        md = open(os.path.join(tmp, v.last_meeting + ".md"), encoding="utf-8").read()
        act("meeting: names from the people service, later names too, else direction",
            ("**" in md and "Anna (200" in md, "Tim (320" in md, "Person " in md and "(10°)" in md,
             "3 speakers" in md), (True, True, True, True))
        # one source of names, the people service: its names at once, "Voice N" for a voice
        # it heard but hasn't seen, a line it hasn't judged yet waits (at most hold_s)
        v.recent.clear()
        FakeHttp.people = {"people": [], "identities": [],
                           "said": [{"source": "tcp:5701", "utt": 0, "pid": None, "label": None}]}
        v.on_event(ev("Keksimperium, start meeting.", 80))
        FakeHttp.people["said"] = [
            {"source": "tcp:5701", "utt": 81, "pid": 1, "label": "P1", "track": 3},
            {"source": "tcp:5701", "utt": 82, "pid": None, "label": "voice at 90°", "track": 7}]
        v.on_event(ev("Erster Punkt.", 81, deg=200.0))
        v.on_event(ev("Von hinten.", 82, deg=90.0))
        v.on_event(ev("Noch nicht beurteilt.", 83, deg=300.0))
        v.on_event(ev("Laptop hier.", 85, src="tcp:5700"))
        md = open(v.meeting.md_path, encoding="utf-8").read()
        act("people service on: P1 at once, a heard voice is Voice 1, an unjudged line waits",
            ("P1 (200" in md, "Voice 1 (90" in md, "Noch nicht" in md, "Laptop hier" in md),
            (True, True, False, False))
        FakeHttp.people["said"].append({"source": "tcp:5701", "utt": 83, "pid": 9, "label": "Old",
                                        "wall_time": time.time() - 600})   # before a transcriber restart
        v.meeting_sync()
        act("a line from before a transcriber restart with the same utt: not taken", False,
            v.meeting.rows[2]["judged"])
        FakeHttp.people["said"][1] = {"source": "tcp:5701", "utt": 82, "pid": 2, "label": "Anna", "track": 7}
        FakeHttp.people["identities"] = [{"pid": 1, "label": "P1"}, {"pid": 2, "label": "Anna"}]
        v.recent.clear()
        v.on_event(ev("Keksimperium, stop meeting.", 84))
        md = open(os.path.join(tmp, v.last_meeting + ".md"), encoding="utf-8").read()
        order = [md.find(x) for x in ("Erster", "Von hinten", "Noch nicht", "Laptop hier")]
        act("at the end: the voice seen since is Anna, the rest written in order, no Person N",
            ("Anna (90" in md, "Voice 1 (" in md, "? (300" in md, "Laptop mic:" in md,
             "Person 1" in md, order == sorted(order) and -1 not in order),
            (True, False, True, True, False, True))
        FakeHttp.people = {"people": [], "said": []}
        # commands from Whisper's partial results: not only after the speaker's pause
        pe = lambda text, utt: dict(ev(text, utt), type="partial")
        v.recent.clear()
        fake.calls.clear()
        v.on_event(pe("Cookie, zoom in und dann reden wir", 90))
        act("partial, more words after the command: runs at once", [("/modes", {"zoom": "in"})], posts())
        fake.calls.clear()
        v.on_event(pe("Cookie, zoom in und dann reden wir weiter", 90))
        v.on_event(ev("Cookie, zoom in und dann reden wir weiter.", 90))
        act("the later partial and the final: not again", [], posts())
        v.recent.clear()
        v.on_event(pe("Keksimperium, stop", 91))
        act("partial ending with the command: waits (could be \"stop meeting\")", [], posts())
        v.on_event(pe("Keksimperium, stop meeting", 91))
        act("the next partial: stop meeting, complete, runs at once, not \"stop\"",
            [("/follow", {"enabled": False, "turn": None}),
             ("/modes", {"marking": True, "meeting": False})], posts())
        fake.calls.clear()
        v.on_event(ev("Keksimperium, stop meeting.", 91))
        act("its final: nothing again", [], posts())
        v.recent.clear()
        fake.calls.clear()
        v.on_event(pe("Cookie, zoom out", 92))
        act("one partial ending with a complete command (zoom out): runs", [("/modes", {"zoom": "out"})], posts())
        fake.calls.clear()
        v.on_event(pe("Cookie, zoom out", 92))
        act("the same partial again: nothing", [], posts())
        v.recent.clear()
        fake.calls.clear()
        v.on_event(pe("Cookie, Meeting", 94))
        act("partial \"Cookie, Meeting\": waits (could be \"Meeting beenden\")", [], posts())
        v.on_event(pe("Cookie, turn left 3", 95))
        act("partial \"turn left 3\": waits (could be 30)", [], posts())
        v.on_event(pe("Cookie, start trekking", 96))
        act("partial \"start trekking\": start tracking at once",
            [("/modes", {"marking": True, "meeting": False}), ("/follow", {"enabled": True})], posts())
        v.recent.clear()
        fake.calls.clear()
        v.on_event(pe("Cookie, watch person", 97))
        act("partial \"watch person\": waits (could be \"watch person 3\")", [], posts())
        # a phrase over two utterances (same mic): the wake word ends one, the command starts the next
        tev = lambda text, utt, t0, t1, kind="final": dict(ev(text, utt), type=kind,
                                                          t_start_ns=int(t0 * 1e9), t_end_ns=int(t1 * 1e9))
        v.recent.clear()
        fake.calls.clear()
        v.on_event(tev("So that's the plan. Cookie.", 120, 100.0, 103.0))
        act("an utterance ending with the wake word: nothing yet", [], posts())
        v.on_event(tev("Zoom out", 121, 103.8, 104.5, "partial"))
        act("the next one's partial \"Zoom out\" 0.8 s later: runs", [("/modes", {"zoom": "out"})], posts())
        fake.calls.clear()
        v.on_event(tev("Zoom out.", 121, 103.8, 104.6))
        act("its final: not again", [], posts())
        v.recent.clear()
        v.on_event(tev("Okay, Cookie", 122, 110.0, 111.0))
        v.on_event(tev("Empire, heatmap off.", 123, 111.5, 112.5))
        act("the wake word cut in two: \"Okay, Cookie\" + \"Empire, heatmap off.\"",
            [("/modes", {"sound": "off"})], posts())
        fake.calls.clear()
        v.recent.clear()
        v.on_event(tev("Cookie.", 124, 120.0, 120.5))
        v.on_event(tev("Zoom in.", 125, 125.0, 125.6))
        act("4.5 s of silence between them: nothing", [], posts())
        v.on_event(tev("Okay.", 126, 129.0, 130.0))
        v.on_event(dict(tev("Cookie.", 127, 130.0, 130.5), source="tcp:5703"))
        v.on_event(tev("Zoom in.", 128, 130.8, 131.4))
        act("the wake word on one mic, the command on another: nothing", [], posts())
        fake.calls.clear()
        v.on_event(pe("Cookie, zoom out. Cookie, heatmap out und so", 92))
        act("a second command later in the same utterance: runs too", [("/modes", {"sound": "off"})], posts())
        fake.calls.clear()
        v.on_event(ev("Cookie, zoom out. Cookie, heatmap out und so.", 92))
        act("its final: nothing again", [], posts())
        fake.calls.clear()
        v.on_event(ev("Cookie, Zoom, In Cookie, Zoom, Out Cookie", 93))
        act("a final with two commands: both", [("/modes", {"zoom": "in"}), ("/modes", {"zoom": "out"})], posts())
        fake.calls.clear()
        v.on_event(ev("Cookie, left.", 40))
        act("Cookie, left at 1x: the deck turns 90 left", [("/follow", {"enabled": False, "turn": -90.0})], posts())
        fake.calls.clear()
        v.on_event(ev("Cookie, up.", 41))
        act("Cookie, up at 1x: fails (not zoomed in)", (posts(), v.history[0]["ok"]), ([], False))
        FakeHttp.modes = {"zoom": 2.0}
        fake.calls.clear()
        v.on_event(ev("Cookie, up.", 42))
        act("Cookie, up at 2x: the view moves up", [("/modes", {"pan": "up"})], posts())
        fake.calls.clear()
        v.on_event(ev("Cookie, right.", 43))
        act("Cookie, right at 2x: the view, not the deck", [("/modes", {"pan": "right"})], posts())
        FakeHttp.modes = {}
        v.recent.clear()
        v.on_event(ev("Keksimperium, start transcript.", 29))
        fake.calls.clear()
        v.on_event(ev("Ich mag Cookies sehr.", 30, deg=200.0))
        md = open(v.meeting.md_path, encoding="utf-8").read()   # people service off: written at once
        act("\"Ich mag Cookies\": no command, into the transcript", (posts(), "Ich mag Cookies" in md), ([], True))
        v.on_event(ev("Cookie, stop transcript.", 31))
        act("\"Cookie, stop transcript\": a command", v.meeting, None)
        fake.calls.clear()
        v.recent.clear()
        v.on_event(ev("Keksimperium, Transkript ausgeben.", 26))
        p = posts()
        act("Transkript ausgeben: the last transcript to the page",
            (len(p), p and p[0][0], p and p[0][1]["transcript"]["name"]),
            (1, "/modes", v.last_meeting))
    print("self-test", "passed" if ok else "FAILED")
    return ok


# --------------------------------------------------------------------------- main

def build_parser():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--receiver", default="http://127.0.0.1:8080",
                    help="camera receiver (software/comms): Whisper results in, switches out")
    ap.add_argument("--no-partial-commands", dest="partial_commands", action="store_false",
                    help="run commands only from Whisper's final results (slower: after the "
                         "speaker's pause), not already from its partials")
    ap.add_argument("--people-url", default="http://127.0.0.1:8083",
                    help="the people service (camera_receiver --people): who said each meeting line")
    ap.add_argument("--http-port", type=int, default=8084,
                    help="status page; 0 = none (8083 is the people page of camera_receiver --people)")
    ap.add_argument("--out-dir", default=os.path.join(os.path.dirname(here), "meetings"),
                    help="where meeting transcripts go")
    ap.add_argument("--wake-ratio", type=float, default=0.82,
                    help="how close to the wake word Whisper's words must come (0-1)")
    ap.add_argument("--speaker-sep", type=float, default=25.0,
                    help="meeting: voices this many deg apart are different people")
    ap.add_argument("--camera-deg", type=float, default=CAMERA_DECK_DEG,
                    help="deck bearing the camera looks along (look at me)")
    ap.add_argument("--watch-deadband", type=float, default=10.0,
                    help="watch: turn after the person once they are this many deg off centre")
    ap.add_argument("--watch-gap", type=float, default=1.5,
                    help="watch: at least this many s between two turns")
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
    voice = Voice(http, args, people_http=Http(args.people_url, args.dry_run))
    if args.say is not None:
        sys.exit(0 if voice.say(args.say) is not None else 1)
    if not args.no_prompt and not args.dry_run:
        add_wake_prompt(http)
    if not args.dry_run:
        try:
            http.post("/modes", {"watch": None})       # nobody is watched after a restart
        except (urllib.error.URLError, OSError, ValueError):
            pass
    stop = threading.Event()
    if args.http_port:
        ThreadingHTTPServer.daemon_threads = True
        srv = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_handler(voice))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log.info("status page on port %d", args.http_port)
    threading.Thread(target=voice.watch_loop, args=(stop,), daemon=True).start()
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
