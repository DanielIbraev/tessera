"""Run the simulator end to end and measure the trust layer.

    python -m server.trust.evaluate --seeds 5 --out docs/results
    python -m server.trust.evaluate --adaptive --seeds 5 --out docs/results

--adaptive adds attackers who know the checks (sim.ADAPTIVE_KINDS) to every simulated
day and reports each spoof type separately. It writes only roc_adaptive.png (plus the
JSON on stdout), so the default results in --out are left alone.

Steps per seed:
1. Fit the signal-strength model on a separate clean day (no spoofs).
2. Self-calibrate the camera on the first half of the day, starting from the
   phone-compass guess; measure angular error on the second half against the truth.
3. Run the trust engine three ways: no camera, phone-compass camera, calibrated camera.
4. Score: ROC/AUC (spoofed vs genuine tracks), false alerts per genuine track-hour,
   detection rate and time to flag per spoof type.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from server.trust.calibrate import Frame, angular_errors, auto_calibrate, error_stats
from server.trust.engine import TrustEngine
from server.trust.evidence import RssiModel
from server.trust.sim import ADAPTIVE_KINDS, SimConfig, adaptive_config, simulate

SPOOF_KINDS = ("ghost", "ghost_matched", "drift")
CONFIGS = ("no_camera", "compass_camera", "calibrated_camera")


def fit_rssi_on_clean_day(seed: int) -> RssiModel:
    clean = simulate(seed + 10_000, SimConfig(spoofs=False))
    rng = [float(np.linalg.norm(o.enu)) for o in clean.adsb]
    return RssiModel.fit(rng, [o.rssi_dbfs for o in clean.adsb], [o.icao for o in clean.adsb])


def calibration_experiment(sim) -> dict:
    half = len(sim.frames) // 2
    result = auto_calibrate(sim.frames[:half], sim.believed_camera)
    # held-out: true detections (not false alarms) in the second half
    uv = np.concatenate([f.detections_uv for f in sim.frames[half:]])
    truth = np.concatenate(sim.det_truth[half:])
    real = ~np.isnan(truth[:, 0])
    uv, truth = uv[real], truth[real]
    before = angular_errors(sim.believed_camera, uv, truth)
    after = angular_errors(result.camera, uv, truth)
    return {"result": result,
            "before": {k: error_stats(v) for k, v in before.items()},
            "after": {k: error_stats(v) for k, v in after.items()},
            "before_raw": before["total_deg"], "after_raw": after["total_deg"],
            "before_be": (before["bearing_deg"], before["elevation_deg"]),
            "after_be": (after["bearing_deg"], after["elevation_deg"]),
            "true_camera": sim.true_camera.describe(),
            "believed_camera": sim.believed_camera.describe()}


def run_engine(sim, rssi_model, camera, record_history=False) -> TrustEngine:
    engine = TrustEngine(rssi_model, camera=camera, record_history=record_history)
    for ts, kind, item in sim.events():
        if kind == 0:
            engine.observe_adsb(item)
        else:
            engine.observe_camera(ts, item.detections_uv)
    return engine


def score_tracks(sim, engine, warmup_s=20.0) -> list[dict]:
    """Per track: label, the lowest P(genuine) seen in the scoring window, and alerts.
    Drift tracks contribute a genuine segment (before onset) and a spoofed segment."""
    rows = []
    for icao, st in sim.tracks.items():
        tr = engine.tracks.get(icao)
        if tr is None or not tr.history:
            continue
        hist = np.asarray(tr.history)
        t_first = hist[0, 0]
        if st.kind == "genuine":
            segments = [("genuine", t_first + warmup_s, np.inf)]
        elif st.kind == "drift":
            segments = [("genuine", t_first + warmup_s, st.onset), ("drift", st.onset, np.inf)]
        else:
            segments = [(st.kind, t_first, np.inf)]
        alert_times = [e["ts"] for e in engine.events if e["icao"] == icao and e["type"] == "alert"]
        for label, t0, t1 in segments:
            m = (hist[:, 0] >= t0) & (hist[:, 0] < t1)
            if m.sum() < 5:
                continue
            seg_alerts = [t for t in alert_times if t0 <= t < t1]
            # time already in alert at segment start counts as flagged at t0
            p_at = hist[m, 1]
            rows.append({
                "icao": icao, "label": label, "spoof": label != "genuine",
                "min_p": float(p_at.min()), "hours": float((hist[m, 0][-1] - hist[m, 0][0]) / 3600),
                "alerts": len(seg_alerts),
                "time_to_flag": (float(seg_alerts[0] - t0) if seg_alerts else
                                 (0.0 if label != "genuine" and p_at[0] < engine.cfg.alert_below
                                  else None)),
                "in_view": st.kind != "genuine" and _crossed_view(sim, st)})
    return rows


def _crossed_view(sim, st, max_range_m=6000.0) -> bool:
    """Did this track pass through the camera's view close enough to be detected?
    Ghosts: their claimed path. Drift: the real aircraft, after the attack started."""
    if st.real:
        pts = st.true_enu[st.t >= (st.onset or -np.inf)]
    else:
        pts = st.claimed_enu
    close = np.linalg.norm(pts - sim.true_camera.position_enu, axis=1) < max_range_m
    return bool(close.any() and sim.true_camera.in_view(pts[close]).any())


def auc(scores_pos, scores_neg) -> float:
    """Probability a random spoofed track scores lower trust than a random genuine one
    (Mann-Whitney U; ties count half)."""
    pos, neg = np.asarray(scores_pos), np.asarray(scores_neg)
    if not len(pos) or not len(neg):
        return float("nan")
    greater = (pos[:, None] > neg[None, :]).sum() + 0.5 * (pos[:, None] == neg[None, :]).sum()
    return float(greater / (len(pos) * len(neg)))


def roc_curve(scores_pos, scores_neg):
    thr = np.unique(np.concatenate([scores_pos, scores_neg, [-np.inf, np.inf]]))[::-1]
    tpr = [(np.asarray(scores_pos) >= t).mean() for t in thr]
    fpr = [(np.asarray(scores_neg) >= t).mean() for t in thr]
    return np.asarray(fpr), np.asarray(tpr)


def summarize(rows) -> dict:
    gen = [r for r in rows if not r["spoof"]]
    spoof = [r for r in rows if r["spoof"]]
    neg = [1 - r["min_p"] for r in gen]
    out = {"genuine_tracks": len(gen), "genuine_hours": round(sum(r["hours"] for r in gen), 2),
           "false_alerts": int(sum(r["alerts"] for r in gen)),
           "genuine_tracks_alerted": int(sum(r["alerts"] > 0 for r in gen))}
    out["false_alerts_per_track_hour"] = round(out["false_alerts"] / max(out["genuine_hours"], 1e-9), 3)
    out["auc_all"] = round(auc([1 - r["min_p"] for r in spoof], neg), 4)
    by = {}
    for kind in SPOOF_KINDS + ADAPTIVE_KINDS:
        rs = [r for r in spoof if r["label"] == kind]
        if not rs:
            continue
        flagged = [r for r in rs if r["time_to_flag"] is not None]
        ttf = [r["time_to_flag"] for r in flagged]
        view = [r for r in rs if r["in_view"]]
        by[kind] = {"n": len(rs), "detected": len(flagged),
                    "detection_rate": round(len(flagged) / len(rs), 3),
                    "median_time_to_flag_s": round(float(np.median(ttf)), 1) if ttf else None,
                    "auc": round(auc([1 - r["min_p"] for r in rs], neg), 4),
                    "crossed_camera_view": len(view),
                    "detected_when_in_view": sum(r["time_to_flag"] is not None for r in view)}
    out["by_type"] = by
    return out


def run_seeds(seeds: int, sim_cfg: SimConfig | None = None):
    """Simulate, calibrate and score every seed under all three camera setups.
    Returns (rows per camera setup, calibration per seed, (sim, engine) for seed 0)."""
    rows = {c: [] for c in CONFIGS}
    calib, example = [], None
    for seed in range(seeds):
        sim = simulate(seed, sim_cfg)
        rssi_model = fit_rssi_on_clean_day(seed)
        cal = calibration_experiment(sim)
        calib.append(cal)
        cams = {"no_camera": None, "compass_camera": sim.believed_camera,
                "calibrated_camera": cal["result"].camera}
        for c in CONFIGS:
            engine = run_engine(sim, rssi_model, cams[c], record_history=True)
            rows[c].extend(score_tracks(sim, engine))
            if seed == 0 and c == "calibrated_camera":
                example = (sim, engine)
        print(f"seed {seed}: calibration {cal['before']['total_deg']['median']:.2f} deg -> "
              f"{cal['after']['total_deg']['median']:.3f} deg (median, held out)")
    return rows, calib, example


def adaptive_table(summary: dict) -> str:
    """Plain-text table of one camera setup's per-type results."""
    lines = [f"{'type':<14}{'caught':>9}{'in view':>10}{'median s':>10}{'AUC':>7}"]
    for kind, b in summary["by_type"].items():
        ttf = "-" if b["median_time_to_flag_s"] is None else f"{b['median_time_to_flag_s']:.0f}"
        lines.append(f"{kind:<14}{b['detected']:>4} / {b['n']:<3}"
                     f"{b['detected_when_in_view']:>4} / {b['crossed_camera_view']:<3}"
                     f"{ttf:>8}{b['auc']:>9.2f}")
    lines.append(f"false alerts: {summary['false_alerts']} in {summary['genuine_hours']} genuine "
                 f"track-hours ({summary['false_alerts_per_track_hour']} per track-hour)")
    return "\n".join(lines)


def main_adaptive(args, out: Path):
    rows, calib, _ = run_seeds(args.seeds, adaptive_config())
    results = {
        "seeds": args.seeds, "adaptive_kinds": list(ADAPTIVE_KINDS),
        "calibration_after": error_stats(np.concatenate([c["after_raw"] for c in calib])),
        "trust": {c: summarize(rows[c]) for c in CONFIGS},
    }
    if not args.no_plots:
        from server.trust import plots
        plots.roc_by_kind_figure(rows["calibrated_camera"], SPOOF_KINDS + ADAPTIVE_KINDS,
                                 out / "roc_adaptive.png", auc_fn=auc, roc_fn=roc_curve)
    print(json.dumps(results, indent=2, default=float))
    for c in ("no_camera", "calibrated_camera"):
        print(f"\n{c}\n{adaptive_table(results['trust'][c])}")
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--out", default="docs/results")
    ap.add_argument("--no-plots", action="store_true")
    ap.add_argument("--adaptive", action="store_true",
                    help="add attackers who know the checks; writes only roc_adaptive.png")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.adaptive:
        return main_adaptive(args, out)

    rows, calib, example = run_seeds(args.seeds)

    results = {
        "seeds": args.seeds, "sim_minutes_per_seed": SimConfig().duration_s / 60,
        "rssi_model_example": vars(fit_rssi_on_clean_day(0)),
        "calibration": {
            "true_camera": calib[0]["true_camera"], "phone_compass_camera": calib[0]["believed_camera"],
            "solved_camera_seed0": calib[0]["result"].camera.describe(),
            "rounds_seed0": calib[0]["result"].rounds,
            "before": error_stats(np.concatenate([c["before_raw"] for c in calib])),
            "after": error_stats(np.concatenate([c["after_raw"] for c in calib])),
            "bearing_before": error_stats(np.concatenate([c["before_be"][0] for c in calib])),
            "bearing_after": error_stats(np.concatenate([c["after_be"][0] for c in calib])),
        },
        "trust": {c: summarize(rows[c]) for c in CONFIGS},
    }
    (out / "results.json").write_text(json.dumps(results, indent=2, default=float))
    if not args.no_plots:
        from server.trust import plots
        plots.calibration_figure(calib, out / "calibration.png")
        plots.roc_figure(rows, out / "roc.png", auc_fn=auc, roc_fn=roc_curve)
        plots.timeline_figure(*example, out / "trust_timeline.png")
    print(json.dumps(results["trust"], indent=2))
    return results


if __name__ == "__main__":
    main()
