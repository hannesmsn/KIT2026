#!/usr/bin/env python3
"""Distance map: direction AND distance of each sound, the distance from the
level differences between the 3 mics. A quick test tool, not a final method.

    python3 tools/dist_map.py --calibrate         first: match the 3 mics' gains (see below)
    python3 tools/dist_map.py                     live map from the Feather (USB)
    python3 tools/dist_map.py --record            same, also saves the raw audio for --replay
    python3 tools/dist_map.py --replay FILE.wav   map of a 3-channel recording

Map: seen from above, camera = 0 deg at the top, clockwise (as tools/sound_map.py),
the radius is the distance from the deck's centre in m. The rig is drawn to scale.

How:
  1. Direction from the arrival-time differences (doa_live.py's detector, SRP-PHAT).
  2. Level of the direct sound at each mic: energy in the --fmin..--fmax band in
     the first --direct-ms after the onset, room noise subtracted (the "direct"
     cue of tools/dist_compare.py). Later echoes are left out: they come from
     everywhere and even the levels out.
  3. Distance: the mics are at different distances from the source, so the
     nearest one is loudest (free field: -20 log10(distance)). For the measured
     direction, the tool tries every distance from 0.18 to 8 m and keeps the one
     whose predicted level pattern fits the measured one best. The bar on each
     dot is the range that still fits the levels within their errors: --sigma
     per mic plus the room noise, so quiet sounds get longer bars.

The difference between the nearest and the farthest mic is small: 4.5 dB at
0.5 m, 2.1 dB at 1 m, 1.0 dB at 2 m, 0.7 dB at 3 m. So:
  - Calibrate first. The SEN0487 boards differ in gain by a few dB, more than
    the whole effect. --calibrate: snap your fingers (or tap a pen) 30-50 cm
    straight above the middle of the deck, about once a second. That spot is the
    same distance from all 3 mics, so any level difference there is gain. It
    saves recordings/level_cal.json, which the map loads by default. Calibrate
    again after moving or replacing a mic.
  - Expect it to work up to about 1-1.5 m. Further out, every source looks far.
  - Clipped sounds (CLIPPED) have no valid level: snap or clap softer, or further away.
  - It assumes the source is at the height of the mics. A source well above or
    below reaches all mics at more similar distances, so it looks further away.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import numpy as np

import doa_live as d
from sound_map import FOV, GRID, INK, INK2, cam_bearing, side

CAL_PATH = os.path.join(d.RECORDINGS, "level_cal.json")
R_GRID = np.geomspace(0.18, 8.0, 500)
# dot colour = loudness (dB above the room noise): one hue, light = quiet, dark = loud
# (blue ramp steps 250-700 of the dataviz reference palette; 250 is the lightest that
# stays visible on white)
LOUD_RAMP = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#0f4a96", "#0e3d7e"]
LOUD_DB = (8.0, 40.0)                      # detector gate .. a hard clap close by


def load_cal(path):
    try:
        with open(path) as f:
            cal = json.load(f)
        return np.asarray(cal["gains_db"], float), float(cal.get("spread_db", 0.0))
    except FileNotFoundError:
        return None, 0.0


class Ranger:
    """Detector + per-mic direct-sound levels + distance fit."""

    def __init__(self, args, fs, adc_rate, rails, gains):
        self.det = d.make_detector(args, fs, adc_rate, rails)
        self.fs, self.hop, self.args = fs, self.det.hop, args
        self.gains = np.zeros(3) if gains is None else gains
        self.n_noise = int(0.060 * fs)            # noise estimate: 60..5 ms before the onset
        self.n_pre = int(0.001 * fs)
        self.n_dir = int(args.direct_ms / 1000 * fs)
        self.n_tail = int(0.020 * fs)             # margin so the band-pass doesn't wrap into the window
        self.pos = d.mic_positions(args.radius, args.mics)

    def levels(self, seg, deck_deg, off=None):
        """seg: (3, n) from n_noise before the onset (= arrival at the first mic).
        Direct-sound level per mic (dB), noise subtracted, and the direct-to-noise
        ratio of the weakest mic (dB). Each mic's window starts at its own arrival
        (off: samples after the first mic; default from the bearing, for a source in
        the plane of the mics): the far mics hear the sound up to 0.76 ms later, and a
        shared window would cut off the start of their sound and make them too quiet."""
        y = d.bandpass(np.asarray(seg, float), self.fs, self.args.fmin, self.args.fmax)
        noise = y[:, :self.n_noise - int(0.005 * self.fs)]
        npow = (noise ** 2).mean(axis=1)
        if off is None:
            a = np.deg2rad(deck_deg)
            t = d.arrival_times(self.pos, np.array([[np.cos(a), np.sin(a)]]), self.args.range)[0]
            off = np.round((t - t.min()) * self.fs).astype(int)
            if self.args.calibrate:          # snaps from above reach all mics at once
                off[:] = 0
        n = self.n_pre + self.n_dir
        w = np.stack([y[m, self.n_noise - self.n_pre + off[m]:][:n] for m in range(3)])
        e = (w ** 2).sum(axis=1)
        sig = np.maximum(e - npow * n, 0.1 * npow * n + 1e-12)   # no sound above the noise: -10 dB, not -inf
        nsr = npow * n / sig                                     # noise / direct sound, per mic
        return 10 * np.log10(sig), float(-10 * np.log10(nsr.max() + 1e-12)), nsr

    def level_sigma(self, nsr):
        """Level error per mic (dB): --sigma (gain and room) plus the room noise in the
        window. Noise energy over a window of bandwidth B and length T scatters by about
        1/sqrt(BT) of itself, and the noise x sound cross term by 2 sqrt(S N / BT)."""
        bt = (self.args.fmax - self.args.fmin) * (self.n_pre + self.n_dir) / self.fs
        noise_db = 4.34 * np.sqrt((nsr ** 2 + 4 * nsr) / bt)
        return np.sqrt(self.args.sigma ** 2 + noise_db ** 2)

    def fit(self, rel, deck_deg, sig):
        """rel: gain-corrected levels (dB), sig: their errors (dB). Best distance (the
        source's own loudness is a free offset) and the range that fits within 1 sigma."""
        a = np.deg2rad(deck_deg)
        src = R_GRID[:, None] * np.array([np.cos(a), np.sin(a)])
        p = -20 * np.log10(np.linalg.norm(src[:, None, :] - self.pos[None], axis=2))
        w = 1.0 / sig ** 2
        dl = rel[None] - p
        dl -= (dl * w).sum(axis=1, keepdims=True) / w.sum()
        chi = (dl ** 2 * w).sum(axis=1)
        k = int(np.argmin(chi))
        ok = R_GRID[chi <= chi[k] + 1.0]
        return float(R_GRID[k]), float(ok.min()), float(ok.max()), float(np.sqrt(chi[k] / 3))

    def feed(self, x, read):
        """x: (3, hop) next samples; read(a, b) returns samples [a, b) or None. Returns new events."""
        _, hits = self.det.feed(x)
        out = []
        for h in hits:
            seg = read(h.index - self.n_noise, h.index + self.n_dir + self.n_tail)
            if seg is None:
                continue
            L, dnr, nsr = self.levels(seg, h.angle)
            rel = L - self.gains
            ev = dict(t=round(h.index / self.fs, 3), bearing=round(float(cam_bearing(h.angle)), 1) + 0.0,
                      conf=round(float(h.conf), 2), snr_db=round(float(h.snr), 1), dnr_db=round(dnr, 1),
                      clipped=bool(h.clipped), levels_db=[round(float(v), 2) for v in L],
                      rel_db=[round(float(v), 2) for v in rel - rel.mean()], dist=None)
            if not h.clipped and dnr >= self.args.min_dnr:
                ev["dist"], ev["lo"], ev["hi"], ev["resid_db"] = self.fit(rel, h.angle, self.level_sigma(nsr))
            out.append(ev)
        return out


def fmt_event(ev, max_range, deg="°", compact=False):
    lv = " ".join(f"{v:+5.1f}" for v in ev["rel_db"])
    if ev["clipped"]:
        dist = "CLIPPED"
    elif ev["dist"] is None:
        dist = "too quiet"
    else:
        far = ev["dist"] >= R_GRID[-1] * 0.99
        dist = (f"> {max_range:g} m (far)" if far or ev["dist"] > max_range else
                f"{ev['dist']:4.2f} m {ev['lo']:.2f}-{ev['hi']:.2f}")
    if compact:
        return f"{ev['t']:6.1f} s {ev['bearing']:+6.1f}{deg} {dist:17s} {lv}"
    return f"{ev['t']:8.2f} s  {ev['bearing']:+6.1f}{deg}  {dist:20s}  A0 A1 A2 {lv} dB"


class MapView:
    def __init__(self, args, title, calibrated):
        import matplotlib.pyplot as plt
        from matplotlib.cm import ScalarMappable
        from matplotlib.colors import LinearSegmentedColormap, Normalize
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        self.cmap = LinearSegmentedColormap.from_list("loudness", LOUD_RAMP)
        self.norm = Normalize(*LOUD_DB, clip=True)
        self.plt, self.memory, self.rmax = plt, args.memory, args.max_range
        self.fig = fig = plt.figure("Distance map", figsize=(11.5, 7.6), facecolor="white")
        ax = self.ax = fig.add_axes([0.02, 0.07, 0.6, 0.8], projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(-1)
        ax.set_ylim(0, self.rmax * 1.04)
        ticks = np.arange(0, 360, 30)
        ax.set_xticks(np.deg2rad(ticks))
        ax.set_xticklabels([f"{t if t <= 180 else t - 360:+d}°".replace("+0°", "0°").replace("+180°", "180°")
                            for t in ticks], color=INK2, fontsize=9)
        rings = [v for v in (0.5, 1, 1.5, 2, 3, 4, 5, 6, 8) if v <= self.rmax]
        ax.set_yticks(rings)
        ax.set_yticklabels([f"{v:g} m" for v in rings], color=INK2, fontsize=8)
        ax.set_rlabel_position(-112)
        ax.grid(color=GRID, lw=0.8)
        ax.spines["polar"].set_color(GRID)
        th = np.deg2rad(np.linspace(-50, 50, 50))
        ax.fill_between(th, 0, self.rmax * 1.04, color=FOV, zorder=0, lw=0)
        for k, a in enumerate(cam_bearing(args.mics)):         # rig to scale
            ax.plot(np.deg2rad(a), args.radius, "s", ms=6, color=INK, zorder=4)
            ax.annotate(f"A{k}", (np.deg2rad(a), args.radius), xytext=(5, 3), textcoords="offset points",
                        fontsize=8, color=INK)
        ax.plot(0, 0.03, "^", ms=7, color=INK, zorder=4)
        self.bars = ax.plot([], [], color=INK2, lw=1.0, alpha=0.5, zorder=3)[0]
        self.dots = ax.scatter([], [], s=80, zorder=5, edgecolors="white", linewidths=1.0)
        self.far = ax.scatter([], [], s=60, marker="o", facecolors="none", lw=1.8, zorder=5)
        self.clip = ax.scatter([], [], s=50, marker="x", color=INK2, zorder=5)
        self.quiet = ax.scatter([], [], s=25, marker="o", color=INK2, alpha=0.6, zorder=5)
        self.n_rows = -1
        fig.text(0.03, 0.95, title, fontsize=13, color=INK, weight="bold")
        fig.text(0.03, 0.915, "Seen from above. 0° = camera, + = clockwise. Radius = distance from the "
                 "deck centre, from the level differences between the mics.", fontsize=9.5, color=INK2)
        if not calibrated:
            fig.text(0.03, 0.885, "NOT CALIBRATED: run  python tools/dist_map.py --calibrate  first; "
                     "distances are off until then.", fontsize=9.5, color="#dc3c3d", weight="bold")
        self.status = fig.text(0.03, 0.025, "", fontsize=9.5, color=INK2)
        fig.text(0.64, 0.86, "Events (newest first)", fontsize=10.5, color=INK, weight="bold")
        fig.text(0.64, 0.835, "    time bearing distance, range   A0    A1    A2 dB", fontsize=8,
                 color=INK2, family="monospace", va="top")
        self.table = fig.text(0.64, 0.81, "", fontsize=8, color=INK, family="monospace", va="top")
        cax = fig.add_axes([0.645, 0.235, 0.27, 0.018])
        cb = fig.colorbar(ScalarMappable(self.norm, self.cmap), cax=cax, orientation="horizontal")
        cb.outline.set_visible(False)
        cb.ax.tick_params(colors=INK2, labelsize=8, length=2)
        cb.ax.xaxis.set_label_position("top")
        cb.set_label("dot colour = loudness, dB above the room noise", color=INK2, fontsize=9)
        fig.legend(handles=[Line2D([], [], ls="", marker="o", color=LOUD_RAMP[2], ms=8,
                                   label=f"sound at its distance, fades over {self.memory:g} s"),
                            Line2D([], [], color=INK2, lw=1.0, alpha=0.6, label="distances that still fit"),
                            Line2D([], [], ls="", marker="o", mfc="none", mec=LOUD_RAMP[2], ms=8,
                                   label=f"further than {self.rmax:g} m"),
                            Line2D([], [], ls="", marker="x", color=INK2, ms=7, label="clipped: no level"),
                            Line2D([], [], ls="", marker="o", color=INK2, alpha=0.6, ms=5,
                                   label="too quiet for a distance: direction only"),
                            Patch(color=FOV, label="camera view, about ±50°")],
                   loc="lower left", bbox_to_anchor=(0.63, 0.05), frameon=False, fontsize=9, labelcolor=INK)

    def update(self, events, now, status=""):
        recent = [e for e in events if now - e["t"] <= self.memory]
        near = [e for e in recent if e["dist"] is not None and e["dist"] <= self.rmax]
        far = [e for e in recent if e["dist"] is not None and e["dist"] > self.rmax]
        bad = [e for e in recent if e["dist"] is None and e["clipped"]]
        quiet = [e for e in recent if e["dist"] is None and not e["clipped"]]
        if near:
            th = np.deg2rad([e["bearing"] for e in near])
            age = np.array([now - e["t"] for e in near]) / self.memory
            self.dots.set_offsets(np.c_[th, [e["dist"] for e in near]])
            rgba = self.cmap(self.norm([e["snr_db"] for e in near]))
            rgba[:, 3] = 1.0 - 0.9 * age
            self.dots.set_facecolors(rgba)
            xs, ys = [], []
            for t_, e in zip(th, near):
                xs += [t_, t_, np.nan]
                ys += [e["lo"], min(e["hi"], self.rmax * 1.04), np.nan]
            self.bars.set_data(xs, ys)
        else:
            self.dots.set_offsets(np.empty((0, 2)))
            self.bars.set_data([], [])
        rim = self.rmax * 1.0
        self.far.set_offsets(np.c_[np.deg2rad([e["bearing"] for e in far]), [rim] * len(far)]
                             if far else np.empty((0, 2)))
        if far:
            rgba = self.cmap(self.norm([e["snr_db"] for e in far]))
            rgba[:, 3] = 1.0 - 0.9 * np.array([now - e["t"] for e in far]) / self.memory
            self.far.set_edgecolors(rgba)
        self.clip.set_offsets(np.c_[np.deg2rad([e["bearing"] for e in bad]), [rim] * len(bad)]
                              if bad else np.empty((0, 2)))
        self.quiet.set_offsets(np.c_[np.deg2rad([e["bearing"] for e in quiet]), [rim] * len(quiet)]
                               if quiet else np.empty((0, 2)))
        if len(events) != self.n_rows:                      # text is slow to draw: only when new
            self.n_rows = len(events)
            rows = [fmt_event(e, self.rmax, compact=True) for e in reversed(events[-24:])]
            self.table.set_text("\n".join(rows) if rows else "none yet: snap, clap or tap")
        self.status.set_text(status)

    def alive(self):
        return self.plt.fignum_exists(self.fig.number)


def usable_snaps(events):
    """Snaps the calibration uses: not clipped, 8 dB above the noise on every mic. Quieter
    room sounds don't count, so they can't end the calibration early."""
    return [e for e in events if not e["clipped"] and e["dnr_db"] >= 8]


def finish_calibration(events, path):
    ok = usable_snaps(events)
    if len(ok) < 3:
        sys.exit(f"only {len(ok)} usable snaps (not clipped, 8 dB above the noise): try again, "
                 "a bit louder but not clipping")
    L = np.array([e["levels_db"] for e in ok])
    rel = L - L.mean(axis=1, keepdims=True)
    gains = np.median(rel, axis=0)
    spread = float(np.median(np.abs(rel - gains)) * 1.4826)            # robust std per mic
    cal = dict(gains_db=[round(float(g), 2) for g in gains], spread_db=round(spread, 2), snaps=len(ok),
               created=datetime.now().isoformat(timespec="seconds"),
               how="snaps 30-50 cm above the deck centre (same distance to all mics), tools/dist_map.py --calibrate")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as f:
        json.dump(cal, f, indent=1)
    print(f"\ngains A0 A1 A2: {' '.join(f'{g:+.2f}' for g in gains)} dB  (spread {spread:.2f} dB per mic, "
          f"{len(ok)} snaps) -> {os.path.relpath(path)}")
    if spread > 1.0:
        print("spread over 1 dB: the snaps were not all from the same spot, or the room is loud. "
              "Distances beyond ~0.7 m won't be reliable; try again closer and quieter.")


def run(args):
    gains, spread = (None, 0.0) if args.calibrate else load_cal(args.cal_file)
    if args.sigma is None:
        args.sigma = max(0.5, spread) if gains is not None else 1.0
    if gains is None and not args.calibrate:
        print(f"NOT CALIBRATED ({os.path.relpath(args.cal_file)} missing): run with --calibrate first")
    elif gains is not None:
        print(f"gains A0 A1 A2: {' '.join(f'{g:+.2f}' for g in gains)} dB, sigma {args.sigma:.2f} dB")
    if args.calibrate:
        print(f"CALIBRATION: snap your fingers 30-50 cm straight above the middle of the deck, about once a "
              f"second, {args.calibrate} times.")

    if args.replay:
        x, fs = d.read_wav(args.replay)
        meta = d.read_meta(args.replay, fs)
        rails = (x.min(axis=1), x.max(axis=1))
        st, adc_rate = None, meta["adc_rate"]
    else:
        st = d.open_stream(args, record=args.record is not None)
        st.start()
        st.wait_ready()
        fs, adc_rate = st.rate, st.adc_rate
        rails = (np.zeros(d.NCH), np.full(d.NCH, float(d.ADC_MAX)))
    rg = Ranger(args, fs, adc_rate, rails, gains)
    events = []
    view = None
    if not args.no_plot and not args.calibrate:
        view = MapView(args, "Distance map" + (f": {os.path.basename(args.replay)}" if args.replay else ""),
                       gains is not None)

    def handle(evs):
        for ev in evs:
            events.append(ev)
            tag = ""
            if args.calibrate:
                tag = (f"   <- snap {len(usable_snaps(events))}/{args.calibrate}" if usable_snaps([ev]) else
                       "   (clipped: softer)" if ev["clipped"] else "   (not counted: too quiet)")
            print(fmt_event(ev, args.max_range, " deg") + tag, flush=True)

    if args.replay:
        N = x.shape[1]
        read = lambda a, b: x[:, a:b] if a >= 0 and b <= N else None
        for a in range(0, N - rg.hop + 1, rg.hop):
            handle(rg.feed(x[:, a:a + rg.hop], read))
            if args.calibrate and len(usable_snaps(events)) >= args.calibrate:
                break
        if args.calibrate:
            finish_calibration(events, args.cal_file)
        elif view:
            view.memory = max(view.memory, N / fs)
            view.update(events, N / fs, f"{len(events)} events in {N / fs:.1f} s")
            view.plt.show()
        return

    done = st.total
    rg.det.reset(done)
    if view:
        view.plt.show(block=False)
    print("listening - snap, clap or tap around the rig at different distances (Ctrl+C to stop)")
    t_start, t_draw, n_drawn = time.time(), 0.0, -1
    try:
        while not args.seconds or time.time() - t_start < args.seconds:
            if st.error:
                print(st.error)
                break
            if st.total - done > st.ring.shape[1] // 2:
                done = st.total - rg.hop
                rg.det.reset(done)
            while st.total - done >= rg.hop:
                xh = st.read(done, done + rg.hop)
                done += rg.hop
                if xh is None:
                    rg.det.reset(done)
                    continue
                handle(rg.feed(xh, st.read))
            if args.calibrate and len(usable_snaps(events)) >= args.calibrate:
                break
            if view:
                if not view.alive():
                    break
                # redraw on a new sound, else 4x a second for the fading: a full redraw
                # of the polar plot takes tens of ms, 20x a second made the window lag
                if len(events) != n_drawn or time.time() - t_draw > 0.25:
                    t_draw, n_drawn = time.time(), len(events)
                    view.update(events, done / st.rate, f"{done / st.rate:.0f} s   {len(events)} events   "
                                f"sigma {args.sigma:.2f} dB   gaps {st.gaps}")
                    view.fig.canvas.draw_idle()
                view.fig.canvas.flush_events()
                time.sleep(0.01)
            else:
                time.sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        st.close()
        if args.record is not None:
            d.save_recording(args.record or os.path.join(
                d.RECORDINGS, datetime.now().strftime("dist_%Y%m%d_%H%M%S.wav")), st)
    if args.calibrate:
        finish_calibration(events, args.cal_file)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    d.add_common_args(p)
    p.add_argument("--calibrate", nargs="?", type=int, const=12, default=0, metavar="N",
                   help="gain calibration from N snaps above the deck centre (default 12)")
    p.add_argument("--cal-file", default=CAL_PATH, help="gain calibration file (default recordings/level_cal.json)")
    p.add_argument("--direct-ms", type=float, default=4.0, help="ms of direct sound used for the level")
    p.add_argument("--sigma", type=float, default=None,
                   help="level error per mic in dB for the distance range (default: calibration spread, min 0.5)")
    p.add_argument("--min-dnr", type=float, default=3.0,
                   help="dB the direct sound must be above the noise on every mic to get a distance "
                        "(quieter sounds get a wider range bar anyway)")
    p.add_argument("--max-range", type=float, default=3.0, help="map radius in m")
    p.add_argument("--memory", type=float, default=10.0, help="seconds a dot fades out over")
    p.add_argument("--record", nargs="?", const="", metavar="FILE.wav",
                   help="also save the raw audio (default recordings/dist_<time>.wav)")
    p.add_argument("--replay", metavar="FILE.wav", help="build the map from a 3-channel recording")
    p.add_argument("--no-plot", action="store_true", help="print the events only")
    p.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = Ctrl+C)")
    run(p.parse_args())


if __name__ == "__main__":
    main()
