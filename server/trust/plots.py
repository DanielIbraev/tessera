"""Figures for the README and docs/results. Static PNGs (matplotlib), light theme.

Colors follow a fixed categorical order (blue, orange, aqua); genuine traffic is a
neutral gray so the spoofs stand out. Text stays in neutral inks.
"""

from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
INK, INK_2, GRID, NEUTRAL = "#191919", "#666666", "#e6e6e6", "#b5b5b5"

plt.rcParams.update({
    "figure.facecolor": "white", "axes.facecolor": "white", "savefig.facecolor": "white",
    "axes.edgecolor": GRID, "axes.labelcolor": INK_2, "xtick.color": INK_2,
    "ytick.color": INK_2, "text.color": INK, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.8, "axes.spines.top": False, "axes.spines.right": False,
    "font.size": 10, "axes.titlesize": 12, "axes.titleweight": "bold",
    "legend.frameon": False, "lines.linewidth": 2,
})


def calibration_figure(calib, path):
    before = np.concatenate([c["before_raw"] for c in calib])
    after = np.concatenate([c["after_raw"] for c in calib])
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.4))
    bins = np.logspace(-2.3, 1.4, 45)
    ax1.hist(before, bins=bins, color=ORANGE, alpha=0.85, label="Phone compass",
             edgecolor="white", linewidth=1)
    ax1.hist(after, bins=bins, color=BLUE, alpha=0.85, label="Self-calibrated",
             edgecolor="white", linewidth=1)
    ax1.set_xscale("log")
    ax1.set_xlabel("Angular error per detection (degrees, log scale)")
    ax1.set_ylabel("Detections")
    ax1.set_title("Camera pointing error, held-out detections")
    for arr, color, label in ((before, ORANGE, "compass"), (after, BLUE, "calibrated")):
        m = np.median(arr)
        ax1.axvline(m, color=color, linewidth=1, linestyle="--")
        ax1.annotate(f"median {m:.2f}°", (m, ax1.get_ylim()[1] * 0.92), color=INK,
                     ha="center", fontsize=9, backgroundcolor="white")
    ax1.legend(loc="upper left", bbox_to_anchor=(0.0, 0.85))

    b0, e0 = calib[0]["before_be"]
    b1, e1 = calib[0]["after_be"]
    ax2.scatter(b0, e0, s=14, color=ORANGE, alpha=0.6, label="Phone compass", linewidths=0)
    ax2.scatter(b1, e1, s=14, color=BLUE, alpha=0.8, label="Self-calibrated", linewidths=0)
    lim = max(np.abs(np.concatenate([b0, e0])).max(), 1) * 1.15
    ax2.set_xlim(-lim, lim)
    ax2.set_ylim(-lim, lim)
    ax2.set_aspect("equal")
    ax2.axhline(0, color=INK_2, linewidth=0.8)
    ax2.axvline(0, color=INK_2, linewidth=0.8)
    ax2.set_xlabel("Bearing error (degrees)")
    ax2.set_ylabel("Elevation error (degrees)")
    ax2.set_title("Where detections land vs the truth (one day)")
    ax2.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def roc_figure(rows_by_config, path, *, auc_fn, roc_fn):
    names = {"calibrated_camera": ("Calibrated camera", BLUE),
             "compass_camera": ("Phone-compass camera", ORANGE),
             "no_camera": ("No camera (radio checks only)", AQUA)}
    fig, ax = plt.subplots(figsize=(5.6, 5.2))
    ax.plot([0, 1], [0, 1], color=NEUTRAL, linewidth=1, linestyle="--")
    for key in ("calibrated_camera", "compass_camera", "no_camera"):
        rows = rows_by_config[key]
        pos = np.array([1 - r["min_p"] for r in rows if r["spoof"]])
        neg = np.array([1 - r["min_p"] for r in rows if not r["spoof"]])
        fpr, tpr = roc_fn(pos, neg)
        label, color = names[key]
        ax.step(fpr, tpr, where="post", color=color,
                label=f"{label}  AUC {auc_fn(pos, neg):.2f}")
    ax.set_xlim(-0.01, 1.01)
    ax.set_ylim(-0.01, 1.01)
    ax.set_xlabel("Genuine tracks wrongly flagged (false positive rate)")
    ax.set_ylabel("Spoofed tracks caught (true positive rate)")
    ax.set_title("Spoof detection, all attack types")
    ax.legend(loc="lower right", fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def timeline_figure(sim, engine, path):
    styles = {"ghost": ("Ghost (loud ground transmitter)", BLUE),
              "ghost_matched": ("Ghost, power matched", ORANGE),
              "drift": ("GPS drift on a real aircraft", AQUA)}
    fig, ax = plt.subplots(figsize=(11, 4.6))
    first_genuine = True
    for icao, st in sim.tracks.items():
        tr = engine.tracks.get(icao)
        if tr is None or not tr.history:
            continue
        h = np.asarray(tr.history)
        t = h[:, 0] / 60
        if st.kind == "genuine":
            ax.plot(t, h[:, 1], color=NEUTRAL, linewidth=1, alpha=0.7,
                    label="Genuine aircraft" if first_genuine else None)
            first_genuine = False
    seen = set()
    for icao, st in sim.tracks.items():
        tr = engine.tracks.get(icao)
        if st.kind == "genuine" or tr is None or not tr.history:
            continue
        h = np.asarray(tr.history)
        label, color = styles[st.kind]
        ax.plot(h[:, 0] / 60, h[:, 1], color=color,
                label=label if st.kind not in seen else None)
        seen.add(st.kind)
        if st.kind == "drift":
            k = np.searchsorted(h[:, 0], st.onset)
            if k < len(h):
                ax.plot(h[k, 0] / 60, h[k, 1], "o", color=color, markersize=8,
                        markeredgecolor="white", markeredgewidth=2)
    ax.axhline(engine.cfg.alert_below, color=INK_2, linewidth=1, linestyle="--")
    ax.annotate(f"alert below {engine.cfg.alert_below:.0%}",
                (0.2, engine.cfg.alert_below + 0.02), color=INK_2, fontsize=9)
    ax.set_ylim(-0.02, 1.04)
    ax.set_xlabel("Minutes into the simulated day (dots: GPS drift attack starts)")
    ax.set_ylabel("P(genuine)")
    ax.set_title("Trust score per track, one simulated half hour")
    ax.legend(loc="center left", bbox_to_anchor=(1.0, 0.5), fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def roc_by_kind_figure(rows, kinds, path, *, auc_fn, roc_fn):
    """One ROC curve per spoof type against the same genuine tracks: the original
    attackers dashed, the adaptive ones (who know the checks) solid."""
    names = {"ghost": "Loud ghost", "ghost_matched": "Power-matched ghost",
             "drift": "GPS drift", "shadow_drift": "Shadow drift (adaptive)",
             "consistent": "Consistent ghost (adaptive)", "replay": "Replay (adaptive)"}
    colors = {"ghost": BLUE, "ghost_matched": ORANGE, "drift": AQUA,
              "shadow_drift": BLUE, "consistent": ORANGE, "replay": AQUA}
    adaptive = ("shadow_drift", "consistent", "replay")
    neg = np.array([1 - r["min_p"] for r in rows if not r["spoof"]])
    fig, ax = plt.subplots(figsize=(6.2, 5.4))
    ax.plot([0, 1], [0, 1], color=NEUTRAL, linewidth=1, linestyle="--")
    for kind in kinds:
        pos = np.array([1 - r["min_p"] for r in rows if r["label"] == kind])
        if not len(pos):
            continue
        fpr, tpr = roc_fn(pos, neg)
        ax.step(fpr, tpr, where="post", color=colors.get(kind, INK_2),
                linestyle="-" if kind in adaptive else ":",
                linewidth=2 if kind in adaptive else 1.5,
                label=f"{names.get(kind, kind)}  AUC {auc_fn(pos, neg):.2f}")
    ax.set_xlim(-0.01, 1.01)
    ax.set_ylim(-0.01, 1.01)
    ax.set_xlabel("Genuine tracks wrongly flagged (false positive rate)")
    ax.set_ylabel("Spoofed tracks caught (true positive rate)")
    ax.set_title("Spoof detection by attack type, calibrated camera")
    ax.legend(loc="lower right", fontsize=8.5)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
