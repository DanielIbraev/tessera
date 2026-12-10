"""Real-traffic check: how often does the trust layer cry wolf on genuine aircraft?

    python -m server.trust.real_eval data/raw/adsb_lol_2026-12-10.jsonl.gz [more files]

Replays recordings through the same Pipeline the live system runs, as fast as the CPU
allows (no web server). It ticks the pipeline every 0.5 s of data time, which is what
server/run.py does at 1x speed. Real broadcasts are presumed genuine (spoofing is very
rare), so every trust alert counts as a false alert.

Public-feed recordings carry no signal strength and there is no camera, so on them
only the movement (kinematics) and altitude checks can run. The report lists which
checks produced any evidence at all.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.stats import chi2

from server.common.recording import load_sorted
from server.common.site import ROOT, load_site
from server.fusion.tracker import replay_metrics
from server.pipeline import Pipeline
from server.sources import camera_from_site, load_rssi_model

TICK_S = 0.5  # run.py ticks every 0.5 s of wall time: 0.5 s of data time at 1x speed
OUT_PATH = ROOT / "docs" / "results" / "real_traffic.json"


# ---- statistics ---------------------------------------------------------------------

def poisson_interval(k: int, conf: float = 0.95) -> tuple[float, float]:
    """Exact (Garwood) confidence interval for the mean of a Poisson count k.

    The Poisson and chi-square distributions are linked: seeing k or more events when
    the mean is m has the same probability as a chi-square variable with 2k degrees
    of freedom falling below 2m. Putting (1 - conf) / 2 in each tail gives
        lower = chi2.ppf(alpha / 2, 2k) / 2          (0 when k = 0)
        upper = chi2.ppf(1 - alpha / 2, 2k + 2) / 2
    "Exact" means it never covers less than conf (it errs on the wide side).
    """
    alpha = 1.0 - conf
    lower = 0.0 if k == 0 else float(chi2.ppf(alpha / 2, 2 * k) / 2)
    upper = float(chi2.ppf(1 - alpha / 2, 2 * k + 2) / 2)
    return lower, upper


def rate_per_100h(k: int, hours: float, conf: float = 0.95) -> dict:
    """Alerts per 100 track-hours, with its exact Poisson interval."""
    if hours <= 0:
        return {"per_100_track_hours": None, "ci95": [None, None]}
    lo, hi = poisson_interval(k, conf)
    scale = 100.0 / hours
    return {"per_100_track_hours": round(k * scale, 2),
            "ci95": [round(lo * scale, 2), round(hi * scale, 2)]}


def ui_status(trust) -> str:
    """The console's badge for a track (same rule as status() in web/app.js)."""
    if trust is None:
        return "noid"
    if trust.alert or trust.p_genuine < 0.1:
        return "suspect"
    if trust.p_genuine < 0.9:
        return "checking"
    return "trusted"


# ---- replay -------------------------------------------------------------------------

@dataclass
class TrackLife:
    """One aircraft from its first message until the trust engine forgets it (after
    2 minutes of silence; if it comes back, that is a new life with a fresh score)."""
    icao: str
    first_ts: float
    last_ts: float
    trust: object  # the engine's TrackTrust, kept so its final state survives pruning
    trusted_ts: float | None = None  # first tick it showed as "trusted" on the map

    @property
    def hours(self) -> float:
        return (self.last_ts - self.first_ts) / 3600


def replay(detections: list[dict], site, **pipeline_kwargs) -> dict:
    """Feed one time-sorted recording through a fresh Pipeline. Returns raw results."""
    pipe = Pipeline(site, mode="replay", **pipeline_kwargs)
    lives: list[TrackLife] = []
    current: dict[str, TrackLife] = {}  # icao -> its current life
    alert_kinds: Counter = Counter()

    def tick(t: float) -> None:
        pipe.tick(t)
        alert_kinds.update(a["kind"] for a in pipe.new_alerts)
        pipe.new_alerts.clear()  # run.py publishes and clears them every tick
        for tr in pipe.tracker.confirmed():  # what the map shows (Pipeline.snapshot)
            life = current.get(tr.id_hint) if tr.id_hint else None
            if (life is not None and life.trusted_ts is None
                    and pipe.trust.tracks.get(tr.id_hint) is life.trust
                    and ui_status(life.trust) == "trusted"):
                life.trusted_ts = t

    if detections:
        next_tick = detections[0]["ts"] / 1000.0 + TICK_S
        for det in detections:
            ts = det["ts"] / 1000.0
            while next_tick < ts:
                tick(next_tick)
                next_tick += TICK_S
            pipe.ingest(det)
            icao = det.get("id_hint")
            tt = pipe.trust.tracks.get(icao) if icao else None
            if tt is None:
                continue
            life = current.get(icao)
            if life is None or life.trust is not tt:
                life = current[icao] = TrackLife(icao, ts, ts, tt)
                lives.append(life)
            life.last_ts = max(life.last_ts, ts)
        tick(next_tick)  # count alerts raised by the last messages

    positions = [d for d in detections if d.get("kind") == "position"]
    return {
        "hours": (detections[-1]["ts"] - detections[0]["ts"]) / 3.6e6 if detections else 0.0,
        "messages": len(detections),
        "with_signal_strength": sum(d.get("rssi_dbfs") is not None for d in positions),
        "camera_frames": sum(d.get("kind") == "bearings" for d in detections),
        "aircraft": {d["id_hint"] for d in positions if d.get("id_hint")},
        "lives": lives,
        "trust_events": list(pipe.trust.events),
        "alert_kinds": alert_kinds,
        "tracker": replay_metrics(detections, site.frame, batch_s=pipe.batch_s),
    }


# ---- report -------------------------------------------------------------------------

def summarize(runs: list[dict], *, signal_model: bool = False, camera_calibrated: bool = False) -> dict:
    lives = [life for r in runs for life in r["lives"]]
    events = [e for r in runs for e in r["trust_events"]]
    kinds = sum((r["alert_kinds"] for r in runs), Counter())
    alerts = [e for e in events if e["type"] == "alert"]
    track_hours = sum(life.hours for life in lives)

    # Which check pulled trust down the most at the moment each alert fired.
    by_check = Counter(min(e["why"], key=e["why"].get) if e["why"] else "unknown" for e in alerts)
    evidence: dict = {}
    for life in lives:
        for check, llr in life.trust.contributions.items():
            ev = evidence.setdefault(check, {"tracks": 0, "total_llr": 0.0})
            ev["tracks"] += 1
            ev["total_llr"] = round(ev["total_llr"] + llr, 2)

    ttt = [life.trusted_ts - life.first_ts for life in lives if life.trusted_ts is not None]
    n_ac = [r["tracker"]["aircraft"] for r in runs]
    frag = (sum(r["tracker"]["fragments_per_aircraft"] * n for r, n in zip(runs, n_ac))
            / max(sum(n_ac), 1))
    return {
        "inputs": {"recordings": len(runs), "messages": sum(r["messages"] for r in runs),
                   "with_signal_strength": sum(r["with_signal_strength"] for r in runs),
                   "camera_frames": sum(r["camera_frames"] for r in runs),
                   "signal_model_loaded": signal_model, "camera_calibrated": camera_calibrated},
        "checks_with_evidence": evidence,
        "duration_hours": round(sum(r["hours"] for r in runs), 3),
        "aircraft": len(set().union(*(r["aircraft"] for r in runs))) if runs else 0,
        "tracks": len(lives),
        "track_hours": round(track_hours, 3),
        "trust_alerts": {
            "alerts": len(alerts),
            "pipeline_spoof_alerts": kinds.get("spoof_suspected", 0),
            "tracks_alerted": sum(life.trust.alerts_raised > 0 for life in lives),
            "cleared": sum(e["type"] == "clear" for e in events),
            **rate_per_100h(len(alerts), track_hours),
            "by_check": dict(by_check.most_common()),
        },
        "other_alerts": {k: v for k, v in kinds.items() if k != "spoof_suspected"},
        "final_status": dict(Counter(ui_status(life.trust) for life in lives).most_common()),
        "time_to_trusted_s": {"median": round(float(np.median(ttt)), 1) if ttt else None,
                              "tracks": len(ttt)},
        "tracker": {"fragments_per_aircraft": round(frag, 3),
                    "id_switches": sum(r["tracker"]["id_switches"] for r in runs),
                    "filter_resets": sum(r["tracker"]["filter_resets"] for r in runs)},
    }


def evaluate(recordings: list[list[dict]], site, *, rssi_model=None, camera=None,
             camera_calibrated: bool = False) -> dict:
    """Replay each recording separately (they may be days apart) and pool the results."""
    runs = [replay(dets, site, rssi_model=rssi_model, camera=camera,
                   camera_calibrated=camera_calibrated) for dets in recordings]
    return summarize(runs, signal_model=rssi_model is not None,
                     camera_calibrated=camera is not None and camera_calibrated)


def print_table(rep: dict) -> None:
    ta = rep["trust_alerts"]
    lo, hi = ta["ci95"]
    rows = [
        ("Recordings", f"{rep['inputs']['recordings']}, {rep['duration_hours']:.2f} h, "
                       f"{rep['inputs']['messages']} messages"),
        ("Checks with evidence", ", ".join(rep["checks_with_evidence"]) or "none"),
        ("Aircraft / tracks", f"{rep['aircraft']} / {rep['tracks']}"),
        ("Track-hours", f"{rep['track_hours']:.2f}"),
        ("Trust alerts (all false)", f"{ta['alerts']} on {ta['tracks_alerted']} tracks, "
                                     f"{ta['cleared']} cleared"),
        ("Per 100 track-hours", f"{ta['per_100_track_hours']} (95% CI {lo} to {hi})"),
        ("Alerts by main check", ", ".join(f"{k} {v}" for k, v in ta["by_check"].items()) or "none"),
        ("Final status", ", ".join(f"{k} {v}" for k, v in rep["final_status"].items())),
        ("Median time to trusted", f"{rep['time_to_trusted_s']['median']} s "
                                   f"({rep['time_to_trusted_s']['tracks']} tracks)"),
        ("Tracker", f"{rep['tracker']['fragments_per_aircraft']} pieces per aircraft, "
                    f"{rep['tracker']['id_switches']} ID switches"),
    ]
    width = max(len(k) for k, _ in rows)
    for k, v in rows:
        print(f"  {k:<{width}}  {v}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+", help="recordings (.jsonl or .jsonl.gz)")
    ap.add_argument("--out", default=str(OUT_PATH), help="where to write the JSON report")
    args = ap.parse_args(argv)

    site = load_site()  # the same models run.py would load for a replay
    camera, calibrated = camera_from_site(site)
    rssi = load_rssi_model()
    rep = evaluate([load_sorted(f) for f in args.files], site, rssi_model=rssi,
                   camera=camera, camera_calibrated=calibrated)
    rep = {"command": "python -m server.trust.real_eval " + " ".join(Path(f).name for f in args.files),
           **rep}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rep, indent=2) + "\n")
    print_table(rep)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
