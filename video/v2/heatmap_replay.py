#!/usr/bin/env python3
"""Sound heatmap over the deck's own camera video, replayed from a take's mic recording.

    python video/v2/heatmap_replay.py take9 120 135 out.mp4          one clip
    python video/v2/heatmap_replay.py take9 0 265 sheet.jpg --sheet  a contact sheet (finding a moment)

Nothing here is drawn by hand: the take's 3-channel WAV (deck_3ch.wav) goes through
tools/doa_live.py's Detector and SoundMapSender exactly as live, the messages go straight
into software/comms/jetson/sound_overlay.py's SoundOverlay (on a simulated clock instead of
UDP), and each video frame gets the overlay's snapshot drawn the way the camera page's
"heat" style draws it (inferno, alpha from the level, threshold 0.25). The only thing the
replay can't know is the deck's turn (follow_speaker.py's angle isn't recorded), so pick
stretches where the deck stands still.

Sync: take info.json has the start of the audio and of the video on the Jetson clock.
"""
import argparse
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "software", "comms", "jetson"))
import doa_live as D            # noqa: E402
import sound_overlay as SO      # noqa: E402

TAKES = os.path.join(ROOT, "recordings", "takes")

# the page's inferno stops and alpha (camera_receiver.py, LUT and buildSound, style "heat")
STOPS = [(0, 0, 0, 4), (.25, 87, 16, 110), (.5, 188, 55, 84), (.75, 249, 142, 9), (1, 252, 255, 164)]


def inferno_lut():
    t = np.arange(256) / 255
    lut = np.zeros((256, 3))
    for c in range(3):
        lut[:, c] = np.interp(t, [s[0] for s in STOPS], [s[c + 1] for s in STOPS])
    return lut.astype(np.float32)


class FakeTime:
    """Stands in for the time module inside sound_overlay: the replay sets the clock."""
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def monotonic_ns(self):
        return int(self.t * 1e9)

    def time(self):
        return self.t


class DirectSender(D.SoundMapSender):
    """SoundMapSender that hands its messages to the overlay instead of a UDP socket."""
    def __init__(self, overlay, args):
        super().__init__("127.0.0.1:9", args)
        self.overlay = overlay

    def _send(self, kind, index, fields, doa=None, W=None):
        msg = {"v": 1, "type": kind, "idx": int(index), "geom": self.geom, "lag": 0.0, **fields}
        if W is not None:
            g = doa.gcc(W, self.max_lag, self.up).astype("<f2")
            import base64
            msg.update(fs=float(doa.fs), up=self.up, k=(g.shape[1] - 1) // 2,
                       gcc=base64.b64encode(g.tobytes()).decode())
        self.overlay.feed(msg)
        self.sent += 1


def heat_frames(take, t0, t1, fps=30, pre=3.0):
    """Yields (video_time, heat 0..1 (gh, gw)) for every frame from t0 to t1 (video seconds)."""
    info = json.load(open(os.path.join(TAKES, take, "info.json")))
    off = info["video_t0"] - info["audio_t0"]          # audio time = video time + off
    head = info.get("audio_head", {})
    x, fs = D.read_wav(os.path.join(TAKES, take, "deck_3ch.wav"))
    args = argparse.Namespace(radius=head.get("radius", 0.1502), mics=head.get("mics", [330, 210, 90]),
                              range=1.0, cal=None, nfft=1024, window=40.0, beta=0.7, fmin=300.0,
                              fmax=7000.0, gate=8.0, rise=6.0, map_weighting="bin")
    clock = FakeTime()
    SO.time = clock
    ov = SO.SoundOverlay(port=0, angle_port=0, rotation_fn=lambda: 180)   # Pi turns the picture 180
    det = D.make_detector(args, fs, head.get("adc_rate", 3 * fs), (x.min(axis=1), x.max(axis=1)))
    det.tap = DirectSender(ov, args)
    a0 = max(0, int((t0 + off - pre) * fs))           # start early: floors and smoothing settle
    a = a0
    frame_t = t0
    while frame_t <= t1:
        want = int((frame_t + off) * fs)
        while a < want:
            n = min(det.hop, want - a)
            clock.t = 1000.0 + a / fs
            det.feed(x[:, a:a + n])
            a += n
        clock.t = 1000.0 + want / fs
        snap = ov.snapshot()
        if snap.get("map"):
            import base64
            m = np.frombuffer(base64.b64decode(snap["map"]), np.uint8).reshape(snap["h"], snap["w"])
            yield frame_t, m.astype(np.float32) / 255
        else:
            yield frame_t, None
        frame_t += 1.0 / fps


def draw_heat(rgb, heat, lut, thr=0.25, opacity=1.0):
    """The page's 'heat' style over one frame (rgb uint8 HxWx3)."""
    import cv2
    if heat is None:
        return rgb
    H, W = rgb.shape[:2]
    v = cv2.resize(heat, (W, H), interpolation=cv2.INTER_CUBIC).clip(0, 1)
    col = lut[np.clip((v * 255).round().astype(int), 0, 255)]
    alpha = np.clip((v * 255 - thr * 255) / 114.75, 0, 1) * 0.72 * opacity
    alpha = np.where(v * 255 < thr * 255, 0, alpha)[..., None]
    return (rgb * (1 - alpha) + col * alpha).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("take")
    ap.add_argument("t0", type=float, help="video seconds")
    ap.add_argument("t1", type=float)
    ap.add_argument("out")
    ap.add_argument("--sheet", action="store_true", help="contact sheet, one frame per --every s")
    ap.add_argument("--every", type=float, default=2.0)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    a = ap.parse_args()
    import cv2
    lut = inferno_lut()
    cap = cv2.VideoCapture(os.path.join(TAKES, a.take, "camera.mp4"))
    cap.set(cv2.CAP_PROP_POS_MSEC, a.t0 * 1000)
    fps = 30
    if a.sheet:
        tiles = []
        nxt = a.t0
        for t, heat in heat_frames(a.take, a.t0, a.t1, fps):
            ok, fr = cap.read()
            if not ok:
                break
            if t + 1e-6 >= nxt:
                img = draw_heat(fr[..., ::-1], heat, lut)
                img = cv2.resize(img, (320, 240))
                cv2.putText(img, f"{t:.0f}s", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
                tiles.append(img)
                nxt += a.every
        cols = 8
        while len(tiles) % cols:
            tiles.append(np.zeros_like(tiles[0]))
        rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
        cv2.imwrite(a.out, np.vstack(rows)[..., ::-1])
        return
    # 4:3 picture -> 16:9: keep the width, crop the height around the middle (a little high)
    W, H = a.width, a.height
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "16",
                          "-preset", "medium", "-pix_fmt", "yuv420p", a.out], stdin=subprocess.PIPE)
    for t, heat in heat_frames(a.take, a.t0, a.t1, fps):
        ok, fr = cap.read()
        if not ok:
            break
        img = draw_heat(fr[..., ::-1], heat, lut)
        h, w = img.shape[:2]
        ch = int(round(w * H / W))
        y0 = int((h - ch) * 0.45)
        img = cv2.resize(np.ascontiguousarray(img[y0:y0 + ch]), (W, H), interpolation=cv2.INTER_AREA)
        p.stdin.write(img.tobytes())
    p.stdin.close()
    p.wait()


if __name__ == "__main__":
    main()
