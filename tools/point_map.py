#!/usr/bin/env python3
"""3D point map: each sound as a point in space (bearing, elevation and
distance) from the 3 mics. A quick test tool, not a final method.

    python3 tools/point_map.py --calibrate         first: match the 3 mics' gains (as tools/dist_map.py)
    python3 tools/point_map.py                     live 3D map from the Feather (USB)
    python3 tools/point_map.py --record            same, also saves the raw audio for --replay
    python3 tools/point_map.py --save              same, saves recordings/pointmap_<time>.json + .png at the end
    python3 tools/point_map.py --replay FILE.wav   3D map of a 3-channel recording
    python3 tools/point_map.py --selftest          simulated claps at known spots, no hardware

Frame: the deck's, so it turns with the servo. y = the camera's direction,
x = the camera's right, z = up from the plane of the mics; the origin is the
deck's centre at mic height. Bearing as in tools/sound_map.py (0 deg = camera,
clockwise seen from above), elevation = degrees above the plane of the mics.
Drag the plot to turn it. Keys 1-4: 3D view, from above, from the right, from
behind the camera.

How:
  1. Bearing and elevation from the arrival-time differences: doa_live's
     SRP-PHAT, here over directions in 3D (1 deg steps, elevation 0-90 deg) and
     over distances from 0.2 to 8 m, because a close source bends the wavefront.
     3 mics give only 2 independent delays, and those fit a whole line of points:
     close and low, or further out and higher. (A close sound in the plane of the
     mics has smaller delays than a far one from the same direction, just like a
     far one from higher up.)
  2. Distance from the level differences between the mics: direct sound only,
     with tools/dist_map.py's gain calibration and --sigma. The rig stands on a
     table (--table: 11.6 cm below the mics, from the CAD), which reflects each
     sound 0.1-1 ms after the direct one, too soon to cut off. Direct and
     reflected sound interfere differently at each mic; in simulation that alone
     puts dist_map's free-field level model off by up to 2x. So the levels are
     fitted per frequency band (12 bands, the sound's own spectrum left free)
     with the reflection in the model, its strength fitted per sound ("refl",
     0-1).
  3. The interference depends on the height, so that fit also picks the
     elevation among those the delays allow. The delays stay in as a penalty, so
     without a reflection their elevation wins. The bar through a point shows the
     spots that still fit within the errors. Each sound also gets dist_map's
     free-field distance (dist_free) to compare; --table 0 maps that one instead.

Limits (why it is a test tool):
  - 3 mics always lie in one plane, and a plane is a mirror: a sound from below
    gives the same delays and levels as its mirror image above. Every point is
    drawn above the mics, so a tap on the table next to the rig shows up as far
    above the mics as the table is below them.
  - From the delays alone, elevation is coarse near the horizon: they change
    with cos(elevation), so 0 to about 15 deg look alike (the terminal prints the
    range the delays allow). The table's reflection narrows it down in
    simulation; whether that holds in a real room is what this tool is for.
  - The table model assumes a flat surface reaching past the reflection point
    (about halfway to the sound, for a sound at mic height). Walls echo later,
    mostly after the 5 ms of direct sound used; the deck and the mic posts are
    not modelled.
  - Distance works up to about 1-1.5 m, as in tools/dist_map.py; further out,
    every sound looks far. --selftest shows the best case: free field and on a
    hard table.
"""
import argparse
import json
import os
import time
from datetime import datetime

import numpy as np

import dist_map as dm
import doa_live as d
from sound_map import FOV, GRID, INK, INK2, cam_bearing

AZ = np.arange(0.0, 360.0, 1.0)            # deck-frame azimuths searched, deg (CCW from +x)
EL = np.arange(0.0, 90.5, 1.0)             # elevations searched, deg above the plane of the mics
R3 = np.geomspace(0.2, 8.0, 36)            # distances searched, m (11 % steps)
SUB = 4                                    # finer steps along the line for the level fit (2.7 %)
RF = np.geomspace(R3[0], R3[-1], (len(R3) - 1) * SUB + 1)
LR3, LRF = np.log(R3), np.log(RF)
W_RF = np.stack([np.interp(LRF, LR3, e) for e in np.eye(len(R3))], 1)   # R3 -> RF, linear in log
UP = 16                                    # cross-correlations sampled every 1/16 sample
NB = 12                                    # frequency bands of the table model's level fit
RHO = np.linspace(0.0, 1.0, 11)            # table reflection strengths tried (amplitude)
DCHI = 1.0                                 # chi2 above the best fit that still fits (1 sigma); in
                                           # --selftest the range then holds the true distance 73-98 %
NFFT_L = 1024                              # spectrum of the direct sound (zero-padded)
# rig heights (cad/HANDOFF.md: deck underside z = 0, mics +40 mm, lens +26 mm, table -75.6 mm)
TABLE = 0.1156                             # table under the rig, m below the plane of the mics
CAM_Z = -0.014                             # camera lens, m from the plane of the mics
CAM_TILT, CAM_HALF_W, CAM_HALF_H = 8.0, 50.0, 45.0   # deg (cad/upper-deck/README.md, "Camera tilt")


def mic_positions3(radius, mics):
    return np.c_[d.mic_positions(radius, mics), np.zeros(d.NCH)]          # (3, 3), all at z = 0


def unit(el_deg, az_deg):
    """Unit vectors (..., 3) in the deck frame for elevation and azimuth in degrees."""
    el, az = np.deg2rad(el_deg), np.deg2rad(az_deg)
    return np.stack(np.broadcast_arrays(np.cos(el) * np.cos(az), np.cos(el) * np.sin(az), np.sin(el)), -1)


def to_cam(p):
    """Deck frame -> map frame: x = camera's right, y = camera's direction, z = up."""
    c = np.deg2rad(d.CAMERA_DEG)
    p = np.asarray(p, float)
    return np.stack([p[..., 0] * np.sin(c) - p[..., 1] * np.cos(c),
                     p[..., 0] * np.cos(c) + p[..., 1] * np.sin(c), p[..., 2]], -1)


def vertex(a, b, c):
    """Peak offset (-0.5..0.5) of the parabola through (-1, a), (0, b), (1, c); 0 if no peak."""
    a, b, c = (np.asarray(v, float) for v in (a, b, c))
    den = a - 2 * b + c
    off = np.divide(0.5 * (a - c), den, out=np.zeros_like(den), where=den < 0)
    return np.clip(off, -0.5, 0.5)


class Srp3:
    """SRP-PHAT over source positions in 3D: the AZ x EL directions at each distance in
    R3, 1.2 million candidates. Same weighting and score as doa_live's Doa, which
    multiplies each pair's cross-spectrum by the phases of a candidate's delay. Here
    each cross-spectrum becomes a cross-correlation sampled every 1/UP sample, and
    every candidate looks up its 3 pair delays in it: the same sum, far cheaper."""

    def __init__(self, pos3, fs, nfft, fmin, fmax, beta, adc_rate=None, delays=None):
        self.nfft, self.beta, self.n_up = nfft, beta, nfft * UP
        f = np.fft.rfftfreq(nfft, 1 / fs)
        self.bins = np.flatnonzero((f >= fmin) & (f <= fmax))
        u = unit(EL[:, None], AZ[None, :])                                 # (E, A, 3)
        rr = np.arange(d.NCH) / (adc_rate or fs * d.NCH)                   # ADC channel offsets
        extra = np.zeros(d.NCH) if delays is None else np.asarray(delays, float)
        self.idx = np.empty((len(d.PAIRS), len(R3)) + u.shape[:2], np.int16)
        for k, r in enumerate(R3):
            t = (np.linalg.norm(r * u[..., None, :] - pos3, axis=-1) - r) / d.C     # (E, A, 3)
            tau = rr - t - extra                     # x_m[n] = s(n/fs + tau_m), as in doa_live
            for p, (i, j) in enumerate(d.PAIRS):
                self.idx[p, k] = np.round((tau[..., i] - tau[..., j]) * fs * UP)

    def __call__(self, frame):
        """frame: (3, n <= nfft) samples. Returns the SRP over (R3, EL, AZ), at most 1."""
        x = frame - frame.mean(axis=1, keepdims=True)
        X = np.fft.rfft(x, self.nfft, axis=1)[:, self.bins]
        Y = np.zeros((len(d.PAIRS), self.n_up // 2 + 1), complex)
        for p, (i, j) in enumerate(d.PAIRS):
            cs = X[i] * np.conj(X[j])
            cs = cs / (np.abs(cs) ** self.beta + 1e-12)                     # PHAT-beta, as in Doa
            Y[p, self.bins] = np.conj(cs) / (np.abs(cs).sum() + 1e-12)
        g = (np.fft.irfft(Y, self.n_up, axis=1) * (self.n_up / 2)).astype(np.float32)
        return (g[0][self.idx[0]] + g[1][self.idx[1]] + g[2][self.idx[2]]) / len(d.PAIRS)

    @staticmethod
    def ridge(srp):
        """For each distance in R3: the best direction (el, az in deg, refined between grid
        points) and its SRP. This is the line of points that fit the delays."""
        nr, ne, na = srp.shape
        flat = srp.reshape(nr, -1)
        k = flat.argmax(axis=1)
        ie, ia = np.divmod(k, na)
        rows = np.arange(nr)
        val = flat[rows, k]
        daz = vertex(srp[rows, ie, (ia - 1) % na], val, srp[rows, ie, (ia + 1) % na])
        # el 0 needs no refinement: the plane of the mics is a mirror, so the peak is at 0
        inner = (ie > 0) & (ie < ne - 1)
        de = np.where(inner, vertex(srp[rows, np.maximum(ie - 1, 0), ia], val,
                                    srp[rows, np.minimum(ie + 1, ne - 1), ia]), 0.0)
        return EL[ie] + de * (EL[1] - EL[0]), (AZ[ia] + daz * (AZ[1] - AZ[0])) % 360, val


class Locator(dm.Ranger):
    """doa_live's detector, then for each sound: the line of points that fit its arrival
    times (Srp3) and the point on it that fits its levels (see the module doc)."""

    def __init__(self, args, fs, adc_rate, rails, gains):
        super().__init__(args, fs, adc_rate, rails, gains)
        self.pos3 = mic_positions3(args.radius, args.mics)
        self.win_n, self.pre = self.det.win_n, self.det.pre
        self.srp3 = Srp3(self.pos3, fs, self.det.win_doa.nfft, args.fmin, args.fmax, args.beta,
                         adc_rate, d.load_cal(args.cal))
        self.n_seg = self.n_noise + max(self.win_n - self.pre, self.n_dir + self.n_tail)
        # level bands: bins of the direct sound's spectrum -> NB log-spaced bands
        f = np.fft.rfftfreq(NFFT_L, 1 / fs)
        edges = np.geomspace(args.fmin, args.fmax, NB + 1)
        band = np.digitize(f, edges) - 1
        self.lbins = np.flatnonzero((band >= 0) & (band < NB))
        self.lf = f[self.lbins]
        avg = np.zeros((len(self.lbins), NB))
        avg[np.arange(len(self.lbins)), band[self.lbins]] = 1.0
        self.lavg = avg / avg.sum(axis=0)                                 # (bins, NB): band means
        self.lbt = np.diff(edges) * (self.n_pre + self.n_dir) / fs         # bandwidth x time per band
        self.ldf, self.ln = fs / NFFT_L, avg.sum(axis=0)                   # bin spacing, bins per band
        self.lfc = self.lf @ self.lavg                                     # centre of each band's bins

    def band_cos(self, tau):
        """Mean of cos(2 pi f tau) over each band's bins: tau (...) in s -> (..., NB). Exact
        sum of evenly spaced cosines (Dirichlet kernel), not a loop over the bins."""
        tau = np.asarray(tau, float)[..., None]
        x = np.pi * self.ldf * tau
        den = self.ln * np.sin(x)
        dk = np.divide(np.sin(self.ln * x), den, out=np.ones_like(den), where=np.abs(den) > 1e-12)
        return np.cos(2 * np.pi * self.lfc * tau) * dk

    def feed(self, x, read):
        """x: (3, hop) next samples; read(a, b) returns samples [a, b) or None. Returns new events."""
        _, hits = self.det.feed(x)
        out = []
        for h in hits:
            seg = read(h.index - self.n_noise, h.index - self.n_noise + self.n_seg)
            if seg is not None:
                out.append(self.locate(np.asarray(seg, float), h))
        return out

    def band_levels(self, seg, off):
        """Direct-sound level per mic and band (dB, room noise subtracted) and noise / sound
        per mic and band. Same windows as dist_map's levels(): each mic from its own arrival."""
        n = self.n_pre + self.n_dir
        x = seg - seg.mean(axis=1, keepdims=True)
        w = np.stack([x[m, self.n_noise - self.n_pre + off[m]:][:n] for m in range(d.NCH)])
        P = (np.abs(np.fft.rfft(w, NFFT_L, axis=1)[:, self.lbins]) ** 2) @ self.lavg
        noise = x[:, :self.n_noise - int(0.005 * self.fs)]
        k = noise.shape[1] // n                                  # noise in blocks as long as the window
        blocks = noise[:, :k * n].reshape(d.NCH, k, n)
        N = (np.abs(np.fft.rfft(blocks, NFFT_L, axis=2)[..., self.lbins]) ** 2).mean(axis=1) @ self.lavg
        S = np.maximum(P - N, 0.1 * N + 1e-12)
        return 10 * np.log10(S), N / S

    def fit_free(self, rel, nsr, pts, fits):
        """dist_map's fit along the line: whole-band levels, free field. chi2 per point."""
        pred = -20 * np.log10(np.linalg.norm(pts[:, None, :] - self.pos3, axis=2))   # (F, 3)
        sig = self.level_sigma(nsr)
        w = 1.0 / sig ** 2
        dl = rel - pred
        dl -= (dl * w).sum(axis=1, keepdims=True) / w.sum()      # the source's loudness is free
        return np.where(fits, (dl ** 2 * w).sum(axis=1), np.inf)

    def paths(self, pts):
        """Direct path and path via the table (mirror image) from spots (..., 3) to each mic."""
        img = pts * [1, 1, -1] + [0, 0, -2 * self.args.table]
        return (np.linalg.norm(pts[..., None, :] - self.pos3, axis=-1),
                np.linalg.norm(img[..., None, :] - self.pos3, axis=-1))

    def ragged_db(self, p, rho):
        """Level error per mic and band (dB) from the sound's ragged spectrum, for the spot p
        and reflection rho. A clap's spectrum jumps from bin to bin, so the model's band
        average of the interference (direct x reflected) is off by about
        2 rho / (d d') x (its spread across the band) / sqrt(bandwidth x time)."""
        d1, d2 = self.paths(p)
        tau = (d2 - d1) / d.C
        a, b = (1 / d1 ** 2 + rho ** 2 / d2 ** 2)[:, None], (2 * rho / (d1 * d2))[:, None]
        mc = self.band_cos(tau)
        spread = np.sqrt(np.maximum((1 + self.band_cos(2 * tau)) / 2 - mc ** 2, 0))   # std of cos
        return 4.34 * b * spread / np.sqrt(np.maximum(self.lbt, 0.5)) / np.maximum(a + b * mc, 1e-12)

    def fit_table(self, Lb, nsr, pts, extra_db=0.0):
        """Level fit with the table in the model. Per mic and band the power is
        |1/d + rho e^(-i w (d' - d) / c) / d'|^2, band-averaged, where d' is the path via
        the table (mirror image of the source). The source's spectrum is free (an offset
        per band) and rho is fitted. pts: (K, 3) candidate spots; extra_db: more level
        error per mic and band (ragged_db). Returns chi2 and the best rho per spot."""
        d1, d2 = self.paths(pts)                                            # (K, 3) each
        cos = self.band_cos((d2 - d1) / d.C)                                # (K, 3, NB)
        noise_db = 4.34 * np.sqrt((nsr ** 2 + 4 * nsr) / np.maximum(self.lbt, 0.5))  # as level_sigma
        w = 1.0 / (self.args.sigma ** 2 + noise_db ** 2 + np.square(extra_db))   # (3, NB)
        chi, best = np.full(len(pts), np.inf), np.zeros(len(pts))
        for rho in RHO:
            H = (1 / d1 ** 2 + rho ** 2 / d2 ** 2)[..., None] + (2 * rho / (d1 * d2))[..., None] * cos
            dl = Lb - 10 * np.log10(np.maximum(H, 1e-12))
            dl -= (dl * w).sum(axis=1, keepdims=True) / w.sum(axis=0)
            c = (dl ** 2 * w).sum(axis=(1, 2))
            better = c < chi
            chi[better], best[better] = c[better], rho
        return chi, best

    def locate(self, seg, h):
        """seg: (3, n_seg) from n_noise before the onset. Returns the event dict."""
        a = self.args
        i0 = self.n_noise - self.pre               # the detector's direction window
        srp = self.srp3(seg[:, i0:i0 + self.win_n])
        el, az, val = self.srp3.ridge(srp)
        top = int(np.argmax(val))
        tol = a.tdoa_tol * abs(val[top])
        # the line on a finer distance grid (directions interpolated in log distance)
        u = unit(el, az)
        uf = W_RF @ u
        uf /= np.linalg.norm(uf, axis=1, keepdims=True)
        fits = W_RF @ val >= val[top] - tol        # still fits the delays
        pts = RF[:, None] * uf                     # (F, 3) deck frame
        # each mic's own arrival for the level windows: the same all along the line
        t = np.linalg.norm(R3[top] * u[top] - self.pos3, axis=1) / d.C
        off = np.round((t - t.min()) * self.fs).astype(int)
        L, dnr, nsr = self.levels(seg, az[top], off)
        rel = L - self.gains
        ev = dict(t=round(h.index / self.fs, 3))
        fit = None
        if not h.clipped and dnr >= a.min_dnr:
            chi_free = self.fit_free(rel, nsr, pts, fits)
            if a.table > 0:
                # every (distance, elevation) that fits the delays, not just the line: the
                # interference with the table's reflection depends on the height, so the
                # levels help with the elevation too. The delays stay in as a penalty
                # (tol = 3 sigma), so without a reflection the line's elevation wins.
                vb = srp.max(axis=2)                                     # (R3, EL), best azimuth
                ab = np.deg2rad(AZ[srp.argmax(axis=2)])
                vf = W_RF @ vb
                azf = np.degrees(np.arctan2(W_RF @ np.sin(ab), W_RF @ np.cos(ab)))
                ir, ie = np.nonzero(vf >= val[top] - tol)
                cand = RF[ir, None] * unit(EL[ie], azf[ir, ie])
                Lb, nsr_b = self.band_levels(seg, off)
                Lb -= self.gains[:, None]
                pen = (3 * (val[top] - vf[ir, ie]) / tol) ** 2
                chi, rho = self.fit_table(Lb, nsr_b, cand)
                k = int(np.argmin(chi + pen))
                # again with the ragged-spectrum error of that fit: it grows with the reflection
                chi, rho = self.fit_table(Lb, nsr_b, cand, self.ragged_db(cand[k], rho[k]))
                n_meas = d.NCH * NB
                chi_lev = chi
                chi = chi + pen
                k = int(np.argmin(chi))
                ok = np.flatnonzero(chi <= chi[k] + DCHI)
                s = ok[np.lexsort((chi[ok], ir[ok]))]                    # by distance, then fit
                s = s[np.r_[True, ir[s][1:] != ir[s][:-1]]]              # best spot per distance
                p, rk = cand[k], RF[ir[k]]
                fit = dict(lo=float(RF[ir[ok]].min()), hi=float(RF[ir[ok]].max()), refl=float(rho[k]),
                           resid=float(chi_lev[k]), path=cand[s])
            else:
                chi, n_meas = chi_free, d.NCH
                k = int(np.argmin(chi))
                ok = np.flatnonzero(chi <= chi[k] + DCHI)
                p, rk = pts[k], RF[k]
                fit = dict(lo=float(RF[ok.min()]), hi=float(RF[ok.max()]), refl=None, resid=float(chi[k]),
                           path=pts[ok.min():ok.max() + 1])
            kf = int(np.argmin(chi_free))
            fit["dist_free"] = float(RF[kf])
        else:
            # no distance: the direction at the distance doa_live assumes (--range)
            want = np.log(a.range) if a.range else LRF[-1]
            k = int(np.argmin(np.where(fits, np.abs(LRF - want), np.inf)))
            p, rk = pts[k], RF[k]
        u_k = p / np.linalg.norm(p)
        elev = float(np.degrees(np.arcsin(np.clip(u_k[2], -1, 1))))
        # elevations the delays allow at this distance (any azimuth). Shown even where the
        # table model narrows it down: that only holds if the model is right.
        good = srp[int(np.argmin(np.abs(LR3 - np.log(rk))))].max(axis=1) >= val[top] - tol
        lo_e = hi_e = int(np.clip(np.round(elev), 0, len(EL) - 1))
        while lo_e > 0 and good[lo_e - 1]:
            lo_e -= 1
        while hi_e < len(EL) - 1 and good[hi_e + 1]:
            hi_e += 1
        azk = float(np.degrees(np.arctan2(u_k[1], u_k[0])))
        ev.update(bearing=round(float(cam_bearing(azk)), 1) + 0.0, elev=round(elev, 1),
                  el_lo=float(EL[lo_e]), el_hi=float(EL[hi_e]), dist=None)
        if fit:
            q = to_cam(p)
            ev.update(dist=round(float(rk), 3), lo=round(fit["lo"], 3), hi=round(fit["hi"], 3),
                      x=round(float(q[0]), 3), y=round(float(q[1]), 3), z=round(float(q[2]), 3),
                      horiz=round(float(np.hypot(q[0], q[1])), 3),
                      refl=None if fit["refl"] is None else round(fit["refl"], 1),
                      dist_free=round(fit["dist_free"], 3))
        ev.update(dir=to_cam(u_k).round(4).tolist(), conf=round(float(val[top]), 2),
                  snr_db=round(float(h.snr), 1), dnr_db=round(dnr, 1), clipped=bool(h.clipped),
                  levels_db=[round(float(v), 2) for v in L],
                  rel_db=[round(float(v), 2) for v in rel - rel.mean()])
        if fit:
            ev.update(fit_resid=round(float(np.sqrt(fit["resid"] / n_meas)), 2),
                      path=to_cam(fit["path"]).round(3).tolist())
        return ev


def run_offline(loc, x, handle):
    """Feed a whole (3, N) recording through the locator hop by hop."""
    N = x.shape[1]
    read = lambda a, b: x[:, a:b] if a >= 0 and b <= N else None
    for a in range(0, N - loc.hop + 1, loc.hop):
        handle(loc.feed(x[:, a:a + loc.hop], read))


TABLE_HEAD = f"{'time':>6s}   {'bearing':>7s} {'elev':>5s}  {'dist':>6s}  {'height':>7s}"


def fmt_event(ev, max_range, deg="°", compact=False):
    if ev["clipped"]:
        dist = "CLIPPED: direction only"
    elif ev["dist"] is None:
        dist = "too quiet: direction only"
    elif ev["dist"] > max_range:
        dist = f"> {max_range:g} m (far)"
    elif compact:
        dist = f"{ev['dist']:4.2f} m  {ev['z']:+5.2f} m"
    else:
        dist = f"{ev['dist']:4.2f} m ({ev['lo']:.2f}-{ev['hi']:.2f})  height {ev['z']:+.2f} m"
    if compact:                           # columns as TABLE_HEAD
        return f"{ev['t']:6.1f} s {ev['bearing']:+6.0f}{deg} {ev['elev']:+4.0f}{deg}  {dist}"
    more = ""
    if ev["dist"] is not None:
        more = f"  free field {ev['dist_free']:.2f} m" + (f", refl {ev['refl']:.1f}" if ev["refl"] is not None
                                                          else "")
    lv = " ".join(f"{v:+5.1f}" for v in ev["rel_db"])
    return (f"{ev['t']:8.2f} s  {ev['bearing']:+6.1f}{deg}  elev {ev['elev']:+5.1f}{deg} "
            f"({ev['el_lo']:.0f}-{ev['el_hi']:.0f})  {dist:34s}  A0 A1 A2 {lv} dB{more}")


def edge_len(u, R, H):
    """How far along the unit vector u (map frame) until it leaves the map: the
    cylinder of radius R or the top at height H."""
    h = np.hypot(u[0], u[1])
    return min(R / h if h > 1e-9 else np.inf, H / u[2] if u[2] > 1e-9 else np.inf)


class MapView3D:
    # key: (elevation, azimuth, zoom, the axis seen end-on)
    VIEWS = {"1": (24, -62, 1.05, None), "2": (90, -90, 1.15, "z"), "3": (0, 0, 1.3, "x"),
             "4": (0, -90, 1.3, "y")}

    def __init__(self, args, title, calibrated):
        import matplotlib.pyplot as plt
        from matplotlib.cm import ScalarMappable
        from matplotlib.colors import LinearSegmentedColormap, Normalize
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection
        self.plt, self.memory, self.R, self.H = plt, args.memory, args.max_range, args.max_height
        self.cmap = LinearSegmentedColormap.from_list("loudness", dm.LOUD_RAMP)
        self.norm = Normalize(*dm.LOUD_DB, clip=True)
        self.fig = fig = plt.figure("3D point map", figsize=(12.5, 8), facecolor="white")
        R, H, Z0 = self.R, self.H, -TABLE
        with plt.rc_context({"grid.color": GRID, "grid.linewidth": 0.6}):
            ax = self.ax = fig.add_axes([-0.04, 0.03, 0.7, 0.85], projection="3d", computed_zorder=False)
        ax.set_proj_type("ortho")
        ax.set_xlim(-R, R)
        ax.set_ylim(-R, R)
        ax.set_zlim(Z0, H)
        self.aspect = (2 * R, 2 * R, H - Z0)                 # true to scale
        for axis in (ax.xaxis, ax.yaxis, ax.zaxis):
            axis.set_pane_color((1, 1, 1, 0))
            axis.line.set_color(GRID)
        ax.tick_params(colors=INK2, labelsize=8)
        ax.set_xlabel("right (m)", color=INK2, fontsize=9)
        ax.set_ylabel("forward, camera (m)", color=INK2, fontsize=9)
        ax.set_zlabel("height above the mics (m)", color=INK2, fontsize=9)
        # the plane of the mics: camera view, distance rings, bearings
        bw = np.deg2rad(np.linspace(-CAM_HALF_W, CAM_HALF_W, 41))
        ax.add_collection3d(Poly3DCollection([[(0, 0, 0)] + [(R * np.sin(b), R * np.cos(b), 0) for b in bw]],
                                             facecolor=FOV, edgecolor="none", zorder=0), autolim=False)
        th = np.linspace(0, 2 * np.pi, 181)
        self.plane_texts = []
        for v in [v for v in (0.5, 1, 1.5, 2, 3, 4, 5, 6, 8) if v <= R]:
            ax.plot(v * np.sin(th), v * np.cos(th), 0 * th, color=GRID, lw=0.9, zorder=1)
            self.plane_texts.append(ax.text(v * np.sin(-2.36), v * np.cos(-2.36), 0, f"{v:g} m", color=INK2,
                                            fontsize=8, zorder=2))
        for b, lab in ((0, "0° camera"), (90, "+90°"), (180, "180°"), (-90, "-90°")):
            s, c = np.sin(np.deg2rad(b)), np.cos(np.deg2rad(b))
            ax.plot([0, R * s], [0, R * c], [0, 0], color=GRID, lw=0.9, zorder=1)
            self.plane_texts.append(ax.text(0.92 * R * s, 0.92 * R * c, 0, lab, color=INK2, fontsize=9,
                                            ha="center", zorder=2))
        self.set_view("1")
        # the rig to scale: mic circle, mics, camera
        m = to_cam(mic_positions3(args.radius, args.mics))
        ax.plot(args.radius * np.sin(th), args.radius * np.cos(th), 0 * th, color=INK, lw=0.8, zorder=3)
        ax.scatter(m[:, 0], m[:, 1], m[:, 2], marker="s", s=12, color=INK, depthshade=False, zorder=3)
        ax.quiver(0, 0, CAM_Z, 0, 0.15 * R, 0, color=INK, lw=1.4, arrow_length_ratio=0.3, zorder=3)
        # the sounds
        self.drops = Line3DCollection([], colors=INK2, linewidths=0.8, zorder=4)
        self.paths = Line3DCollection([], colors=INK2, linewidths=1.8, zorder=5)
        self.rays = Line3DCollection([], colors=INK2, linewidths=1.2, linestyles=":", zorder=4)
        for col in (self.drops, self.paths, self.rays):
            ax.add_collection3d(col, autolim=False)
        self.marks = []
        self.n_rows = -1
        fig.text(0.03, 0.95, title, fontsize=13, color=INK, weight="bold")
        fig.text(0.03, 0.918, "Deck frame: y = camera direction, x = its right, z = up from the mics. Bearing "
                 "and elevation from the arrival times, distance from the levels.", fontsize=9.5, color=INK2)
        fig.text(0.03, 0.892, "3 mics in one plane can't tell above from below: every sound is drawn above "
                 "the mics. Elevations below about 10° look alike.", fontsize=9.5, color=INK2)
        if not calibrated:
            fig.text(0.03, 0.866, "NOT CALIBRATED: run  python tools/point_map.py --calibrate  first; "
                     "distances are off until then.", fontsize=9.5, color="#dc3c3d", weight="bold")
        self.status = fig.text(0.03, 0.02, "", fontsize=9.5, color=INK2)
        fig.text(0.66, 0.86, "Sounds (newest first)", fontsize=10.5, color=INK, weight="bold")
        fig.text(0.66, 0.835, TABLE_HEAD, fontsize=8, color=INK2, family="monospace", va="top")
        self.table = fig.text(0.66, 0.81, "", fontsize=8, color=INK, family="monospace", va="top")
        cax = fig.add_axes([0.665, 0.275, 0.27, 0.018])
        cb = fig.colorbar(ScalarMappable(self.norm, self.cmap), cax=cax, orientation="horizontal")
        cb.outline.set_visible(False)
        cb.ax.tick_params(colors=INK2, labelsize=8, length=2)
        cb.ax.xaxis.set_label_position("top")
        cb.set_label("dot colour = loudness, dB above the room noise", color=INK2, fontsize=9)
        fig.legend(handles=[Line2D([], [], ls="", marker="o", color=dm.LOUD_RAMP[2], ms=8,
                                   label=f"sound at its spot, fades over {self.memory:g} s"),
                            Line2D([], [], color=INK2, lw=1.8, label="spots that still fit the levels"),
                            Line2D([], [], color=INK2, lw=0.8, label="drop line to the plane of the mics"),
                            Line2D([], [], ls="", marker="o", mfc="none", mec=dm.LOUD_RAMP[2], ms=8,
                                   label=f"beyond the map ({R:g} m out, {H:g} m up), at its edge"),
                            Line2D([], [], color=INK2, lw=1.2, ls=":",
                                   label="direction only: too quiet or clipped"),
                            Patch(color=FOV, label=f"camera view: ±{CAM_HALF_W:g}° across, "
                                  f"{CAM_TILT - CAM_HALF_H:+g}° to {CAM_TILT + CAM_HALF_H:+g}° up")],
                   loc="lower left", bbox_to_anchor=(0.655, 0.05), frameon=False, fontsize=9, labelcolor=INK)
        fig.text(0.66, 0.035, "Drag to turn.  Keys: 1 3D, 2 top, 3 side, 4 camera's view", fontsize=8.5,
                 color=INK2)
        fig.canvas.mpl_connect("key_press_event", self.on_key)

    def set_view(self, key):
        """One of the preset views. What is seen end-on there (one axis, and from the side
        the plane of the mics with its labels) piles up into a smear, so it is hidden until
        a view shows it again."""
        from matplotlib.ticker import NullFormatter, ScalarFormatter
        elev, azim, zoom, end_on = self.VIEWS[key]
        self.ax.view_init(elev, azim)
        self.ax.set_box_aspect(self.aspect, zoom=zoom)
        for t in self.plane_texts:
            t.set_visible(end_on not in ("x", "y"))
        for name in "xyz":
            axis = getattr(self.ax, name + "axis")
            axis.set_major_formatter(NullFormatter() if name == end_on else ScalarFormatter())
            axis.label.set_visible(name != end_on)

    def on_key(self, event):
        if event.key in self.VIEWS:
            self.set_view(event.key)
            self.fig.canvas.draw_idle()

    def update(self, events, now, status=""):
        R, H, ax = self.R, self.H, self.ax
        recent = [e for e in events if now - e["t"] <= self.memory]
        inside = [e for e in recent if e["dist"] is not None and e["dist"] <= R3[-1] * 0.99
                  and e["horiz"] <= R and e["z"] <= H]
        edge = [e for e in recent if e["dist"] is not None and e not in inside]
        rays = [e for e in recent if e["dist"] is None]
        fade = lambda es: 1.0 - 0.9 * np.clip([(now - e["t"]) / self.memory for e in es], 0, 1)
        colours = lambda es: self.cmap(self.norm([e["snr_db"] for e in es]))
        for mark in self.marks:
            mark.remove()
        self.marks = []
        if inside:
            p = np.array([[e["x"], e["y"], e["z"]] for e in inside])
            alpha = fade(inside)
            rgba = colours(inside)
            rgba[:, 3] = alpha
            self.marks.append(ax.scatter(p[:, 0], p[:, 1], p[:, 2], s=75, c=rgba, edgecolors="white",
                                         linewidths=0.9, depthshade=False, zorder=6))
            grey = np.tile(np.array([0x66, 0x66, 0x66, 255]) / 255.0, (len(p), 1))
            grey[:, 3] = 0.5 * alpha
            self.marks.append(ax.scatter(p[:, 0], p[:, 1], 0 * p[:, 2], s=10, c=grey, depthshade=False,
                                         zorder=3))
            self.drops.set_segments([[(x, y, 0), (x, y, z)] for x, y, z in p])
            self.drops.set_color(grey)
            segs, cols = [], []
            for e, a in zip(inside, alpha):
                q = np.array(e["path"])
                q = q[(np.hypot(q[:, 0], q[:, 1]) <= R) & (q[:, 2] <= H)]
                if len(q) > 1:
                    segs.append(q)
                    cols.append((0.4, 0.4, 0.4, 0.75 * a))
            self.paths.set_segments(segs)
            self.paths.set_color(cols or INK2)
        else:
            self.drops.set_segments([])
            self.paths.set_segments([])
        if edge:
            u = np.array([e["dir"] for e in edge])
            p = u * np.array([edge_len(v, R, H) for v in u])[:, None]
            rgba = colours(edge)
            rgba[:, 3] = fade(edge)
            self.marks.append(ax.scatter(p[:, 0], p[:, 1], p[:, 2], s=60, facecolors="none", edgecolors=rgba,
                                         linewidths=1.8, depthshade=False, zorder=6))
        if rays:
            u = np.array([e["dir"] for e in rays])
            self.rays.set_segments([[(0, 0, 0), tuple(v * edge_len(v, R, H))] for v in u])
            self.rays.set_color([(0.4, 0.4, 0.4, 0.8 * a) for a in fade(rays)])
        else:
            self.rays.set_segments([])
        if len(events) != self.n_rows:                      # text is slow to draw: only when new
            self.n_rows = len(events)
            rows = [fmt_event(e, R, compact=True) for e in reversed(events[-24:])]
            self.table.set_text("\n".join(rows) if rows else "none yet: snap, clap or tap")
        self.status.set_text(status)

    def alive(self):
        return self.plt.fignum_exists(self.fig.number)


def save(base, events, args, source, gains, view=None):
    os.makedirs(os.path.dirname(os.path.abspath(base)), exist_ok=True)
    out = dict(created=datetime.now().isoformat(timespec="seconds"), source=source,
               frame=("deck frame (turns with the servo), m: x = camera's right, y = camera direction, "
                      "z = up from the plane of the mics, origin = deck centre at mic height. bearing: deg, "
                      "0 = camera, clockwise seen from above. elev: deg above the plane of the mics; 3 mics "
                      "in one plane can't tell above from below, so every point is put above. dir: unit "
                      "vector toward the sound (also for sounds without a distance)."),
               geometry=dict(radius_m=args.radius, mics_deck_deg=args.mics,
                             mics_bearing_deg=[round(float(b), 1) for b in cam_bearing(args.mics)],
                             camera_deck_deg=d.CAMERA_DEG),
               table_below_mics_m=args.table, level_gains_db=None if gains is None else
               [round(float(g), 2) for g in gains], sigma_db=args.sigma,
               events=[{k: v for k, v in e.items() if k != "path"} for e in events])
    with open(base + ".json", "w") as f:
        json.dump(out, f, indent=1)
    msg = os.path.relpath(base + ".json")
    if view:
        view.fig.savefig(base + ".png", dpi=130)
        msg += " and .png"
    print(f"saved {msg}")


def run(args):
    if args.calibrate:                    # the same gain calibration file as tools/dist_map.py
        dm.run(args)
        return
    gains, spread = dm.load_cal(args.cal_file)
    if args.sigma is None:
        args.sigma = max(0.5, spread) if gains is not None else 1.0
    if gains is None:
        print(f"NOT CALIBRATED ({os.path.relpath(args.cal_file)} missing): run with --calibrate first")
    else:
        print(f"gains A0 A1 A2: {' '.join(f'{g:+.2f}' for g in gains)} dB, sigma {args.sigma:.2f} dB")
    print(f"level model: " + (f"table {args.table * 100:.1f} cm below the mics" if args.table > 0
                              else "free field (--table 0)"))
    if args.replay:
        x, fs = d.read_wav(args.replay)
        meta = d.read_meta(args.replay, fs)
        st, adc_rate, rails = None, meta["adc_rate"], (x.min(axis=1), x.max(axis=1))
    else:
        st = d.open_stream(args, record=args.record is not None)
        st.start()
        st.wait_ready()
        fs, adc_rate = st.rate, st.adc_rate
        rails = (np.zeros(d.NCH), np.full(d.NCH, float(d.ADC_MAX)))
    loc = Locator(args, fs, adc_rate, rails, gains)
    events = []
    view = None
    if not args.no_plot:
        view = MapView3D(args, "3D point map" + (f": {os.path.basename(args.replay)}" if args.replay else ""),
                         gains is not None)

    def handle(evs):
        for ev in evs:
            events.append(ev)
            print(fmt_event(ev, args.max_range, " deg"), flush=True)

    if args.replay:
        run_offline(loc, x, handle)
        dur = x.shape[1] / fs
        print(f"{args.replay}: {dur:.1f} s, {len(events)} sounds, "
              f"{sum(e['dist'] is not None for e in events)} with a distance")
        if view:
            view.memory = max(view.memory, dur)
            view.update(events, dur, f"{len(events)} sounds in {dur:.1f} s   sigma {args.sigma:.2f} dB")
        if args.save is not None:
            save(args.save or os.path.splitext(args.replay)[0] + "_points", events, args, args.replay,
                 gains, view)
        if view:
            view.plt.show()
        return

    done = st.total
    loc.det.reset(done)
    if view:
        view.plt.show(block=False)
    print("listening - snap, clap or tap around the rig, high and low, near and far (Ctrl+C to stop)")
    t_start, t_draw, n_drawn = time.time(), 0.0, -1
    try:
        while not args.seconds or time.time() - t_start < args.seconds:
            if st.error:
                print(st.error)
                break
            if st.total - done > st.ring.shape[1] // 2:        # fell far behind: skip ahead
                done = st.total - loc.hop
                loc.det.reset(done)
            while st.total - done >= loc.hop:
                xh = st.read(done, done + loc.hop)
                done += loc.hop
                if xh is None:                                  # gap in the stream
                    loc.det.reset(done)
                    continue
                handle(loc.feed(xh, st.read))
            if view:
                if not view.alive():
                    break
                # redraw on a new sound, else twice a second for the fading: the 3D plot
                # takes longer to draw than the polar ones
                if len(events) != n_drawn or time.time() - t_draw > 0.5:
                    t_draw, n_drawn = time.time(), len(events)
                    view.update(events, done / st.rate, f"{done / st.rate:.0f} s   {len(events)} sounds   "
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
                d.RECORDINGS, datetime.now().strftime("points_%Y%m%d_%H%M%S.wav")), st)
        if args.save is not None:
            save(args.save or os.path.join(d.RECORDINGS, datetime.now().strftime("pointmap_%Y%m%d_%H%M%S")),
                 events, args, args.source or "feather usb", gains, view if view and view.alive() else None)


def simulate(args, sources, fs, adc_rate, rho=0.0, seed=1):
    """Claps at known spots (camera bearing deg, elevation deg, distance m), 0.5 s apart,
    as the 3 mics hear them: exact path lengths, 1/distance, the ADC's channel offsets,
    mic noise, and the reflection off a table TABLE below the mics with amplitude rho
    (0 = free field). Returns (3, N) in ADC counts."""
    rng = np.random.default_rng(seed)
    pos = mic_positions3(args.radius, args.mics)
    rr = np.arange(d.NCH) / adc_rate
    gap, nb, lead = int(0.5 * fs), 4096, 256
    x = 5.0 * rng.standard_normal((d.NCH, gap * (len(sources) + 1)))
    f = np.fft.rfftfreq(nb, 1 / fs)
    for k, (b, e, r) in enumerate(sources):
        clap = np.zeros(nb)
        clap[lead:] = rng.standard_normal(nb - lead) * np.exp(-np.arange(nb - lead) / (0.002 * fs))
        S = np.fft.rfft(clap)
        S[(f < 200) | (f > 10000)] = 0
        src = r * unit(e, d.CAMERA_DEG - b)
        for p, g in [(src, 1.0)] + ([(src * [1, 1, -1] + [0, 0, -2 * TABLE], rho)] if rho else []):
            for m in range(d.NCH):
                dist = np.linalg.norm(p - pos[m])
                delay = (dist / d.C - rr[m]) * fs
                i = int(delay)
                y = np.fft.irfft(S * np.exp(-2j * np.pi * f * (delay - i) / fs), nb)
                a = (k + 1) * gap + i - lead
                x[m, a:a + nb] += 300.0 * g / dist * y
    return x


def cmd_selftest(args):
    fs = float(args.rate)
    adc_rate = fs * d.NCH * 3                      # the oversampling firmware
    args.sigma = args.sigma or 0.5
    dists, els, bearings = (0.5, 1.0, 2.0), (0, 10, 20, 40, 60, 80), (-120, -30, 60, 150)
    sources = [(b, e, r) for r in dists for e in els for b in bearings]
    rails = (np.full(d.NCH, -np.inf), np.full(d.NCH, np.inf))
    print(f"simulated claps: mics on r = {args.radius * 1000:.1f} mm, perfect gain calibration, "
          f"sigma {args.sigma:g} dB, bearings {', '.join(f'{b:+d}' for b in bearings)} deg, level model: "
          + (f"table {args.table * 100:.1f} cm below the mics" if args.table > 0 else "free field"))
    print("Per spot, median of the 4 bearings: elevation error (deg), how many deg of elevation still fit\n"
          "the delays, distance error with the level model, and with dist_map's free-field model.\n"
          "+ = too high / too far.")
    for name, rho in (("free field (the best case)", 0.0),
                      (f"on a hard table {TABLE * 100:.1f} cm below the mics, 90 % reflected", 0.9)):
        x = simulate(args, sources, fs, adc_rate, rho)
        loc = Locator(args, fs, adc_rate, rails, np.zeros(d.NCH))
        events = []
        t0 = time.perf_counter()
        run_offline(loc, x, events.extend)
        ms = (time.perf_counter() - t0) * 1000
        found = {}
        for k, src in enumerate(sources):
            t = (k + 1) * 0.5
            hit = [e for e in events if t - 0.005 <= e["t"] <= t + 0.05]
            if hit:
                found[src] = hit[0]
        berr = [abs((e["bearing"] - s[0] + 180) % 360 - 180) for s, e in found.items()]
        refl = [e["refl"] for e in found.values() if e.get("refl") is not None]
        print(f"\n{name}: found {len(found)} of {len(sources)} claps, "
              f"{sum(e['dist'] is not None for e in found.values())} with a distance, "
              f"{ms / max(1, len(events)):.0f} ms per clap incl. detection")
        print(f"bearing error: median {np.median(berr):.1f} deg, max {np.max(berr):.1f} deg"
              + (f"; reflection fitted: median {np.median(refl):.1f}" if refl else ""))
        cols = [("elevation error", "{:+6.1f}", lambda h, e, r: h["elev"] - e),
                ("elevation fits", "{:6.0f}", lambda h, e, r: h["el_hi"] - h["el_lo"]),
                ("distance error", "{:+6.0%}", lambda h, e, r: h["dist"] / r - 1 if h["dist"] else np.nan),
                ("free-field model", "{:+6.0%}",
                 lambda h, e, r: h["dist_free"] / r - 1 if h["dist"] else np.nan)]
        print(" " * 10 + "".join(f"{c[0]:>20s}" for c in cols))
        print(" " * 10 + "".join(f"  {''.join(f'{f'{r:g} m':>6s}' for r in dists)}" for _ in cols))
        for e in els:
            row = ""
            for _, fmt, fn in cols:
                row += "  "
                for r in dists:
                    v = [fn(found[(b, e, r)], e, r) for b in bearings if (b, e, r) in found]
                    v = [x for x in v if not np.isnan(x)]
                    row += fmt.format(np.median(v)) if v else f"{'-':>6s}"
            print(f"el {e:2d} deg{row}")
    print("\nThe real room adds echoes, mic gain errors and timing noise: treat this as the best the\n"
          "method can do. The table here is flat and endless; a real one ends somewhere.")


def make_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    d.add_common_args(p)
    p.add_argument("--calibrate", nargs="?", type=int, const=12, default=0, metavar="N",
                   help="gain calibration from N snaps above the deck centre (default 12); "
                        "runs tools/dist_map.py's calibration")
    p.add_argument("--cal-file", default=dm.CAL_PATH, help="gain calibration file (default recordings/level_cal.json)")
    p.add_argument("--table", type=float, default=TABLE,
                   help=f"m from the mics down to the surface the rig stands on, for the level model "
                        f"(default {TABLE}, from the CAD; 0 = free field, as tools/dist_map.py)")
    p.add_argument("--direct-ms", type=float, default=4.0, help="ms of direct sound used for the levels")
    p.add_argument("--sigma", type=float, default=None,
                   help="level error per mic in dB (default: calibration spread, min 0.5)")
    p.add_argument("--min-dnr", type=float, default=3.0,
                   help="dB the direct sound must be above the noise on every mic to get a distance")
    p.add_argument("--tdoa-tol", type=float, default=0.1,
                   help="share of its peak the SRP may lose and a spot still fits the arrival times (0.1)")
    p.add_argument("--max-range", type=float, default=2.0, help="map size: m out from the deck centre")
    p.add_argument("--max-height", type=float, default=1.5, help="map size: m up from the mics")
    p.add_argument("--memory", type=float, default=20.0, help="seconds a point fades out over")
    p.add_argument("--record", nargs="?", const="", metavar="FILE.wav",
                   help="also save the raw audio (default recordings/points_<time>.wav)")
    p.add_argument("--replay", metavar="FILE.wav", help="build the map from a 3-channel recording")
    p.add_argument("--save", nargs="?", const="", metavar="PATH",
                   help="save the points at the end: PATH.json (+ PATH.png); default recordings/pointmap_<time>")
    p.add_argument("--no-plot", action="store_true", help="print the sounds only")
    p.add_argument("--seconds", type=float, default=0, help="stop after N s (0 = Ctrl+C)")
    p.add_argument("--selftest", action="store_true", help="simulated claps at known spots, no hardware")
    return p


def main():
    args = make_parser().parse_args()
    if args.selftest:
        cmd_selftest(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
