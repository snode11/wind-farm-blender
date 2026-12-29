#!/usr/bin/env python3
"""Azimuth order tracking, frequency-domain decomposition and covariance-driven SSI."""

import argparse
import json
import math
import re
from pathlib import Path

import numpy as np
from scipy import linalg, ndimage, optimize, signal, stats

BAND = (0.25, 4.2)
ORDERS = tuple(range(4, 27, 2))
GATES = {
    "relative_frequency": 0.018,
    "relative_damping": 0.28,
    "absolute_damping": 0.005,
    "mac": 0.90,
    "consecutive_orders": 3,
    "maximum_damping": 0.20,
    "minimum_fdd_mac": 0.58,
    "fdd_prominence_db": 3.0,
    "strong_order_to_signal": 0.15,
    "local_residual_to_signal": 0.35,
    "phase_amplitude_floor": 0.02,
}
SYNTHETIC_ORDERS = (1, 3, 6, 7)
MATCHING = {"max_relative_frequency_difference": 0.12, "minimum_mac": 0.65}


def mac(a, b):
    den = np.vdot(a, a).real * np.vdot(b, b).real
    return float(np.clip(abs(np.vdot(a, b)) ** 2 / den, 0, 1)) if den else 0.0


def pole_properties(lam):
    return (
        float(abs(lam) / (2 * np.pi)),
        float(abs(lam.imag) / (2 * np.pi)),
        float(-lam.real / abs(lam)),
    )


def order_tracking(t, azimuth_deg, y, orders=None):
    """Fit phase-locked terms on a uniform angle grid; subtract only those terms in time."""
    t, azimuth_deg, y = map(np.asarray, (t, azimuth_deg, y))
    if (
        y.ndim != 2
        or len(t) < 80
        or azimuth_deg.shape != t.shape
        or y.shape[0] != len(t)
    ):
        raise ValueError("expected one synchronous record of at least 80 samples")
    if not all(np.isfinite(a).all() for a in (t, y, azimuth_deg)):
        raise ValueError("select a contiguous valid window; missing data in OMA record")
    dt = np.diff(t)
    theta = np.unwrap(np.deg2rad(azimuth_deg))
    if (
        np.any(np.diff(theta) <= 0)
        or dt[0] <= 0
        or not np.allclose(dt, np.median(dt), rtol=0.002, atol=1e-7)
    ):
        raise ValueError("expected forward measured azimuth and uniform timestamps")
    revs = (theta[-1] - theta[0]) / (2 * np.pi)
    if revs < 2:
        raise ValueError("order tracking requires two measured revolutions")
    k = max(1, min(len(t) // 8, round(1 / np.median(dt))))
    turn_hz = (theta[k:] - theta[:-k]) / (2 * np.pi * (t[k:] - t[:-k]))
    lo, hi = np.quantile(turn_hz, [0.01, 0.99])
    if orders is None:
        orders = range(1, math.ceil(BAND[1] / lo) + 1)
    orders = tuple(orders)
    if not orders:
        return y.copy(), {
            "revolutions": float(revs),
            "samples_per_rev": None,
            "rpm_p01_p99": [float(60 * lo), float(60 * hi)],
            "orders": [],
        }
    if len(set(orders)) != len(orders) or any(int(n) != n or n <= 0 for n in orders):
        raise ValueError("positive distinct harmonic orders required")
    if max(orders) * turn_hz.max() >= 0.5 / np.median(dt):
        raise ValueError(
            "requested rotor harmonic exceeds the sampled Nyquist frequency"
        )
    per_rev = max(128, int(np.ceil(len(t) / revs)), 8 * max(orders))
    angle = np.linspace(theta[0], theta[-1], math.ceil(revs * per_rev) + 1)
    eq = np.column_stack([np.interp(angle, theta, v) for v in y.T])
    phase = angle[:, None] * np.array(orders)
    design = np.column_stack(
        (
            np.ones_like(angle),
            (angle - angle.mean()) / np.ptp(angle),
            np.cos(phase),
            np.sin(phase),
        )
    )
    coeff = linalg.lstsq(design, eq, lapack_driver="gelsy")[0]
    nh = len(orders)
    fitted = design[:, 2:] @ coeff[2:]
    cleaned = y - np.column_stack([np.interp(theta, angle, v) for v in fitted.T])
    again = np.column_stack([np.interp(angle, theta, v) for v in cleaned.T])

    def amplitudes(d, x):
        c = linalg.lstsq(d, x, lapack_driver="gelsy")[0]
        return np.hypot(c[2 : 2 + nh], c[2 + nh :])

    before = np.hypot(coeff[2 : 2 + nh], coeff[2 + nh :])
    after = amplitudes(design, again)
    # Local fits expose phase/amplitude drift hidden by a single whole-window projection.
    blocks = np.array_split(np.arange(len(angle)), max(1, min(6, int(revs // 2))))
    local = np.median([amplitudes(design[idx], again[idx]) for idx in blocks], axis=0)
    scale = np.maximum(np.std(y, axis=0), np.finfo(float).tiny)
    detail = []
    for j, n in enumerate(orders):
        detail.append(
            {
                "n": int(n),
                "band_hz": [float(n * lo), float(n * hi)],
                "before": before[j].tolist(),
                "after": after[j].tolist(),
                "local_after": local[j].tolist(),
                "coherent_to_signal": float(np.max(before[j] / scale)),
                "local_after_to_signal": float(np.max(local[j] / scale)),
            }
        )
    return cleaned, {
        "revolutions": float(revs),
        "samples_per_rev": per_rev,
        "rpm_p01_p99": [float(60 * lo), float(60 * hi)],
        "orders": detail,
    }


def fdd(y, fs, band=BAND):
    """Welch cross-PSD with positive-frequency vectors in the Y times Y* convention."""
    nseg = min(round(48 * fs), len(y) // 3)
    if nseg < 16:
        raise ValueError("record too short for overlapping FDD segments")
    w = signal.windows.hann(nseg, sym=False)
    windows = np.stack(
        [y[i : i + nseg] for i in range(0, len(y) - nseg + 1, nseg // 2)]
    )
    yf = np.fft.rfft(
        (windows - windows.mean(axis=1, keepdims=True)) * w[None, :, None], axis=1
    )
    freqs = np.fft.rfftfreq(nseg, 1 / fs)
    valid = (freqs >= band[0]) & (freqs <= band[1])
    yf, freqs = yf[:, valid], freqs[valid]
    if len(freqs) < 3:
        raise ValueError("frequency band contains fewer than three Welch bins")
    spectra = (
        2
        * np.einsum("wfc,wfd->fcd", yf, yf.conj(), optimize=True)
        / (len(windows) * fs * np.dot(w, w))
    )
    sv, vec = np.linalg.eigh(spectra)
    sv, vec = np.maximum(sv[:, ::-1], 0), vec[:, :, ::-1]
    peaks = []
    for rank in range(min(2, y.shape[1])):
        db = 10 * np.log10(np.maximum(sv[:, rank], 1e-20))
        smooth = ndimage.gaussian_filter1d(db, 1.0)
        hits, meta = signal.find_peaks(smooth, prominence=GATES["fdd_prominence_db"])
        for i, p in zip(hits, meta["prominences"]):
            peaks.append(
                {
                    "index": int(i),
                    "rank": rank,
                    "fdd_hz": float(freqs[i]),
                    "prominence_db": float(p),
                    "vector": vec[i, :, rank],
                }
            )
    return {
        "frequencies": freqs,
        "singular_values": sv,
        "peaks": peaks,
        "df": fs / nseg,
        "segments": len(windows),
        "nperseg": nseg,
    }


def ssi_cov(y, fs, rows=32, orders=ORDERS, band=BAND):
    """Positive-lag output covariances and shifted extended observability matrices."""
    nt, nc = y.shape
    if rows < 3 or 2 * rows >= nt or max(orders) >= (rows - 1) * nc:
        raise ValueError("SSI block rows, channels and model orders are incompatible")
    # For many full-span measurements, uniformly distributed reference channels bound SVD size.
    refs = np.unique(np.linspace(0, nc - 1, min(8, nc), dtype=int))
    ref = y[:, refs]
    cov = np.stack([y[k:].T @ ref[:-k] / (nt - k) for k in range(1, 2 * rows)])
    hankel = cov[np.add.outer(np.arange(rows), np.arange(rows))].transpose(0, 2, 1, 3)
    u, s, _ = linalg.svd(
        hankel.reshape(rows * nc, -1), full_matrices=False, check_finite=False
    )
    obs = u[:, : max(orders)] * np.sqrt(s[: max(orders)])
    diagrams, previous, next_track = [], [], 0
    for order in orders:
        if s[order - 1] <= s[0] * 1e-13:
            break
        x = obs[:, :order]
        a = linalg.lstsq(x[:-nc], x[nc:], lapack_driver="gelsy")[0]
        roots, vectors = linalg.eig(a)
        modes = []
        for i, root in enumerate(roots):
            if root.imag <= 1e-9 or abs(root) < 1e-12:
                continue
            lam = fs * np.log(root)
            fn, fd, z = pole_properties(lam)
            if not band[0] <= fn <= band[1]:
                continue
            modes.append(
                {
                    "order": order,
                    "fn_hz": fn,
                    "fd_hz": fd,
                    "zeta": z,
                    "lambda": [float(lam.real), float(lam.imag)],
                    "vector": x[:nc] @ vectors[:, i],
                    "track": next_track,
                    "streak": 1,
                    "stable_f": False,
                    "stable_zeta": False,
                    "stable_mac": False,
                    "mac_previous": None,
                    "stable": False,
                }
            )
            next_track += 1
        if previous and modes:
            distance = np.empty((len(previous), len(modes)))
            for i, p in enumerate(previous):
                for j, m in enumerate(modes):
                    distance[i, j] = (
                        abs(m["fn_hz"] / p["fn_hz"] - 1) / GATES["relative_frequency"]
                        + (1 - mac(p["vector"], m["vector"])) * 5
                    )
            for i, j in zip(*optimize.linear_sum_assignment(distance)):
                p, m = previous[i], modes[j]
                m["mac_previous"] = mac(m["vector"], p["vector"])
                m["stable_f"] = (
                    abs(m["fn_hz"] / p["fn_hz"] - 1) <= GATES["relative_frequency"]
                )
                m["stable_zeta"] = abs(m["zeta"] - p["zeta"]) <= max(
                    GATES["absolute_damping"],
                    abs(p["zeta"]) * GATES["relative_damping"],
                )
                m["stable_mac"] = m["mac_previous"] >= GATES["mac"]
                m["stable"] = (
                    m["stable_f"]
                    and m["stable_zeta"]
                    and m["stable_mac"]
                    and min(m["zeta"], p["zeta"]) > 0
                )
                if m["stable"]:
                    m["track"], m["streak"] = p["track"], p["streak"] + 1
        diagrams.extend(modes)
        previous = modes
    return diagrams


def blade_groups(labels):
    groups = {}
    for j, name in enumerate(labels):
        m = re.fullmatch(r"B([123])(.+)", name)
        if m:
            groups.setdefault(m[2], {})[int(m[1])] = j
    return groups


def mbc_transform(y, azimuth, labels):
    groups = blade_groups(labels)
    if sum(len(v) for v in groups.values()) != len(labels) or any(
        len(v) != 3 for v in groups.values()
    ):
        raise ValueError("MBC requires matched channel triplets B1/B2/B3")
    ang = np.deg2rad(azimuth[:, None] + np.array([0, 120, 240]))
    result = np.empty_like(y)
    for ids in groups.values():
        ix = [ids[k] for k in (1, 2, 3)]
        x = y[:, ix]
        result[:, ix] = np.column_stack(
            (
                x.mean(axis=1),
                (2 / 3) * (x * np.cos(ang)).sum(axis=1),
                (2 / 3) * (x * np.sin(ang)).sum(axis=1),
            )
        )
    return result


def shape_report(vector, labels, mbc, ref_azimuth):
    v = vector.copy()
    groups = blade_groups(labels)
    if mbc:
        a = np.deg2rad(ref_azimuth + np.array([0, 120, 240]))
        for ids in groups.values():
            ix = [ids[b] for b in (1, 2, 3)]
            coll, cosine, sine = v[ix]
            v[ix] = coll + np.cos(a) * cosine + np.sin(a) * sine
    amp = np.abs(v)
    floor = GATES["phase_amplitude_floor"]
    ref = 0 if amp[0] > floor * amp.max() else int(np.argmax(amp))
    v = v / amp.max() * np.exp(-1j * np.angle(v[ref]))
    phases = {}
    for key, ids in groups.items():
        if 1 not in ids:
            continue
        refv = v[ids[1]]
        phases[key] = {
            f"B{b}-B1": (
                float(np.angle(v[ix] * refv.conjugate(), deg=True))
                if min(abs(v[ix]), abs(refv)) > floor
                else None
            )
            for b, ix in ids.items()
            if b != 1
        }
    return {
        "phase_reference": labels[ref],
        "components_re_im": {
            name: [float(z.real), float(z.imag)] for name, z in zip(labels, v)
        },
        "cross_blade_phase_deg": phases,
    }


def stable_representatives(diagram):
    groups = {}
    for m in diagram:
        groups.setdefault(m["track"], []).append(m)
    reps = []
    for track in groups.values():
        if len(track) < GATES["consecutive_orders"]:
            continue
        f, z = np.median([[p["fn_hz"], p["zeta"]] for p in track], axis=0)
        p = min(track, key=lambda m: abs(m["fn_hz"] / f - 1) + abs(m["zeta"] - z))
        reps.append(dict(p, orders_in_track=[m["order"] for m in track]))
    # A broken chain may identify the same pole again at higher model order.
    kept = []
    for m in sorted(reps, key=lambda m: -len(m["orders_in_track"])):
        if not any(
            abs(m["fn_hz"] / p["fn_hz"] - 1) < 0.018
            and mac(m["vector"], p["vector"]) > 0.90
            for p in kept
        ):
            kept.append(m)
    return kept


def analyse(
    t,
    azimuth,
    y,
    labels,
    *,
    harmonics=None,
    mbc=False,
    reference_azimuth=0.0,
    startup=False,
    rows=32,
    orders=ORDERS,
    band=BAND,
    decimation=1,
):
    """Remove rotor orders at the input rate, then optionally decimate for FDD and SSI."""
    t, y, azimuth = map(np.asarray, (t, y, azimuth))
    if y.ndim != 2 or len(set(labels)) != len(labels) or len(labels) != y.shape[1]:
        raise ValueError("one distinct label required per measurement column")
    if not isinstance(decimation, (int, np.integer)) or decimation < 1:
        raise ValueError("decimation must be a positive integer")
    cleaned, tracking = order_tracking(t, azimuth, y, harmonics)
    if mbc:
        cleaned = mbc_transform(cleaned, azimuth, labels)
    if decimation > 1:
        if band[1] >= 0.5 / (decimation * np.median(np.diff(t))):
            raise ValueError("OMA band reaches decimated Nyquist")
        cleaned = signal.decimate(cleaned, decimation, axis=0, ftype="fir", zero_phase=True)
        t = t[::decimation]
    centered = signal.detrend(cleaned, axis=0)
    scale = centered.std(axis=0)
    if np.any(scale <= np.finfo(float).eps):
        raise ValueError("constant or degenerate observation channel")
    x = centered / scale
    fs = 1 / np.median(np.diff(t))
    if band[1] >= fs / 2:
        raise ValueError("OMA band reaches Nyquist")
    spectrum = fdd(x, fs, band)
    model_orders = [o for o in orders if o < (rows - 1) * y.shape[1]]
    diagram = ssi_cov(x, fs, rows, model_orders, band)
    poles = stable_representatives(diagram)
    peaks = spectrum["peaks"]
    matches = {}
    if peaks and poles:
        costs = np.full((len(poles), len(peaks)), 1e6)
        for i, p in enumerate(poles):
            for j, pk in enumerate(peaks):
                d = abs(pk["fdd_hz"] - p["fn_hz"])
                tol = max(2 * spectrum["df"], min(0.12, 1.6 * p["zeta"]) * p["fn_hz"])
                similarity = mac(pk["vector"], p["vector"])
                if d <= tol and similarity >= GATES["minimum_fdd_mac"]:
                    costs[i, j] = d / tol + 2 * (1 - similarity)
        for i, j in zip(*optimize.linear_sum_assignment(costs)):
            if costs[i, j] < 1e6:
                matches[i] = j

    def describe(p, pk):
        f = p["fn_hz"] if p else pk["fdd_hz"]
        reasons = []
        if startup:
            reasons.append("startup_only")
        if not p:
            reasons.append("no_stable_ssi_track")
        if not pk:
            reasons.append("no_matching_fdd_peak")
        z = p["zeta"] if p else None
        if p and not 0 < z <= GATES["maximum_damping"]:
            reasons.append("damping_out_of_range")
        close, frames = [], []
        for h in tracking["orders"]:
            # The cyclic MBC projections translate a rotor order to both adjacent orders.
            sidebands = (h["n"] - 1, h["n"], h["n"] + 1) if mbc else (h["n"],)
            for order in sidebands:
                lo, hi = (bound * order / h["n"] for bound in h["band_hz"])
                rayleigh = 2 / (t[-1] - t[0])
                if not lo - rayleigh <= f <= hi + rayleigh:
                    continue
                close.append(h["n"])
                frames.append({"blade_order": h["n"], "analysis_order": order})
                if h["coherent_to_signal"] > GATES["strong_order_to_signal"] and (
                    max(abs(f - lo), abs(f - hi)) < rayleigh
                    or h["local_after_to_signal"] > GATES["local_residual_to_signal"]
                ):
                    reasons.append("unresolved_rotor_harmonic")
        if p and z * f * (t[-1] - t[0]) < 1:
            reasons.append("insufficient_decay_time")
        mode = {
            "fn_hz": f if p else None,
            "fd_hz": p["fd_hz"] if p else None,
            "zeta": z,
            "lambda": p["lambda"] if p else None,
            "fdd_hz": pk["fdd_hz"] if pk else None,
            "fdd_rank": pk["rank"] + 1 if pk else None,
            "fdd_prominence_db": pk["prominence_db"] if pk else None,
            "fdd_ssi_mac": mac(pk["vector"], p["vector"]) if p and pk else None,
            "orders_in_track": p["orders_in_track"] if p else [],
            "near_orders": sorted(set(close)),
            "harmonic_frame_matches": frames,
            "usable": not reasons,
            "reasons": sorted(set(reasons)),
        }
        if p:
            mode["ssi_shape"] = shape_report(
                p["vector"] * scale, labels, mbc, reference_azimuth
            )
        if pk:
            mode["fdd_shape"] = shape_report(
                pk["vector"] * scale, labels, mbc, reference_azimuth
            )
        return mode

    modes = [
        describe(p, peaks[matches[i]] if i in matches else None)
        for i, p in enumerate(poles)
    ]
    modes += [
        describe(None, pk) for j, pk in enumerate(peaks) if j not in matches.values()
    ]
    modes.sort(key=lambda m: m["fn_hz"] or m["fdd_hz"])
    return {
        "labels": list(labels),
        "basis": "MBC fixed-frame poles" if mbc else "rotating blade measurements",
        "shape_azimuth_deg": reference_azimuth if mbc else None,
        "fs_hz": float(fs),
        "window_s": [float(t[0]), float(t[-1])],
        "samples": len(t),
        "tracking": tracking,
        "component_scale": scale.tolist(),
        "parameters": {
            **({"decimation": int(decimation)} if decimation > 1 else {}),
            "ssi_rows": rows,
            "ssi_orders": model_orders,
            "band_hz": list(band),
            "gates": GATES,
            "welch_window": "periodic Hann, 50% overlap, constant detrend per segment",
            "harmonics": [h["n"] for h in tracking["orders"]],
        },
        "fdd": {
            "df_hz": float(spectrum["df"]),
            "segments": spectrum["segments"],
            "nperseg": spectrum["nperseg"],
            "frequency_hz": spectrum["frequencies"].tolist(),
            "leading_singular_values": spectrum["singular_values"][
                :, : min(3, y.shape[1])
            ].tolist(),
        },
        "stabilization": [
            {k: v for k, v in m.items() if k not in ("vector", "lambda")}
            for m in diagram
        ],
        "candidates": modes,
    }


def synthetic(seed, crossing=False, seconds=600, fs=20, snr_db=20):
    """Stationary, exactly sampled, independent white-force oscillators with complex readouts."""
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds * fs)) / fs
    freq = np.array([0.68, 1.08, 1.95, 3.75])
    damping = np.array([0.15, 0.01, 0.05, 0.025])
    spatial = np.array(
        [[0.45, 0.15, -0.85, 0.22], [1.0, 0.30, 0.47, 0.18], [0.18, 1.0, 0.13, 0.90]]
    )
    blade_phase = np.deg2rad([[0, 0, 0, 0], [12, 117, 165, -90], [-8, -119, 40, 105]])
    shapes = np.vstack([spatial * np.exp(1j * p) for p in blade_phase])
    labels = [
        f"B{b}{k}" for b in (1, 2, 3) for k in ("N025_TDxr", "N049_TDxr", "N049_TDyr")
    ]
    structural = np.zeros((len(t), len(labels)))
    for j, (f, z) in enumerate(zip(freq, damping)):
        w = 2 * np.pi * f
        # State is displacement and velocity/omega, both with unit stationary variance.
        ad = linalg.expm(np.array([[0, w], [-w, -2 * z * w]]) / fs)
        chol = linalg.cholesky(np.eye(2) - ad @ ad.T, lower=True)
        eps = rng.normal(size=(len(t) - 1, 2)) @ chol.T
        state = np.empty((len(t), 2))
        state[0] = rng.normal(size=2)
        for i, innovation in enumerate(eps, 1):
            state[i] = ad @ state[i - 1] + innovation
        hv = shapes[:, j].imag / np.sqrt(1 - z * z)
        hq = shapes[:, j].real + z * hv
        structural += state @ np.stack([hq, hv])
    noise = rng.normal(size=structural.shape)
    noise *= structural.std(axis=0) / noise.std(axis=0) * 10 ** (-snr_db / 20)
    rpm, ripple = (9.26, 0.72) if crossing else (8.10, 0.18)
    rpm = rpm + ripple * np.sin(2 * np.pi * t / 143 + 0.31)
    angle = np.r_[0.0, np.cumsum((rpm[:-1] + rpm[1:]) * (np.pi / 60) / fs)]
    harmonics = np.zeros_like(structural)
    for n, amp in zip(SYNTHETIC_ORDERS, (1.4, 1.0, 0.8, 1.35)):
        phases = rng.uniform(-np.pi, np.pi, len(labels))
        harmonics += amp * np.cos(n * angle[:, None] + phases)
    clean = structural + noise
    return (
        t,
        np.rad2deg(angle) % 360,
        clean + harmonics,
        labels,
        freq,
        damping,
        shapes,
        clean,
    )


def match_modes(freq, shapes, candidates, labels):
    """One-to-one correspondence using frequency and complex shape in a common basis."""
    similarity = np.empty((len(freq), len(candidates)))
    for i in range(len(freq)):
        for j, c in enumerate(candidates):
            v = c["ssi_shape"]["components_re_im"]
            similarity[i, j] = mac(
                shapes[:, i], np.array([complex(*v[k]) for k in labels])
            )
    return match_frequencies(freq, candidates, similarity)


def match_frequencies(freq, candidates, similarity):
    """Assign modes or clusters using their frequency and shape similarity matrix."""
    cost = np.full((len(freq), len(candidates)), 1e6)
    for i, f in enumerate(freq):
        for j, c in enumerate(candidates):
            difference = abs(c["fn_hz"] / f - 1)
            if (
                difference < MATCHING["max_relative_frequency_difference"]
                and similarity[i, j] >= MATCHING["minimum_mac"]
            ):
                cost[i, j] = 4 * difference + 1 - similarity[i, j]
    return [
        (int(i), int(j), float(similarity[i, j]))
        for i, j in zip(*optimize.linear_sum_assignment(cost))
        if cost[i, j] < 1e6
    ]


def relative_sd_c1(fn, zeta, duration):
    return np.sqrt(zeta / (np.pi * fn * duration))


def match_truth(result, freq, shapes, labels):
    candidates = [c for c in result["candidates"] if c["fn_hz"] is not None]
    matched = [None] * len(freq)
    for i, j, similarity in match_modes(freq, shapes, candidates, labels):
        c = candidates[j]
        matched[i] = {
            "fn_hz": c["fn_hz"],
            "zeta": c["zeta"],
            "mac": similarity,
            "usable": c["usable"],
            "reasons": c["reasons"],
            "near_orders": c["near_orders"],
        }
    return matched


def synthetic_validation(realizations=32, first_seed=461901, fs=40):
    if realizations < 3:
        raise ValueError("at least three independent realizations for sample SD")
    out = {
        "duration_s": 600,
        "fs_hz": fs,
        "structural_to_sensor_noise_db_per_channel": 20,
        "n": realizations,
        "seed_start": first_seed,
        "paired_conditions": True,
        "truth_matching": MATCHING,
        "conditions": {},
    }
    for crossing in (False, True):
        runs, example = [], None
        for seed in range(first_seed, first_seed + realizations):
            t, az, y, labels, f, z, shapes, free = synthetic(seed, crossing, fs=fs)
            if "truth" not in out:
                out["truth"] = [
                    {
                        "fn_hz": float(fn),
                        "zeta": float(zi),
                        "lambda_re_im": [
                            float(-2 * np.pi * fn * zi),
                            float(2 * np.pi * fn * np.sqrt(1 - zi**2)),
                        ],
                        "components_re_im": {
                            label: [float(v.real), float(v.imag)]
                            for label, v in zip(labels, shapes[:, i])
                        },
                    }
                    for i, (fn, zi) in enumerate(zip(f, z))
                ]
            res = analyse(t, az, y, labels, harmonics=SYNTHETIC_ORDERS)
            matches = match_truth(res, f, shapes, labels)
            n_usable = sum(m["usable"] for m in res["candidates"])
            runs.append(
                {
                    "seed": seed,
                    "modes": matches,
                    "usable_candidates": n_usable,
                    "unmatched_usable": n_usable
                    - sum(bool(m and m["usable"]) for m in matches),
                }
            )
            if example is None:
                # Paired pole estimates before contamination, with the same stochastic record.
                ref = analyse(t, az, free, labels, harmonics=())
                raw = analyse(t, az, y, labels, harmonics=())
                example = {
                    "harmonic_free_matched": match_truth(ref, f, shapes, labels),
                    "unfiltered_with_harmonics_matched": match_truth(
                        raw, f, shapes, labels
                    ),
                    "with_harmonics_matched": matches,
                    "tracking": res["tracking"],
                    "parameters": res["parameters"],
                    "stabilization": res["stabilization"],
                    "candidates": res["candidates"],
                    "fdd": res["fdd"],
                }
        summary = []
        for i, (fn, zi) in enumerate(zip(f, z)):
            matched = [r["modes"][i] for r in runs if r["modes"][i] is not None]
            usable = [m for m in matched if m["usable"]]
            line = {
                "true_hz": fn,
                "true_zeta": zi,
                "matched": len(matched),
                "usable": len(usable),
                "all_realizations": realizations,
                "nominal_relative_sd_c1": relative_sd_c1(fn, zi, 600),
            }
            for key, group in (
                ("matched_statistics", matched),
                ("usable_statistics", usable),
            ):
                if len(group) < 2:
                    line[key] = None
                    continue
                freq = np.array([m["fn_hz"] for m in group])
                dz = np.array([m["zeta"] for m in group]) - zi
                sd = float(freq.std(ddof=1))
                c = sd / fn / line["nominal_relative_sd_c1"]
                dof = len(freq) - 1
                line[key] = {
                    "mean_frequency_hz": float(freq.mean()),
                    "sd_hz": sd,
                    "relative_sd": sd / fn,
                    "mean_bias_hz": float(freq.mean() - fn),
                    "frequency_rmse_hz": float(np.mean((freq - fn) ** 2) ** 0.5),
                    "damping_bias": float(dz.mean()),
                    "damping_mae": float(abs(dz).mean()),
                    "mean_mac": float(np.mean([m["mac"] for m in group])),
                    "c": c,
                    "c_normal_95": (
                        c * np.sqrt(dof / stats.chi2.ppf([0.975, 0.025], dof))
                    ).tolist(),
                }
            summary.append(line)
        out["conditions"]["7P_crossing" if crossing else "7P_clear"] = {
            "summary": summary,
            "runs": runs,
            "example": example,
        }
    return out


def native_analysis(
    path,
    channels=None,
    *,
    window=None,
    mbc=False,
    harmonics=None,
    startup=False,
    reference_azimuth=0.0,
):
    if __package__:
        from . import operating_pilot as pilot
    else:
        import operating_pilot as pilot
    out = pilot.NativeOutput(path)
    nodes = pilot.observation_nodes(out)
    labels = channels or pilot.displacement_names(nodes)
    metadata = path.parent.parent / "record.json"
    record = (
        json.loads(metadata.read_text(encoding="utf-8")) if metadata.is_file() else {}
    )
    native_window = record.get("window", {})
    if "run" in record:
        manifest, digest = pilot.server.load_manifest(path.parents[3])
        if digest != record["run"]["case_manifest_sha256"]:
            raise ValueError("record refers to a different case manifest")
        tips = [f"B{b}N{nodes[-1]}_TDxr" for b in (1, 2, 3)]
        native_window = pilot.stationarity(
            out, manifest["configuration"]["transient_s"], tips
        )
    reason = None
    if native_window.get("reason") == "startup_only" or startup:
        reason = "startup_only"
    elif native_window and not native_window["usable"]:
        reason = "stationarity_gate_failed"
    if window is not None:
        start, stop = window
        dt = np.median(np.diff(out.time))
        if not out.time[0] - dt / 4 <= start < stop <= out.time[-1] + dt * 1.01:
            raise ValueError("analysis window outside native record")
        sl = slice(*np.searchsorted(out.time, np.array(window) - dt * 1e-3))
        if "start_sample" in native_window and sl.start < native_window["start_sample"]:
            reason = "includes_startup"
        elif (
            "stop_sample_exclusive" in native_window
            and sl.stop > native_window["stop_sample_exclusive"]
        ):
            reason = "outside_effective_window"
    elif "start_sample" in native_window:
        sl = slice(
            native_window["start_sample"], native_window["stop_sample_exclusive"]
        )
    else:
        sl = slice(None)
    if not native_window and not startup:
        reason = "unverified_stationarity"
    t = out.time[sl]
    if not len(t):
        raise ValueError("empty analysis window")
    r = analyse(
        t,
        out.read(["Azimuth"])[sl, 0],
        out.read(labels)[sl],
        labels,
        harmonics=harmonics,
        mbc=mbc,
        reference_azimuth=reference_azimuth,
        startup=(reason == "startup_only"),
    )
    if reason:
        for mode in r["candidates"]:
            mode["usable"] = False
            mode["reasons"] = sorted(set([*mode["reasons"], reason]))
    r["window_qualification"] = reason or "passed_startup_gate"
    rpm = out.read(["RotSpeed"])[sl, 0]
    r["units"] = [out.units[out.index[n.replace("_", "")] + 1] for n in labels]
    r["rpm_min_mean_max"] = [float(v) for v in (rpm.min(), rpm.mean(), rpm.max())]
    add_wind_spectrum(r, out, sl)
    return r


def add_wind_spectrum(r, out, sl):
    if "Wind1VelX" not in out.index:
        return
    wind = out.read(["Wind1VelX"])[sl, 0]
    decimation = r["parameters"].get("decimation", 1)
    if decimation > 1:
        wind = signal.decimate(wind, decimation, ftype="fir", zero_phase=True)
    freq, wind_psd = signal.welch(
        wind, fs=r["fs_hz"], nperseg=r["fdd"]["nperseg"]
    )
    for m in r["candidates"]:
        f = m["fn_hz"] or m["fdd_hz"]
        i = int(np.clip(np.argmin(abs(freq - f)), 1, len(freq) - 2))
        m["hub_wind_psd"] = {
            "hz": freq[i - 1 : i + 2].tolist(),
            "m2_s2_per_hz": wind_psd[i - 1 : i + 2].tolist(),
        }


def plot_stability(result, output):
    """Render FDD singular values and the SSI stabilization diagram from saved statistics."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=(8.2, 5.6), layout="constrained")
    FigureCanvasAgg(fig)
    spectrum, ax = fig.subplots(2, 1, sharex=True)
    fdd_result = result["fdd"]
    for i, sv in enumerate(np.asarray(fdd_result["leading_singular_values"]).T):
        spectrum.plot(
            fdd_result["frequency_hz"],
            10 * np.log10(np.maximum(sv, 1e-20)),
            label=f"SV {i + 1}",
        )
    spectrum.set_ylabel("Scaled PSD (dB/Hz)")
    spectrum.legend(ncols=3)
    for h in result["tracking"]["orders"]:
        if h["n"] in SYNTHETIC_ORDERS:
            for axis in (spectrum, ax):
                axis.axvspan(*h["band_hz"], color="#777777", alpha=0.12, linewidth=0)
    symbols = [
        ("Unstable", "x", "#888888"),
        ("Frequency", "+", "#d17b19"),
        ("Freq. and damping", "^", "#2874a6"),
        ("Freq., damping and MAC", "o", "#17603e"),
    ]
    for level, (label, marker, color) in enumerate(symbols):
        points = [
            m
            for m in result["stabilization"]
            if int(m["stable_f"])
            + int(m["stable_f"] and m["stable_zeta"])
            + int(m["stable"])
            == level
        ]
        ax.scatter(
            [m["fn_hz"] for m in points],
            [m["order"] for m in points],
            marker=marker,
            color=color,
            s=24,
            label=label,
        )
    ax.set(
        xlabel="Frequency (Hz)",
        ylabel="SSI model order",
        xlim=result["parameters"]["band_hz"],
    )
    ax.set_yticks(result["parameters"]["ssi_orders"][::2])
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.26), ncols=2)
    ax.grid(axis="y", alpha=0.25)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=160)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument(
        "--input", type=Path, help="synchronized operating_pilot OpenFAST .outb"
    )
    g.add_argument("--synthetic-validation", action="store_true")
    g.add_argument(
        "--plot-from",
        type=Path,
        help="render a saved stabilization diagram to --output",
    )
    p.add_argument(
        "--entry",
        default="",
        help="slash-delimited object path inside the evidence JSON",
    )
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--realizations", type=int, default=32)
    p.add_argument("--synthetic-fs", type=int, choices=(20, 40), default=40)
    p.add_argument("--channels", nargs="+")
    p.add_argument("--harmonics", nargs="+", type=int)
    p.add_argument("--window", nargs=2, type=float, metavar=("START", "STOP"))
    p.add_argument(
        "--startup",
        action="store_true",
        help="demonstration only; flag every candidate",
    )
    p.add_argument("--mbc", action="store_true")
    p.add_argument("--reference-azimuth", type=float, default=0)
    a = p.parse_args()
    if a.plot_from is not None:
        result = json.loads(a.plot_from.read_text(encoding="utf-8"))
        for key in filter(None, a.entry.split("/")):
            result = result[key]
        plot_stability(result, a.output)
        return
    if a.synthetic_validation:
        result = synthetic_validation(a.realizations, fs=a.synthetic_fs)
    else:
        result = native_analysis(
            a.input,
            a.channels,
            window=a.window,
            mbc=a.mbc,
            harmonics=a.harmonics,
            startup=a.startup,
            reference_azimuth=a.reference_azimuth,
        )
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text(
        json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
