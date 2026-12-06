#!/usr/bin/env python3
"""Record one video take: the camera page as seen in a browser, the raw camera video,
the deck mics and the transcript, into recordings/takes/<time>/.

    python tools/record_take.py                 record until "stop meeting" (+8 s), a STOP file or 10 min
    python tools/record_take.py --seconds 20    a fixed length (test)
    python tools/record_take.py --check         one screenshot of the page and one camera frame, no recording

Stop by hand: create recordings/takes/STOP (deleted at the next start).

What lands in the take folder:
    website_with_audio.mp4      the same + the deck audio (muxed on the Jetson, no re-encode)
    website.mp4                 the camera page (http://<jetson>:8080/, demo view), 1920x1080 @ 30 fps,
                                recorded by a headless Chromium on the laptop (CDP screencast)
    website_start.png           the page when recording began
    camera.mp4                  the Pi's raw H.264 (1640x1232 @ 30), not re-encoded, video only
    camera_with_deck_audio.mp4  the same with the deck mic audio (AAC), roughly in sync
    deck_3ch.wav                raw 3 mics (A0 A1 A2), 48 kHz, from doa_live's tap :5702
    deck_mono.wav               the loudest mic, DC removed, 80 Hz high-pass, peak-normalised
    speech.jsonl                every Whisper result as it arrived (/speech?all), with arrival time
    meeting_*.md / .jsonl       the meeting transcript(s) written during the take
    take.json                   start times of every stream (laptop clock) for syncing

Sync: all start times are on the laptop clock in take.json (the Jetson clock is measured
against it at the start). For frame accuracy, clap once at the start of each take.

Needs: `ssh jetson` (see the jetson-access notes), kit2026-camera-receiver (8080, 8554) and
kit2026-doa (--tap 5702) running, Playwright with Chromium and OpenCV on the laptop. The
Jetson does the MP4 muxing with GStreamer, so the laptop needs no ffmpeg.
"""
import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAKES = os.path.join(ROOT, "recordings", "takes")
STOP_FILE = os.path.join(TAKES, "STOP")
REMOTE_BASE = "/home/tim/kit2026/takes"
FPS = 30

# Runs on the Jetson (sent over ssh stdin): dumps the raw H.264 relay, the raw mic tap and
# the Whisper event stream until <out>/STOP appears, then writes the WAVs and muxes MP4s.
REMOTE = r'''
import json, os, socket, subprocess, sys, threading, time, wave
import numpy as np
out = sys.argv[1]
finish_only = len(sys.argv) > 2 and sys.argv[2] == "finish"   # a take whose processing broke off
os.makedirs(out, exist_ok=True)
stop = threading.Event()
info = {"start": time.time(), "mono_to_wall": time.time() - time.monotonic()}

def save_info():
    tmp = os.path.join(out, "info.json.tmp")
    with open(tmp, "w") as f:
        json.dump(info, f, indent=1)
    os.replace(tmp, os.path.join(out, "info.json"))

def watch_stop():
    last = 0
    while not stop.is_set():
        if os.path.exists(os.path.join(out, "STOP")):
            stop.set()
        if time.time() - last > 2:            # start times survive if this process dies later
            last = time.time()
            save_info()
        time.sleep(0.05)

def video():
    try:
        s = socket.create_connection(("127.0.0.1", 8554), timeout=5)
        s.settimeout(0.5)
        n = 0
        with open(os.path.join(out, "camera.h264"), "wb") as f:
            while not stop.is_set():
                try:
                    d = s.recv(1 << 16)
                except socket.timeout:
                    continue
                if not d:
                    info["video_error"] = "relay closed the connection"
                    break
                if n == 0:
                    info["video_t0"] = time.time()   # first keyframe arrives
                f.write(d)
                n += len(d)
        info["video_bytes"] = n
    except Exception as e:
        info["video_error"] = repr(e)

def audio():
    try:
        s = socket.create_connection(("127.0.0.1", 5702), timeout=5)
        s.settimeout(0.5)
        buf = b""
        while b"\n" not in buf:
            buf += s.recv(4096)
        line, _, rest = buf.partition(b"\n")
        info["audio_head"] = json.loads(line)
        info["audio_t0"] = time.time()           # samples start at connect
        n = len(rest)
        with open(os.path.join(out, "deck.pcm"), "wb") as f:
            f.write(rest)
            while not stop.is_set():
                try:
                    d = s.recv(1 << 16)
                except socket.timeout:
                    continue
                if not d:
                    info["audio_error"] = "tap closed the connection"
                    break
                f.write(d)
                n += len(d)
        info["audio_bytes"] = n
    except Exception as e:
        info["audio_error"] = repr(e)

def speech():
    import urllib.request
    try:
        r = urllib.request.urlopen("http://127.0.0.1:8080/speech?all", timeout=3600)
        with open(os.path.join(out, "speech.jsonl"), "w") as f:
            for raw in r:
                if stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    f.write(json.dumps({"t": time.time(), "data": line[5:].strip()}) + "\n")
                    f.flush()
    except Exception as e:
        info["speech_error"] = repr(e)

if finish_only:
    try:
        info.update(json.load(open(os.path.join(out, "info.json"))))
    except Exception:
        info["finish_note"] = "no info.json: start times guessed, audio/video offset unknown (sync by the clap)"
        try:                                      # first Whisper event ~ the start
            info["start"] = json.loads(open(os.path.join(out, "speech.jsonl")).readline())["t"]
        except Exception:
            pass
    info["mono_to_wall"] = time.time() - time.monotonic()      # same boot: unchanged
    info.setdefault("audio_head", {"rate": 48000.75, "channels": 3})
    info.setdefault("audio_t0", info["start"])
    info.setdefault("stop", time.time())
else:
    threads = [threading.Thread(target=t, daemon=True) for t in (watch_stop, video, audio)]
    threading.Thread(target=speech, daemon=True).start()
    for t in threads:
        t.start()
    print("READY", flush=True)
    for t in threads:
        t.join()
    info["stop"] = time.time()
    save_info()

# audio: raw 3ch + a clean mono track. In chunks: an hour of 3 mics is 1 GB as int16 and
# would not fit the Jetson's memory as floats.
head = info.get("audio_head")
pcm = os.path.join(out, "deck.pcm")
if head and os.path.exists(pcm):
    rate = int(round(float(head["rate"])))
    nch = int(head["channels"])
    x = np.memmap(pcm, dtype="<i2", mode="r")
    x = x[: len(x) // nch * nch].reshape(-1, nch)
    CH = rate * 10
    with wave.open(os.path.join(out, "deck_3ch.wav"), "wb") as w:
        w.setnchannels(nch); w.setsampwidth(2); w.setframerate(rate)
        for i in range(0, len(x), CH):
            w.writeframes(np.ascontiguousarray(x[i:i + CH]).tobytes())
    s1 = np.zeros(nch); s2 = np.zeros(nch)
    for i in range(0, len(x), CH):
        c = x[i:i + CH].astype(np.float64)
        s1 += c.sum(axis=0); s2 += (c ** 2).sum(axis=0)
    mean = s1 / max(1, len(x))
    ch = int(np.argmax(s2 / max(1, len(x)) - mean ** 2))
    a = np.exp(-2 * np.pi * 80.0 / rate)              # first-order high-pass at 80 Hz
    try:
        from scipy.signal import lfilter
    except ImportError:
        lfilter = None

    def filtered():                                  # the chosen mic, DC removed, high-passed
        zi = np.zeros(1)
        for i in range(0, len(x), CH):
            m = x[i:i + CH, ch].astype(np.float32) - mean[ch]
            if lfilter is not None:
                m, zi = lfilter([a, -a], [1.0, -a], m, zi=zi)
            yield m

    peak = max(float(np.abs(m).max()) for m in filtered()) or 1.0
    skip = int(max(0.0, info.get("video_t0", info["audio_t0"]) - info["audio_t0"]) * rate)
    info["mono_mic"] = "A%d" % ch
    info["audio_skip_s"] = skip / rate
    with wave.open(os.path.join(out, "deck_mono.wav"), "wb") as w1, \
            wave.open(os.path.join(out, "deck_mono_sync.wav"), "wb") as w2:
        for w in (w1, w2):
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        done = 0
        for m in filtered():
            mono = np.clip(m / peak * 0.89 * 32767, -32768, 32767).astype("<i2")
            w1.writeframes(mono.tobytes())
            # for the muxed file: cut the audio that came before the first video frame
            if done + len(mono) > skip:
                w2.writeframes(mono[max(0, skip - done):].tobytes())
            done += len(mono)
    del x
    os.remove(pcm)

# video: raw H.264 -> MP4 (no re-encode), and one with the mono track. The relay's stream
# carries no timestamps, which mp4mux refuses, so each access unit gets pts = n / fps here.
def mux(h264, wav, dst, fps):
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    src = Gst.parse_launch("filesrc location=%s ! h264parse ! video/x-h264,stream-format=byte-stream,alignment=au "
                           "! appsink name=s sync=false max-buffers=100" % h264)
    audio = (" filesrc location=%s ! wavparse ! audioconvert ! audioresample ! avenc_aac bitrate=192000 "
             "! aacparse ! queue ! m." % wav) if wav else ""
    dp = Gst.parse_launch("appsrc name=a format=time block=true max-bytes=4000000 "
                          "caps=video/x-h264,stream-format=byte-stream,alignment=au,framerate=%d/1 "
                          "! h264parse ! queue ! m. mp4mux name=m ! filesink location=%s%s" % (fps, dst, audio))
    sink, app = src.get_by_name("s"), dp.get_by_name("a")
    dp.set_state(Gst.State.PLAYING)
    src.set_state(Gst.State.PLAYING)
    n = 0
    while True:
        s = sink.emit("pull-sample")
        if s is None:
            break
        b = s.get_buffer()
        nb = Gst.Buffer.new_wrapped(b.extract_dup(0, b.get_size()))
        nb.pts = nb.dts = n * Gst.SECOND // fps
        nb.duration = Gst.SECOND // fps
        app.emit("push-buffer", nb)
        n += 1
    app.emit("end-of-stream")
    msg = dp.get_bus().timed_pop_filtered(600 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    err = None if msg is not None and msg.type == Gst.MessageType.EOS else \
        (msg.parse_error()[0].message if msg else "timeout")
    src.set_state(Gst.State.NULL)
    dp.set_state(Gst.State.NULL)
    return n, err

h264 = os.path.join(out, "camera.h264")
if os.path.exists(h264) and os.path.getsize(h264) > 0:
    try:
        n, err = mux(h264, None, os.path.join(out, "camera.mp4"), %(fps)d)
        info["video_frames"] = n
        if err:
            info["mux_video_err"] = err
        sync_wav = os.path.join(out, "deck_mono_sync.wav")
        if os.path.exists(sync_wav):
            n, err = mux(h264, sync_wav, os.path.join(out, "camera_with_deck_audio.mp4"), %(fps)d)
            if err:
                info["mux_av_err"] = err
    except Exception as e:
        info["mux_video_err"] = repr(e)

# transcripts written during the take
since = info["start"] - 2
found = []
for d in ("/home/tim/kit2026/meetings", "/home/tim/kit2026/conversations"):
    if os.path.isdir(d):
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if os.path.getmtime(p) >= since:
                found.append(p)
info["transcripts"] = sorted(found)
info["files"] = sorted(os.listdir(out))
with open(os.path.join(out, "info.json"), "w") as f:
    json.dump(info, f, indent=1)
print("SUMMARY " + json.dumps(info), flush=True)
'''.replace("%(fps)d", str(FPS))


def _srt_time(s):
    s = max(0.0, s)
    return "%02d:%02d:%02d,%03d" % (s // 3600, s % 3600 // 60, s % 60, round(s % 1 * 1000) % 1000)


def write_transcript(take):
    """The whole take's speech, every final Whisper result (commands included), from
    speech.jsonl, with the speaker from the people service's conversation_*.jsonl:
    transcript.md, plus camera.srt / website.srt timed to camera.mp4 / website.mp4."""
    with open(os.path.join(take, "take.json")) as f:
        meta = json.load(f)
    j = meta["jetson"]
    m2w = j.get("mono_to_wall")
    if m2w is None:
        return None
    labels = {}
    for fn in sorted(os.listdir(take)):
        if fn.startswith("conversation_") and fn.endswith(".jsonl"):
            for line in open(os.path.join(take, fn), encoding="utf-8"):
                try:
                    c = json.loads(line)
                except ValueError:
                    continue
                if c.get("final") and c.get("label"):
                    labels[(c.get("source"), c.get("utt"))] = c["label"]
    rows = []
    for line in open(os.path.join(take, "speech.jsonl"), encoding="utf-8"):
        o = json.loads(line)
        if not o["data"].startswith("{"):
            continue
        d = json.loads(o["data"])
        if d.get("type") != "final" or not d.get("text", "").strip():
            continue
        t0 = d["t_start_ns"] / 1e9 + m2w           # Jetson wall clock
        t1 = d["t_end_ns"] / 1e9 + m2w
        rows.append((t0, t1, labels.get((d.get("source"), d.get("utt")), "?"), d.get("deg"), d["text"].strip()))
    rows.sort()
    cam0 = j.get("video_t0", j["start"])
    web0 = meta.get("website_t0_laptop", 0) + meta["jetson_minus_laptop_s"]   # on the Jetson clock
    with open(os.path.join(take, "transcript.md"), "w", encoding="utf-8") as f:
        f.write("# Transcript of take %s\n\n" % meta["take"])
        f.write("Every sentence Whisper heard during the take, voice commands included. "
                "Times: clock time, and the position in camera.mp4 / website.mp4. "
                "Speaker from the people tracking (P1, P2 or the assigned name).\n\n")
        f.write("| clock | camera.mp4 | website.mp4 | speaker | dir | text |\n|---|---|---|---|---|---|\n")
        for t0, t1, who, deg, text in rows:
            f.write("| %s | %s | %s | %s | %s | %s |\n" % (
                datetime.fromtimestamp(t0 - meta["jetson_minus_laptop_s"]).strftime("%H:%M:%S"),
                _srt_time(t0 - cam0)[3:8], _srt_time(t0 - web0)[3:8], who,
                "" if deg is None else "%d°" % round(deg), text.replace("|", "/")))
    for name, z in (("camera.srt", cam0), ("website.srt", web0 if "website_t0_laptop" in meta else None)):
        if z is None:
            continue
        with open(os.path.join(take, name), "w", encoding="utf-8") as f:
            for i, (t0, t1, who, deg, text) in enumerate(rows, 1):
                f.write("%d\n%s --> %s\n%s: %s\n\n" % (i, _srt_time(t0 - z), _srt_time(t1 - z), who, text))
    return len(rows)


# Runs on the Jetson: website.mp4 (no audio; the browser recording has none) + deck_mono.wav,
# shifted so both start together, -> website_with_audio.mp4. The video is not re-encoded.
REMOTE_WEB_AUDIO = r'''
import os, subprocess, sys, wave
d, skip = sys.argv[1], float(sys.argv[2])
with wave.open(os.path.join(d, "deck_mono.wav")) as w:
    rate, n = w.getframerate(), w.getnframes()
    pcm = w.readframes(n)
k = int(round(abs(skip) * rate)) * 2
pcm = pcm[k:] if skip >= 0 else b"\0" * k + pcm      # website started after / before the mics
with wave.open(os.path.join(d, "deck_mono_web.wav"), "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
r = subprocess.run("gst-launch-1.0 -q -e mp4mux name=m ! filesink location={d}/website_with_audio.mp4 "
                   "filesrc location={d}/website.mp4 ! qtdemux ! h264parse ! queue ! m. "
                   "filesrc location={d}/deck_mono_web.wav ! wavparse ! audioconvert ! audioresample ! audio/x-raw,rate=48000 ! avenc_aac bitrate=192000 "
                   "! aacparse ! queue ! m.".format(d=d), shell=True, capture_output=True, text=True)
os.remove(os.path.join(d, "deck_mono_web.wav"))
os.remove(os.path.join(d, "website.mp4"))
print("OK" if r.returncode == 0 else "FAIL " + r.stderr[-400:], flush=True)
'''


def add_web_audio(take):
    """website.mp4 + the deck audio -> website_with_audio.mp4 (muxed on the Jetson)."""
    with open(os.path.join(take, "take.json")) as f:
        meta = json.load(f)
    skip = meta["website_t0_laptop"] - meta["jetson_audio_t0_laptop"]
    rdir = "%s/%s" % (REMOTE_BASE, meta["take"])
    out = os.path.join(take, "website_with_audio.mp4")

    def copy(src, dst, size_cmd=None):
        """scp with retries: the USB link to the Jetson sometimes drops for a moment."""
        for attempt in range(4):
            if subprocess.run(["scp", "-q", src, dst]).returncode == 0:
                return True
            print("  copy broke off, retrying (%d) ..." % (attempt + 1), flush=True)
            time.sleep(3)
        return False

    have = ssh("stat -c %%s %s/website_with_audio.mp4" % rdir, timeout=30).stdout.strip()
    if not have.isdigit():                       # not muxed yet (else: only fetch it again)
        print("adding the deck audio to website.mp4 (offset %.3f s): upload ..." % skip, flush=True)
        if not copy(os.path.join(take, "website.mp4"), "jetson:%s/" % rdir):
            return False
        r = subprocess.run(["ssh", "jetson", "python3 - %s %.4f" % (rdir, skip)], input=REMOTE_WEB_AUDIO,
                           capture_output=True, text=True)
        if not r.stdout.startswith("OK"):
            print("warning: website audio: %s %s" % (r.stdout, r.stderr[-400:]))
            return False
        have = ssh("stat -c %%s %s/website_with_audio.mp4" % rdir, timeout=30).stdout.strip()
    print("download ...", flush=True)
    if not copy("jetson:%s/website_with_audio.mp4" % rdir, take + "/") or \
            str(os.path.getsize(out)) != have:
        print("warning: website_with_audio.mp4 incomplete; run --add-audio %s again" % take)
        return False
    ssh("rm -f %s/website_with_audio.mp4" % rdir, timeout=30)
    return True


def ssh(cmd, **kw):
    return subprocess.run(["ssh", "jetson", cmd], capture_output=True, text=True, **kw)


def clock_offset():
    """Jetson clock minus laptop clock, in seconds (half the ssh round trip as error)."""
    t0 = time.time()
    r = ssh('python3 -c "import time;print(time.time())"', timeout=20)
    t1 = time.time()
    return float(r.stdout.strip()) - (t0 + t1) / 2, (t1 - t0) / 2


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def open_tunnel():
    port = free_port()
    p = subprocess.Popen(["ssh", "-N", "-o", "ExitOnForwardFailure=yes",
                          "-L", "127.0.0.1:%d:localhost:8080" % port, "jetson"])
    for _ in range(50):
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/modes.json" % port, timeout=1).read()
            return p, port
        except Exception:
            time.sleep(0.2)
    p.kill()
    sys.exit("could not reach the camera page through the ssh tunnel")


def modes(port):
    try:
        return json.loads(urllib.request.urlopen("http://127.0.0.1:%d/modes.json" % port, timeout=1).read())
    except Exception:
        return None


class _SkipBrowser(Exception):
    """--camera-only: no browser recording."""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, help="record this long, then stop")
    ap.add_argument("--max", type=float, default=600, help="stop after this many seconds at the latest")
    ap.add_argument("--tail", type=float, default=8, help="keep recording this long after 'stop meeting'")
    ap.add_argument("--no-meeting-stop", action="store_true", help="don't stop at 'stop meeting'")
    ap.add_argument("--check", action="store_true", help="screenshot + camera frame only")
    ap.add_argument("--path", default="/", help="page path, e.g. /?bench")
    ap.add_argument("--name", help="take folder name (default: the time)")
    ap.add_argument("--transcript", metavar="TAKE_DIR", help="only (re)write transcript.md and the .srt files")
    ap.add_argument("--add-audio", metavar="TAKE_DIR", help="only make website_with_audio.mp4 for a take")
    ap.add_argument("--camera-only", action="store_true",
                    help="no browser recording of the page: only camera, deck audio and transcript")
    ap.add_argument("--finish", metavar="TAKE_DIR", help="finish a take whose Jetson side broke off")
    args = ap.parse_args()
    if args.finish:
        finish_take(args.finish)
        return
    if args.add_audio:
        print("done" if add_web_audio(args.add_audio) else "failed")
        return
    if args.transcript:
        print("%s lines -> %s" % (write_transcript(args.transcript), args.transcript))
        return

    import cv2
    import numpy as np
    from playwright.sync_api import sync_playwright

    stamp = args.name or datetime.now().strftime("%Y%m%d_%H%M%S")
    take = os.path.join(TAKES, stamp)
    os.makedirs(take, exist_ok=True)
    if os.path.exists(STOP_FILE):
        os.remove(STOP_FILE)
    remote_dir = "%s/%s" % (REMOTE_BASE, stamp)

    offset, err = clock_offset()
    print("Jetson clock - laptop clock: %+.3f s (±%.3f)" % (offset, err), flush=True)
    tunnel, port = open_tunnel()
    url = "http://127.0.0.1:%d%s" % (port, args.path)
    meta = {"take": stamp, "page": args.path, "jetson_minus_laptop_s": offset, "offset_err_s": err}

    remote = None
    if args.camera_only:                             # only the Jetson side: camera + deck audio + Whisper
        remote = subprocess.Popen(["ssh", "jetson", "python3 - %s" % remote_dir], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        remote.stdin.write(REMOTE)
        remote.stdin.close()
        line = remote.stdout.readline()
        if not line.startswith("READY"):
            tunnel.kill()
            sys.exit("Jetson side failed: %s %s" % (line, remote.stderr.read()))
        meta["jetson_start_laptop"] = time.time()
        print("RECORDING %s (camera + sound only; stop: create %s)" % (stamp, STOP_FILE), flush=True)
        began, reason = time.time(), "max length"
        try:
            while time.time() - began < (args.seconds or args.max):
                if os.path.exists(STOP_FILE):
                    reason = "STOP file"
                    break
                time.sleep(0.5)
            else:
                reason = "--seconds" if args.seconds else "max length"
        finally:
            ssh("touch %s/STOP" % remote_dir, timeout=20)
            tunnel.kill()
        meta["stop_reason"] = reason
    try:
        if args.camera_only:
            raise _SkipBrowser
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                os.path.join(TAKES, ".browser-profile"), headless=True,
                viewport={"width": 1536, "height": 864}, device_scale_factor=1.25)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url)
            page.wait_for_timeout(3000)
            page.screenshot(path=os.path.join(take, "website_start.png"))
            if args.check:
                r = subprocess.run(["ssh", "jetson", "python3 -c \"import urllib.request,sys;sys.stdout.buffer.write("
                                    "urllib.request.urlopen('http://127.0.0.1:8080/snapshot.jpg',timeout=10).read())\""],
                                   capture_output=True)
                with open(os.path.join(take, "camera_frame.jpg"), "wb") as f:
                    f.write(r.stdout)
                print("check: %s" % take)
                return

            # start the Jetson side and wait until it's dumping
            remote = subprocess.Popen(["ssh", "jetson", "python3 - %s" % remote_dir], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            remote.stdin.write(REMOTE)
            remote.stdin.close()
            line = remote.stdout.readline()
            if not line.startswith("READY"):
                sys.exit("Jetson side failed: %s %s" % (line, remote.stderr.read()))
            meta["jetson_start_laptop"] = time.time()

            cdp = ctx.new_cdp_session(page)
            state = {"img": None, "acks": [], "frames": 0}

            def on_frame(ev):
                state["acks"].append(ev["sessionId"])
                img = cv2.imdecode(np.frombuffer(base64.b64decode(ev["data"]), np.uint8), cv2.IMREAD_COLOR)
                if img is not None:
                    state["img"] = img
                    state["frames"] += 1

            cdp.on("Page.screencastFrame", on_frame)
            cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": 1920,
                                              "maxHeight": 1080, "everyNthFrame": 1})
            W, H = 1920, 1080
            writer = cv2.VideoWriter(os.path.join(take, "website.mp4"), cv2.VideoWriter_fourcc(*"avc1"), FPS, (W, H))
            if not writer.isOpened():
                writer = cv2.VideoWriter(os.path.join(take, "website.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
            t0 = None
            written = 0
            began = time.time()
            stop_at = began + args.seconds if args.seconds else began + args.max
            seen_meeting = False
            last_poll = 0
            reason = "max length"
            print("RECORDING %s  (stop: 'stop meeting', or create %s)" % (stamp, STOP_FILE), flush=True)
            while True:
                page.wait_for_timeout(10)
                for sid in state["acks"]:
                    cdp.send("Page.screencastFrameAck", {"sessionId": sid})
                state["acks"].clear()
                img = state["img"]
                if img is not None:
                    if t0 is None:
                        t0 = time.time()
                        meta["website_t0_laptop"] = t0
                    if img.shape[1] != W or img.shape[0] != H:
                        img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
                    due = int((time.time() - t0) * FPS) + 1
                    while written < due:
                        writer.write(img)
                        written += 1
                now = time.time()
                if now - last_poll > 0.5:
                    last_poll = now
                    if os.path.exists(STOP_FILE):
                        reason = "STOP file"
                        break
                    if not args.seconds and not args.no_meeting_stop:
                        m = modes(port)
                        if m is not None:
                            if m.get("meeting"):
                                if not seen_meeting:
                                    print("meeting started", flush=True)
                                seen_meeting = True
                            elif seen_meeting and stop_at > now + args.tail:
                                stop_at = now + args.tail
                                reason = "stop meeting"
                                print("meeting stopped, %g s tail" % args.tail, flush=True)
                if now >= stop_at:
                    if args.seconds:
                        reason = "--seconds"
                    break
            cdp.send("Page.stopScreencast")
            writer.release()
            meta.update(stop_reason=reason, website_frames_written=written, website_frames_received=state["frames"],
                        website_seconds=written / FPS)
            ctx.close()
    except _SkipBrowser:
        pass
    finally:
        if remote is not None:
            ssh("touch %s/STOP" % remote_dir, timeout=20)
        tunnel.kill()

    with open(os.path.join(take, "take.json"), "w") as f:     # kept even if the Jetson side fails
        json.dump(meta, f, indent=1)
    print("stopped (%s), finishing on the Jetson ..." % reason, flush=True)
    out, errs = remote.communicate(timeout=7200)
    summary = None
    for line in out.splitlines():
        if line.startswith("SUMMARY "):
            summary = json.loads(line[8:])
    if summary is None:
        print("Jetson side gave no summary:\n" + out[-2000:] + errs[-2000:])
        print("the raw files stay on the Jetson; finish with: python tools/record_take.py --finish %s" % take)
        sys.exit(1)
    finish_local(take, remote_dir, meta, summary)


def finish_take(take):
    """Finish a take whose Jetson side broke off (e.g. killed for memory): process the raw
    files still on the Jetson, then copy, transcript and audio as after a normal take."""
    stamp = os.path.basename(os.path.normpath(take))
    remote_dir = "%s/%s" % (REMOTE_BASE, stamp)
    try:
        with open(os.path.join(take, "take.json")) as f:
            meta = json.load(f)
    except Exception:
        offset, err = clock_offset()
        meta = {"take": stamp, "page": "/", "jetson_minus_laptop_s": offset, "offset_err_s": err,
                "note": "take.json rebuilt by --finish; website start estimated from its end and length"}
    print("processing the raw files on the Jetson ...", flush=True)
    r = subprocess.run(["ssh", "jetson", "python3 - %s finish" % remote_dir], input=REMOTE,
                       capture_output=True, text=True, timeout=7200)
    summary = None
    for line in r.stdout.splitlines():
        if line.startswith("SUMMARY "):
            summary = json.loads(line[8:])
    if summary is None:
        sys.exit("Jetson side failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])
    if "website_t0_laptop" not in meta:
        import cv2
        c = cv2.VideoCapture(os.path.join(take, "website.mp4"))
        frames = c.get(cv2.CAP_PROP_FRAME_COUNT)
        c.release()
        stop_jetson = float(ssh("stat -c %%Y %s/STOP" % remote_dir, timeout=30).stdout.strip() or summary["stop"])
        meta["website_t0_laptop"] = stop_jetson - meta["jetson_minus_laptop_s"] - frames / FPS
        meta["website_seconds"] = frames / FPS
    finish_local(take, remote_dir, meta, summary)


def finish_local(take, remote_dir, meta, summary):
    offset = meta["jetson_minus_laptop_s"]
    for k in ("start", "video_t0", "audio_t0", "stop"):
        if k in summary:
            meta["jetson_%s_laptop" % k] = summary[k] - offset
    meta["jetson"] = summary

    want = [f for f in summary["files"] if f not in ("camera.h264", "STOP", "deck_mono_sync.wav", "info.json.tmp")]
    subprocess.run(["scp", "-q"] + ["jetson:%s/%s" % (remote_dir, f) for f in want] + [take + "/"], check=False)
    if summary.get("transcripts"):
        subprocess.run(["scp", "-q"] + ["jetson:%s" % t for t in summary["transcripts"]] + [take + "/"], check=False)
    with open(os.path.join(take, "take.json"), "w") as f:
        json.dump(meta, f, indent=1)
    for k in ("video_error", "audio_error", "speech_error", "mux_video_err", "mux_av_err"):
        if k in summary:
            print("warning: %s: %s" % (k, summary[k]))
    try:
        print("transcript: %s lines" % write_transcript(take))
    except Exception as e:
        print("warning: transcript: %r" % e)
    web = os.path.join(take, "website.mp4")
    if not os.path.exists(web):
        pass                                         # --camera-only: no page video
    elif os.path.getsize(web) > 8e9:
        print("website.mp4 is %.0f GB: not sending it to the Jetson for audio (the sound is in "
              "camera_with_deck_audio.mp4 and deck_mono.wav; force with --add-audio)" % (os.path.getsize(web) / 1e9))
    else:
        try:
            add_web_audio(take)
        except Exception as e:
            print("warning: website audio: %r" % e)
    print("TAKE DONE %s" % take)
    for f in sorted(os.listdir(take)):
        print("  %-34s %8.1f MB" % (f, os.path.getsize(os.path.join(take, f)) / 1e6))


if __name__ == "__main__":
    main()
