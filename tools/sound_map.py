#!/usr/bin/env python3
"""Sound map: where the sounds around the rig come from, seen from above, with
the camera's direction as 0 deg.

    python3 tools/sound_map.py                    live map from the Feather (USB)
    python3 tools/sound_map.py --save             same, saves recordings/soundmap_<time>.png + .json at the end
    python3 tools/sound_map.py --record           same, also saves the raw audio (as doa_live.py --record)
    python3 tools/sound_map.py --replay FILE.wav  map of a 3-channel recording
    python3 tools/sound_map.py --source tcp:5800  stream forwarded by the Pi (software/mics)

Bearings: 0 deg = straight ahead of the camera, counted clockwise seen from
above, from -180 to +180. So +60 deg is ahead and to the camera's right, -90 deg
is to its left, 180 deg is behind it. doa_live.py prints the deck frame instead
(counterclockwise from +x, camera at 270 deg): camera bearing = 270 - deck angle.

Geometry, mic wiring and the direction finding itself come from doa_live.py
(same options, same defaults): the upper deck, mics on r = 150.2 mm, A0 at -60
(ahead left), A1 at +60 (ahead right), A2 at 180 (behind). It is the deck's own
frame: when the servo turns the deck, the map turns with it.

Two layers:
  - Events (dots): each sound onset doa_live's detector finds (claps, knocks,
    words), with the direction of its direct sound. Newest on the rim; they
    move inward and fade over --memory seconds.
  - Sound by direction (bars, 5 deg each): every 21 ms frame that is --rose-gate
    dB above the noise floor adds its strongest direction, weighted by how far
    above the floor it is. Steady sources (speech, music, a fan) show up here
    even when they have no sharp onsets. It halves every --half-life seconds
    (0 = keep everything). Frames are noisier than events: echoes from walls
    smear them, so read the bars as "mostly from here", not as exact bearings.

Dot size = how far the sound rose above the noise floor. Room noise and speech
far away give small dots (8-11 dB), claps big ones (15-40 dB). In a loud room,
raise --gate (dB above the floor for an event, default 8) to 12-15 so only clear
sounds count.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import numpy as np

import doa_live as d

BAR_DEG = 5
SIDES = ["ahead", "ahead right", "right", "behind right", "behind", "behind left", "left", "ahead left"]
# colours: validated categorical slots 1-2 (blue, orange) on a white surface; orange
# is below 3:1 contrast, so every event is also listed as text next to the map
BLUE, ORANGE = "#257de0", "#f47230"
INK, INK2, GRID, FOV = "#191919", "#666666", "#e7e7e7", "#efefef"


def cam_bearing(deck_deg):
    """Deck-frame angle (CCW from +x) -> camera bearing (clockwise from the camera), -180 < b <= 180."""
    b = (d.CAMERA_DEG - np.asarray(deck_deg, float)) % 360.0
    return np.where(b > 180.0, b - 360.0, b) + 0.0          # + 0.0: no "-0.0"


def side(b):
    return SIDES[int(((b % 360) + 22.5) // 45) % 8]


class SoundMap:
    """What the map shows: events and the sound-by-direction histogram (1 deg bins,
    index = camera bearing mod 360)."""

    def __init__(self, half_life, rose_gate, min_conf):
        self.half_life, self.rose_gate, self.min_conf = half_life, rose_gate, min_conf
        self.rose = np.zeros(360)
        self.events = []

    def add_frame(self, deck_deg, conf, above_db, dt):
        if self.half_life:
            self.rose *= 0.5 ** (dt / self.half_life)
        if above_db >= self.rose_gate and conf >= self.min_conf:
            self.rose[int(round(float(cam_bearing(deck_deg)))) % 360] += above_db * dt

    def add_event(self, t, hit):
        ev = dict(t=round(float(t), 3), bearing=round(float(cam_bearing(hit.angle)), 1) + 0.0,
                  conf=round(float(hit.conf), 2), snr_db=round(float(hit.snr), 1), clipped=bool(hit.clipped))
        self.events.append(ev)
        return ev

    def bars(self):
        """Rose summed into BAR_DEG bars centred on 0, 5, 10, ... deg."""
        r = np.roll(self.rose, BAR_DEG // 2)
        return r.reshape(-1, BAR_DEG).sum(1)


def fmt_event(ev):
    return (f"{ev['t']:8.3f} s   {ev['bearing']:+6.1f} deg  {side(ev['bearing']):12s}  "
            f"conf {ev['conf']:4.2f}   +{ev['snr_db']:4.1f} dB" + ("   CLIPPED" if ev["clipped"] else ""))


class Feeder:
    """Runs doa_live's detector hop by hop and fills the map."""

    def __init__(self, args, fs, adc_rate, rails, smap):
        self.det = d.make_detector(args, fs, adc_rate, rails)
        self.fs, self.smap, self.hop = fs, smap, self.det.hop

    def feed(self, x):
        """x: (3, hop) samples. Returns the new events."""
        srp, hits = self.det.feed(x)
        if srp is not None:
            ang, conf = self.det.frame_doa.peak(srp)
            self.smap.add_frame(ang, conf, self.det.levels[-1] - self.det.floor, self.hop / self.fs)
        return [self.smap.add_event(h.index / self.fs, h) for h in hits]


class MapView:
    def __init__(self, args, title):
        import matplotlib.pyplot as plt
        from matplotlib.patches import Patch
        from matplotlib.lines import Line2D
        self.plt, self.memory = plt, args.memory
        self.fig = fig = plt.figure("Sound map", figsize=(11, 7.4), facecolor="white")
        ax = self.ax = fig.add_axes([0.02, 0.07, 0.62, 0.80], projection="polar")
        ax.set_theta_zero_location("N")              # camera at the top
        ax.set_theta_direction(-1)                   # clockwise, seen from above
        ax.set_ylim(0, 1.3)
        ax.set_yticks([])
        ax.spines["polar"].set_visible(False)
        ticks = np.arange(0, 360, 30)
        ax.set_xticks(np.deg2rad(ticks))
        ax.set_xticklabels([f"{t if t <= 180 else t - 360:+d}°".replace("+0°", "0°").replace("+180°", "180°")
                            for t in ticks], color=INK2, fontsize=9)
        ax.grid(color=GRID, lw=0.8)
        ax.tick_params(pad=2)
        # camera view, about +-50 deg (cad/upper-deck/README.md)
        th = np.deg2rad(np.linspace(-50, 50, 50))
        ax.fill_between(th, 0, 1.06, color=FOV, zorder=0, lw=0)
        ax.plot(0, 1.17, marker="^", ms=11, color=INK, zorder=4, clip_on=False)
        ax.annotate("camera", (0, 1.17), xytext=(10, -3), textcoords="offset points", color=INK, fontsize=9)
        for k, a in enumerate(cam_bearing(args.mics)):
            ax.plot(np.deg2rad(a), 1.17, marker="s", ms=8, color=INK, zorder=4, clip_on=False)
            ax.annotate(f"A{k}", (np.deg2rad(a), 1.17), xytext=(9, 4), textcoords="offset points",
                        color=INK, fontsize=9)
        centres = np.deg2rad(np.arange(0, 360, BAR_DEG))
        self.bars = ax.bar(centres, np.zeros(len(centres)), width=np.deg2rad(BAR_DEG), bottom=0,
                           color=BLUE, edgecolor="white", lw=1.0, alpha=0.9, zorder=2)
        self.dots = ax.scatter([], [], s=[], zorder=5, edgecolors="white", linewidths=1.0)
        self.last_line, = ax.plot([], [], color=ORANGE, lw=2, zorder=4)
        fig.text(0.03, 0.95, title, fontsize=13, color=INK, weight="bold")
        fig.text(0.03, 0.915, "Seen from above. 0° = camera direction, + = clockwise (camera's right).",
                 fontsize=9.5, color=INK2)
        self.status = fig.text(0.03, 0.025, "", fontsize=9.5, color=INK2)
        fig.text(0.67, 0.86, "Events (newest first)", fontsize=10.5, color=INK, weight="bold")
        self.table = fig.text(0.67, 0.835, "", fontsize=9, color=INK, family="monospace", va="top")
        self.n_rows = -1
        fig.legend(handles=[Patch(color=BLUE, alpha=0.9, label="sound by direction (frames)"),
                            Line2D([], [], ls="", marker="o", color=ORANGE, ms=8,
                                   label=f"events, newest on the rim (last {args.memory:g} s)"),
                            Patch(color=FOV, label="camera view, about ±50°")],
                   loc="lower left", bbox_to_anchor=(0.66, 0.06), frameon=False, fontsize=9,
                   labelcolor=INK)

    def update(self, smap, now, status=""):
        b = smap.bars()
        top = b.max()
        for bar, h in zip(self.bars, b / top if top > 0 else b):
            bar.set_height(h)
        recent = [e for e in smap.events if now - e["t"] <= self.memory]
        if recent:
            age = np.array([now - e["t"] for e in recent]) / self.memory
            th = np.deg2rad([e["bearing"] for e in recent])
            self.dots.set_offsets(np.c_[th, 1.0 - 0.8 * age])
            rgba = np.tile(np.array([0xf4, 0x72, 0x30, 255]) / 255.0, (len(recent), 1))
            rgba[:, 3] = 1.0 - 0.75 * age
            self.dots.set_facecolors(rgba)
            # size by level above the noise floor: room noise (8-11 dB) small, claps (15-40 dB) big
            self.dots.set_sizes(np.clip(10 * (np.array([e["snr_db"] for e in recent]) - 6), 20, 250))
            last = recent[-1]
            self.last_line.set_data([0, np.deg2rad(last["bearing"])], [0, 1.0 - 0.8 * age[-1]])
        else:
            self.dots.set_offsets(np.empty((0, 2)))
            self.last_line.set_data([], [])
        if len(smap.events) != self.n_rows:                 # text is slow to draw: only when new
            self.n_rows = len(smap.events)
            rows = [f"{e['t']:7.1f} s  {e['bearing']:+6.1f}°  {side(e['bearing'])}"
                    + ("  clipped" if e["clipped"] else "") for e in reversed(smap.events[-22:])]
            self.table.set_text("\n".join(rows) if rows else "none yet: clap, snap or talk")
        self.status.set_text(status)

    def alive(self):
        return self.plt.fignum_exists(self.fig.number)


def save(path_base, smap, args, source, view=None):
    os.makedirs(os.path.dirname(os.path.abspath(path_base)), exist_ok=True)
    out = dict(created=datetime.now().isoformat(timespec="seconds"), source=source,
               convention="bearing_deg: 0 = camera direction, clockwise seen from above, -180..180",
               geometry=dict(radius_m=args.radius, mics_deck_deg=args.mics,
                             mics_bearing_deg=[round(float(b), 1) for b in cam_bearing(args.mics)],
                             camera_deck_deg=d.CAMERA_DEG),
               half_life_s=args.half_life, events=smap.events,
               rose=dict(bin_deg=1, first_bin_deg=0, values=[round(float(v), 4) for v in smap.rose]))
    with open(path_base + ".json", "w") as f:
        json.dump(out, f, indent=1)
    msg = os.path.relpath(path_base + ".json")
    if view:
        view.fig.savefig(path_base + ".png", dpi=130)
        msg += " and .png"
    print(f"saved {msg}")


def save_base(args, default):
    return args.save or default


def cmd_replay(args):
    x, fs = d.read_wav(args.replay)
    meta = d.read_meta(args.replay, fs)
    smap = SoundMap(args.half_life, args.rose_gate, args.min_conf)
    fd = Feeder(args, fs, meta["adc_rate"], (x.min(axis=1), x.max(axis=1)), smap)
    for a in range(0, x.shape[1] - fd.hop + 1, fd.hop):
        for ev in fd.feed(x[:, a:a + fd.hop]):
            print(fmt_event(ev))
    dur = x.shape[1] / fs
    print(f"{args.replay}: {dur:.1f} s, {len(smap.events)} events")
    view = None
    if not args.no_plot:
        args.memory = max(args.memory, dur)          # show every event of the recording
        view = MapView(args, f"Sound map: {os.path.basename(args.replay)}")
        view.update(smap, dur, f"{len(smap.events)} events in {dur:.1f} s")
    if args.save is not None:
        save(save_base(args, os.path.splitext(args.replay)[0] + "_map"), smap, args, args.replay, view)
    if view:
        view.plt.show()


def cmd_live(args):
    st = d.open_stream(args, record=args.record is not None)
    st.start()
    st.wait_ready()
    rails = (np.zeros(d.NCH), np.full(d.NCH, float(d.ADC_MAX)))
    smap = SoundMap(args.half_life, args.rose_gate, args.min_conf)
    fd = Feeder(args, st.rate, st.adc_rate, rails, smap)
    done = st.total
    fd.det.reset(done)
    print(f"{st.rate:.2f} Hz, mics on r = {args.radius * 1000:.1f} mm at "
          + ", ".join(f"A{k} {b:+.0f}" for k, b in enumerate(cam_bearing(args.mics)))
          + " deg from the camera")
    view = None if args.no_plot else MapView(args, "Sound map")
    if view:
        view.plt.show(block=False)
    print("listening - clap, snap or talk around the rig (Ctrl+C or close the window to stop)")
    t_start, t_draw, n_drawn = time.time(), 0.0, -1
    try:
        while not args.seconds or time.time() - t_start < args.seconds:
            if st.error:
                print(st.error)
                break
            if st.total - done > st.ring.shape[1] // 2:    # fell far behind: skip ahead
                done = st.total - fd.hop
                fd.det.reset(done)
            while st.total - done >= fd.hop:
                x = st.read(done, done + fd.hop)
                done += fd.hop
                if x is None:                               # gap in the stream
                    fd.det.reset(done)
                    continue
                for ev in fd.feed(x):
                    print(fmt_event(ev), flush=True)
            if view:
                if not view.alive():
                    break
                # redraw on a new sound, else 5x a second: a full redraw of the polar
                # plot takes tens of ms, 20x a second made the window lag
                if len(smap.events) != n_drawn or time.time() - t_draw > 0.2:
                    t_draw, n_drawn = time.time(), len(smap.events)
                    view.update(smap, done / st.rate,
                                f"{done / st.rate:.0f} s   {len(smap.events)} events   "
                                f"noise floor {fd.det.floor or 0:.0f} dB   gaps {st.gaps}")
                    view.fig.canvas.draw_idle()
                view.fig.canvas.flush_events()
                time.sleep(0.01)
            else:
                time.sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        st.close()
        print(f"{len(smap.events)} events, gaps {st.gaps} ({st.dropped} frames dropped)")
        if args.record is not None:
            d.save_recording(args.record or os.path.join(
                d.RECORDINGS, datetime.now().strftime("doa_%Y%m%d_%H%M%S.wav")), st)
        if args.save is not None:
            base = save_base(args, os.path.join(
                d.RECORDINGS, datetime.now().strftime("soundmap_%Y%m%d_%H%M%S")))
            save(base, smap, args, args.source or "feather usb", view if view and view.alive() else None)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    d.add_common_args(p)
    p.add_argument("--memory", type=float, default=30.0, help="seconds an event stays on the map")
    p.add_argument("--half-life", type=float, default=60.0,
                   help="the direction bars halve every N s (0 = keep everything)")
    p.add_argument("--rose-gate", type=float, default=6.0,
                   help="dB above the noise floor a frame needs to count in the bars")
    p.add_argument("--min-conf", type=float, default=0.15,
                   help="SRP peak a frame needs to count in the bars (0..1; real claps reach 0.2-0.4)")
    p.add_argument("--save", nargs="?", const="", metavar="PATH",
                   help="save the map at the end: PATH.json (+ PATH.png); default recordings/soundmap_<time>")
    p.add_argument("--record", nargs="?", const="", metavar="FILE.wav",
                   help="also save the raw audio (default recordings/doa_<time>.wav)")
    p.add_argument("--replay", metavar="FILE.wav", help="build the map from a 3-channel recording")
    p.add_argument("--no-plot", action="store_true", help="print the events only")
    p.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = Ctrl+C)")
    args = p.parse_args()
    if args.replay:
        cmd_replay(args)
    else:
        cmd_live(args)


if __name__ == "__main__":
    main()
