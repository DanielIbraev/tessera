"""The individual physics checks behind the trust score.

Each check answers the same question for one piece of data: how much more likely is
this observation if the track is genuine than if it is spoofed? The answer is a
log-likelihood ratio (LLR):

    LLR = log P(observation | genuine) - log P(observation | spoofed)

Positive means "looks genuine", negative means "looks spoofed", 0 means "no
information". LLRs from independent checks add up, which is what makes them easy to
combine and easy to explain ("signal strength contributed -9.1").
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

LOG_2PI = float(np.log(2 * np.pi))


def gauss_logpdf(x, mean, var) -> float:
    return float(-0.5 * (LOG_2PI + np.log(var) + (x - mean) ** 2 / var))


def robust_std(x) -> float:
    """Standard deviation estimate that ignores outliers (1.4826 x median absolute
    deviation equals the standard deviation for normally distributed data)."""
    x = np.asarray(x, float)
    return float(1.4826 * np.median(np.abs(x - np.median(x)))) if x.size else float("nan")


# ---- 1. Signal strength vs claimed range --------------------------------------------

@dataclass
class RssiModel:
    """Expected received signal strength at a given distance.

    Free-space path loss: power falls 20 dB per tenfold increase in distance, so
        rssi = a - 20 * log10(range_km) + aircraft_offset + noise
    a is the strength of a typical aircraft at 1 km. aircraft_offset varies between
    aircraft (transponder power class, antenna) with spread tau_db; noise (fading,
    multipath) has spread sigma_db. All three are learned from a day of clean data.
    """
    a_dbfs_at_1km: float
    sigma_db: float
    tau_db: float
    slope_db_per_decade: float = 20.0

    def expected(self, range_m):
        return self.a_dbfs_at_1km - self.slope_db_per_decade * np.log10(
            np.maximum(np.asarray(range_m, float), 1.0) / 1000.0)

    @classmethod
    def fit(cls, range_m, rssi_dbfs, aircraft_ids, *, slope_db_per_decade=20.0,
            saturation_dbfs=-3.0, min_samples=10, min_tau_db=3.0) -> "RssiModel":
        """Learn a, tau and sigma from clean observations (one row per message)."""
        range_m = np.asarray(range_m, float)
        rssi = np.asarray(rssi_dbfs, float)
        ids = np.asarray(aircraft_ids)
        keep = np.isfinite(rssi) & (rssi < saturation_dbfs) & (range_m > 0)
        resid = rssi[keep] + slope_db_per_decade * np.log10(range_m[keep] / 1000.0)
        ids = ids[keep]
        means, within = [], []
        for ac in np.unique(ids):
            r = resid[ids == ac]
            if r.size >= min_samples:
                means.append(np.median(r))
                within.append(r - np.median(r))
        if len(means) < 3:
            raise ValueError("need at least 3 aircraft with enough messages to fit")
        return cls(a_dbfs_at_1km=float(np.median(means)),
                   sigma_db=max(1.0, robust_std(np.concatenate(within))),
                   # floor: a few clean aircraft understate the real-world spread
                   tau_db=max(min_tau_db, robust_std(means)),
                   slope_db_per_decade=slope_db_per_decade)


class RssiEvidence:
    """Sequential signal-strength test for one track.

    Two competing explanations, each tracked with a tiny one-number Kalman filter:
      genuine: rssi follows the claimed range, plus this aircraft's own offset b
      spoofed: rssi sits at some level c set by a transmitter that doesn't move with
               the claimed position
    Each new reading is scored by how well each explanation predicted it before it
    arrived. A ghost transmitter on the ground nearby is usually far too loud for its
    claimed range; a careful attacker who turns the power down to match is still
    caught as the claimed range changes and the real signal doesn't follow.
    """

    def __init__(self, model: RssiModel, spoof_level_mean_dbfs: float,
                 spoof_level_sd_db: float = 20.0, *, offset_persistence: float = 0.95,
                 spoof_drift_db_per_step: float = 0.5):
        self.model = model
        # The genuine aircraft's offset b may wander (antenna pattern, banking) but is
        # pulled back toward 0 with spread tau: it can never drift 25 dB to excuse a
        # transmitter that is far too loud. (An Ornstein-Uhlenbeck process.)
        self.phi = offset_persistence
        self.g_mean, self.g_var = 0.0, model.tau_db**2
        self.s_mean, self.s_var = spoof_level_mean_dbfs, spoof_level_sd_db**2
        self.q_spoof = spoof_drift_db_per_step**2

    def update(self, rssi_dbfs: float, range_m: float) -> float:
        noise = self.model.sigma_db**2
        tau2 = self.model.tau_db**2
        self.g_mean *= self.phi
        self.g_var = self.phi**2 * self.g_var + (1 - self.phi**2) * tau2
        self.s_var += self.q_spoof
        y = rssi_dbfs - float(self.model.expected(range_m))
        log_g = gauss_logpdf(y, self.g_mean, self.g_var + noise)
        log_s = gauss_logpdf(rssi_dbfs, self.s_mean, self.s_var + noise)
        k = self.g_var / (self.g_var + noise)
        self.g_mean += k * (y - self.g_mean)
        self.g_var *= 1 - k
        k = self.s_var / (self.s_var + noise)
        self.s_mean += k * (rssi_dbfs - self.s_mean)
        self.s_var *= 1 - k
        return log_g - log_s


# ---- 2. Kinematics ------------------------------------------------------------------

# One standard deviation of horizontal position error for each NACp value. NACp is the
# aircraft's own 95% accuracy bound; for 2D errors the 95% radius is ~2.45 sigma.
NACP_95_M = {11: 3, 10: 10, 9: 30, 8: 92.6, 7: 185.2, 6: 555.6, 5: 926, 4: 1852}


def position_sigma_m(nac_p) -> float:
    return NACP_95_M.get(nac_p, 30.0) / 2.45 if nac_p is not None else 30.0 / 2.45


def kinematic_llr(prev_enu, prev_vel_en, cur_enu, cur_vel_en, dt, *, sigma_pos_m,
                  sigma_vel_mps=2.0, sigma_time_s=0.0, max_climb_mps=60.0) -> float:
    """Does the reported velocity explain how the reported position moved?

    Real aircraft are smooth. Glitchy or careless spoofers teleport. Consistency is weak
    evidence of being genuine (a good spoofer is consistent too), so this check can
    only lower trust: it returns 0 for normal motion and a negative number for
    motion beyond about 4 standard deviations.

    The expected scatter has three parts: each position's own error (sigma_pos_m,
    twice: two positions), velocity error growing with the gap (sigma_vel_mps * dt),
    and timestamp error. If the two message times are off by sigma_time_s between
    them, an aircraft at this speed seems speed * sigma_time_s meters out of place.
    """
    if dt <= 0.2 or dt > 30 or prev_vel_en is None or cur_vel_en is None:
        return 0.0
    mean_vel = 0.5 * (prev_vel_en + cur_vel_en)
    predicted = prev_enu[:2] + mean_vel * dt
    res = cur_enu[:2] - predicted
    speed = float(np.linalg.norm(mean_vel))
    var = 2 * sigma_pos_m**2 + (sigma_vel_mps * dt) ** 2 + (speed * sigma_time_s) ** 2
    log_g = -0.5 * float(res @ res) / var - np.log(2 * np.pi * var)
    radius = max(1000.0, 6 * np.sqrt(var))  # spoof alternative: anywhere nearby
    log_s = -np.log(np.pi * radius**2)
    llr = min(0.0, log_g - log_s)
    climb = abs(cur_enu[2] - prev_enu[2])
    if climb > max_climb_mps * dt + 100.0:
        llr -= 3.0
    return float(llr)


# ---- 3. Barometric vs GPS altitude ------------------------------------------------

def altitude_consensus_llr(alt_baro_m, alt_geom_m, peers_baro, peers_offset, *,
                           sigma_own_m=20.0, min_peers=4, spread_m=1000.0, margin_m=500.0):
    """Is this aircraft's GPS-minus-barometric altitude in line with its neighbors'?

    A careful spoofer can copy the local offset, so the engine only lets this check
    lower trust (it clips positive values to 0).

    The gap between GPS altitude and pressure altitude depends on today's weather, so
    every honest aircraft in the area shares it (growing roughly linearly with
    altitude when it's warmer or colder than standard). Fit that line on the other
    trusted aircraft and see if this one fits. Returns (llr, residual_m), or (0, None)
    when there aren't enough peers or this aircraft is outside their altitude range.
    """
    peers_baro = np.asarray(peers_baro, float)
    peers_offset = np.asarray(peers_offset, float)
    if peers_baro.size < min_peers:
        return 0.0, None
    keep = np.ones(peers_baro.size, bool)
    for _ in range(2):  # fit, drop outliers, refit
        if keep.sum() < min_peers:
            return 0.0, None
        used = keep
        if np.ptp(peers_baro[used]) > 1000:
            coef = np.polyfit(peers_baro[used], peers_offset[used], 1)
        else:  # too little altitude spread to fit a slope reliably
            coef = np.array([0.0, np.median(peers_offset[used])])
        resid = peers_offset - np.polyval(coef, peers_baro)
        scale = max(10.0, robust_std(resid[used]))
        keep = np.abs(resid) < 3.5 * scale
    # Don't extrapolate. The fit only knows the gap where the neighbors are: a line
    # through low traffic says little about an airliner far above it. On the Dec 10
    # public-feed recording every altitude penalty came from exactly that. Outside the
    # neighbors' altitude range, plus a small margin, the check has nothing to say.
    if not peers_baro[used].min() - margin_m <= alt_baro_m <= peers_baro[used].max() + margin_m:
        return 0.0, None
    own = (alt_geom_m - alt_baro_m) - float(np.polyval(coef, alt_baro_m))
    var = scale**2 + sigma_own_m**2
    log_g = gauss_logpdf(own, 0.0, var)
    log_s = -np.log(2 * spread_m)  # spoofed: anywhere within +-spread_m
    return float(log_g - log_s), float(own)


# ---- 4. Camera angle of arrival ----------------------------------------------------

@dataclass
class DetectionModel:
    """What the camera does with a real aircraft. These defaults are guesses; the plan
    is to measure them from honest tracks once the camera is up."""
    pd_max: float = 0.8
    range_50_m: float = 4000.0  # range where detection chance halves
    width_m: float = 800.0
    sigma_deg: float = 0.3  # scatter of a detection around the true direction
    look_radius_deg: float = 15.0  # how far around the claimed direction we look
    clutter_per_sq_deg: float = 2e-4  # unexplained detections (birds, untracked aircraft)
    real_nearby: float = 0.5  # if the claimed position is false, chance the real
    #                           aircraft is nonetheless somewhere in the circle

    def pd(self, range_m) -> float:
        return float(self.pd_max / (1.0 + np.exp((range_m - self.range_50_m) / self.width_m)))


def camera_llr(nearest_deg: float | None, pd: float, model: DetectionModel) -> float:
    """Compare where the aircraft claims to be with what the camera actually sees.

    We look in a circle around the claimed direction, at the nearest detection that no
    other track explains.
      genuine: with chance pd it's detected, scattered around the claimed direction by
               sigma_deg (2D normal); anything else in the circle is clutter.
      spoofed: with chance pd * real_nearby a real aircraft is somewhere in the circle
               (a GPS-spoofed aircraft is real, just not where it says); plus clutter.
    A detection on the claimed spot is strong support, a miss is mild evidence
    against, and a detection that is clearly offset is strong evidence of a false
    position.
    """
    r = model.look_radius_deg
    area = np.pi * r**2
    lam = model.clutter_per_sq_deg
    if nearest_deg is None or nearest_deg > r:
        return float(np.log((1 - pd) / (1 - pd * model.real_nearby)))
    s2 = model.sigma_deg**2
    hit = np.exp(-0.5 * nearest_deg**2 / s2) / (2 * np.pi * s2)
    p_g = pd * hit + (1 - pd) * lam
    p_s = pd * model.real_nearby / area + lam
    return float(np.log(p_g / p_s))
