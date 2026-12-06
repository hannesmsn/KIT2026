"""
What can each mic/camera setup map?  Far-field TDOA geometry study (our calculation).

For every setup the script takes the three mic positions at each scan step, then for a grid of source
directions on the sphere computes
  * the bearing error bound (Cramer-Rao-style): the Fisher information of all pair delays over the scan,
    inverted, for azimuth and elevation, assuming every pair delay is measured to SIGMA_SAMPLES;
  * ambiguity: whether a direction more than AMBIG_MIN_DEG away gives (almost) the same set of delays,
    i.e. a mirror the scan cannot tell apart.

Bounds are reported relative to setup A's median azimuth bound (= 1). The figures are relative: they compare geometries, they do not predict room accuracy (reverberation,
noise and the channel skew are ignored). Mic positions come from cad/archive/camera-setups/setups.py.

Run:  .venv/Scripts/python cad/archive/camera-setups/coverage.py
Writes cad/archive/camera-setups/out/coverage.png, out/coverage.json and viewer/coverage.png
"""
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import setups  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "out"
C = 343.0
FS = 48000.0
SIGMA_SAMPLES = 0.25                 # per pair, per window (after sub-sample interpolation): assumption
SIGMA = SIGMA_SAMPLES / FS
AMBIG_MIN_DEG = 25.0
VMAX = 6.0


def rot_z(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def rot_y(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


# Setups (metres), mic positions taken from the CAD (setups.mic_positions). Far-field delays depend only
# on the baselines, so the rotation pivot does not matter, only the rotation axis.
# Directions are in room coordinates: azimuth 0 = the camera's initial view (-y), counter-clockwise from
# above; elevation up from horizontal.
def _mics(key):
    return np.array(setups.mic_positions()[key]) / 1000.0


SETUPS = {
    "A": dict(title="A  Turntable, mics up (option 1)", mics=_mics("A"), axis="z", steps=np.arange(0, 120, 10)),
    "B": dict(title="B  Panning face: mics + camera face forward", mics=_mics("B"), axis="z",
              steps=np.arange(0, 360, 10)),
    "C": dict(title="C  Spinning face, acoustic camera", mics=_mics("C"), axis="y", steps=np.arange(0, 120, 10)),
    "D": dict(title="D  Turntable, one mic raised 80 mm", mics=_mics("D"), axis="z", steps=np.arange(0, 360, 10)),
}
PAIRS = [(0, 1), (1, 2), (2, 0)]


def unit(az, el):
    """az measured from -y toward +x (camera frame), el up."""
    return np.stack([np.sin(az) * np.cos(el), -np.cos(az) * np.cos(el), np.sin(el)], -1)


def d_unit(az, el):
    du_daz = np.stack([np.cos(az) * np.cos(el), np.sin(az) * np.cos(el), np.zeros_like(az)], -1)
    du_del = np.stack([-np.sin(az) * np.sin(el), np.cos(az) * np.sin(el), np.cos(el)], -1)
    return du_daz, du_del


def baselines(setup):
    R = rot_z if setup["axis"] == "z" else rot_y
    m = setup["mics"]
    b = []
    for a in np.radians(setup["steps"]):
        p = m @ R(a).T
        b += [p[i] - p[j] for i, j in PAIRS]
    return np.array(b)                                  # (windows*3, 3)


def analyse(setup, az, el):
    B = baselines(setup)
    u = unit(az, el)
    du_a, du_e = d_unit(az, el)
    ga = du_a @ B.T / C                                 # d tau / d az, (..., n)
    ge = du_e @ B.T / C
    # three pair delays of one window share noise (only two are independent): weight by 2/3
    w = 2.0 / 3.0 / SIGMA ** 2
    Jaa, Jee, Jae = w * (ga * ga).sum(-1), w * (ge * ge).sum(-1), w * (ga * ge).sum(-1)
    det = Jaa * Jee - Jae ** 2
    det = np.where(det <= 0, np.nan, det)
    s_az = np.degrees(np.sqrt(Jee / det)) * np.cos(el)  # arc on the sky
    s_el = np.degrees(np.sqrt(Jaa / det))
    return u, B, s_az, s_el


def ambiguity(B, u_flat, sig_rel=3.0):
    """Fraction of directions with a far-away twin whose delay vector differs by < sig_rel sigma (RMS)."""
    T = u_flat @ B.T / C                                # (N, n)
    n2 = (T * T).sum(1)
    D = n2[:, None] + n2[None, :] - 2 * T @ T.T         # squared delay distance
    ang = np.degrees(np.arccos(np.clip(u_flat @ u_flat.T, -1, 1)))
    D[ang < AMBIG_MIN_DEG] = np.inf
    rms = np.sqrt(np.maximum(D.min(1), 0) / B.shape[0])
    return rms < sig_rel * SIGMA


def main():
    OUT.mkdir(exist_ok=True)
    az1 = np.radians(np.arange(-180, 181, 2.0))
    el1 = np.radians(np.arange(-88, 89, 2.0))
    AZ, EL = np.meshgrid(az1, el1)
    # coarse grid for ambiguity (pairwise)
    azc, elc = np.meshgrid(np.radians(np.arange(-180, 180, 5.0)), np.radians(np.arange(-85, 86, 5.0)))
    uc = unit(azc, elc).reshape(-1, 3)

    fig, axes = plt.subplots(4, 3, figsize=(16, 15), dpi=100, layout="constrained")
    summary = {}
    band = np.abs(np.degrees(EL)) <= 30
    front = (np.abs(np.degrees(AZ)) <= 50) & (np.abs(np.degrees(EL)) <= 40)
    med = lambda a, m: float(np.nanmedian(np.where(m, a, np.nan)))
    # reference: setup A's median azimuth bound in the +/-30 deg band. All maps are shown relative to it,
    # because the absolute bound ignores reverberation and is far smaller than real room error.
    ref = med(analyse(SETUPS["A"], AZ, EL)[2], band)
    for row, (key, s) in enumerate(SETUPS.items()):
        u, B, s_az, s_el = analyse(s, AZ, EL)
        s_az, s_el = s_az / ref, s_el / ref
        amb = ambiguity(B, uc).reshape(azc.shape)
        summary[key] = dict(
            title=s["title"], windows=int(len(s["steps"])),
            az_band_rel=med(s_az, band), el_band_rel=med(s_el, band),
            az_front_rel=med(s_az, front), el_front_rel=med(s_el, front),
            el_horizon_rel=med(s_el, np.abs(np.degrees(EL)) <= 6),
            ambiguous_fraction=float(amb.mean()),
        )
        ext = [-180, 180, -88, 88]
        kw = dict(origin="lower", extent=ext, aspect="auto", cmap="magma_r")
        im = axes[row, 0].imshow(np.clip(s_az, 0, VMAX), vmin=0, vmax=VMAX, **kw)
        axes[row, 1].imshow(np.clip(s_el, 0, VMAX), vmin=0, vmax=VMAX, **kw)
        axes[row, 2].imshow(amb, origin="lower", extent=[-180, 180, -85, 85], aspect="auto",
                            cmap="Greys", vmin=0, vmax=1.4)
        scan = "full turn" if s["steps"][-1] > 120 else "0-110 deg"
        axes[row, 0].set_ylabel(f"{s['title']}\n{len(s['steps'])} windows, {scan}\n\nelevation (deg)", fontsize=10)
        for c in range(3):
            ax = axes[row, c]
            ax.set_xticks(range(-180, 181, 90))
            ax.axvspan(-50, 50, color="#2a9d8f", alpha=0.08, lw=0)
            ax.axhline(0, color="#999", lw=0.5)
        if row == 3:
            for c in range(3):
                axes[row, c].set_xlabel("azimuth from camera start view (deg)")
    axes[0, 0].set_title("Azimuth error bound (darker = worse)")
    axes[0, 1].set_title("Elevation error bound (darker = worse)")
    axes[0, 2].set_title(f"Ambiguous directions (grey: a twin >{AMBIG_MIN_DEG:.0f} deg away)")
    fig.colorbar(im, ax=axes[:, 1], location="right", shrink=0.35, label=f"error bound relative to setup A's azimuth (= 1), clipped at {VMAX}")
    fig.suptitle(f"What each setup can map: far-field delay geometry, one full scan, "
                 f"same delay noise per window for all (our calculation). "
                 f"Green band: camera's starting view.", fontsize=12)
    fig.savefig(OUT / "coverage.png", facecolor="white", bbox_inches="tight")
    (HERE / "viewer").mkdir(exist_ok=True)
    fig.savefig(HERE / "viewer" / "coverage.png", facecolor="white", bbox_inches="tight", dpi=80)
    (OUT / "coverage.json").write_text(json.dumps(summary, indent=2))
    for k, v in summary.items():
        print(k, {kk: (round(vv, 3) if isinstance(vv, float) else vv) for kk, vv in v.items()})


if __name__ == "__main__":
    main()
