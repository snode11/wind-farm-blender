"""Change the mean speed of a TurbSim box from the turbulence library while keeping its turbulence.

The mean profile moves linearly from the speed of the background box to the end speed. InflowWind
advects the box at its uRef, so a turbine at solver position x meets the change at start + x/uRef.
A periodic box also supplies the wind downstream of x=0 at time zero, so it returns to its start
speed before that part. ``usable_until_s`` records how long x=0 keeps the end speed.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.inflow.generate_gust import derive_box, latest_change
from wfrl.executables import default_scratch_root
from wfrl.inflow import ramp_key
from wfrl.windcond import WS_BOUNDS

RETURN_SECONDS = 10.0


def turbulence_factor(speed, start_speed):
    """Constant-TI fluctuation scale (speed / start_speed) when mean speed changes from start_speed to speed."""
    return np.asarray(speed, dtype=float) / start_speed


def ramp_times(coverage, period, duration, start):
    """Return when x=0 leaves the end speed and when the box is back at its start speed."""
    returned = latest_change(coverage, period)
    upstream = max(0.0, -min(coverage["high_domain"]["X0_High"])) / coverage["advection_speed_mps"]
    usable = returned - RETURN_SECONDS - upstream
    if start + duration > usable:
        raise ValueError(f"渐变须在 {usable:.1f}s 前完成，当前为 {start + duration:g}s；请改用更长的背景风盒")
    return usable, returned


def generate_ramp(base, *, end_speed, duration, start, library_dir=None, scratch_root=None):
    """Publish one ramp box beside its background box and return the new manifest entry."""
    end_speed, duration, start = ramp_key(end_speed, duration, start)
    if not WS_BOUNDS[0] <= end_speed <= WS_BOUNDS[1]:
        raise ValueError(f"结束风速须在 {WS_BOUNDS[0]:g} 到 {WS_BOUNDS[1]:g} m/s 之间")

    def change_mean(wind, background):
        start_speed = background["wind_speed_mps"]
        if end_speed == start_speed:
            raise ValueError("结束风速与背景风盒的风速相同")
        usable, returned = ramp_times(background["coverage"], len(wind["t"]) * wind["dt"], duration, start)
        speed = np.interp(wind["t"], [start, start + duration, returned - RETURN_SECONDS, returned],
                          [start_speed, end_speed, end_speed, start_speed])
        factor = turbulence_factor(speed, start_speed)
        for field in ("u", "uTwr"):
            values = wind[field]
            if not values.size:
                continue
            # The mean profile varies with height only; the rest of the box is turbulence.
            mean = values[0].mean(axis=tuple(range(values[0].ndim - 1)))
            shape = (-1,) + (1,) * (values[0].ndim - 1)
            values *= factor.reshape(shape)
            values[0] += mean * (speed / start_speed - factor).reshape(shape)
        return {"start_speed_mps": start_speed, "usable_until_s": usable, "returned_s": returned,
                "end_turbulence_factor": float(turbulence_factor(end_speed, start_speed))}

    return derive_box(base, "ramp", {"end_speed_mps": end_speed, "duration_s": duration, "start_s": start},
                      change_mean, library_dir=library_dir, scratch_root=scratch_root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True,
                        help="background box, whose speed is the start speed: library name or bts:U,TI,seed")
    parser.add_argument("--end-speed", type=float, required=True, help="mean speed after the change at 90 m, m/s")
    parser.add_argument("--duration", type=float, required=True, help="length of the change, seconds")
    parser.add_argument("--start", type=float, required=True,
                        help="solver time at x=0, seconds; includes the scene warm-up of about 105 s")
    parser.add_argument("--library-dir", type=Path)
    parser.add_argument("--scratch-root", default=default_scratch_root())
    args = vars(parser.parse_args(argv))
    try:
        entry = generate_ramp(args.pop("base"), **args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    ramp = entry["ramp"]
    arrivals = ", ".join(f"{value:.1f}s" for value in ramp["arrival_s"])
    print(f"Saved {entry['name']}: {ramp['start_speed_mps']:g} to {ramp['end_speed_mps']:g} m/s over "
          f"{ramp['duration_s']:g}s, starts at turb3_row turbines at {arrivals}")
    completed = ramp["arrival_s"][-1] + ramp["duration_s"]
    print(f"End the simulation before {ramp['usable_until_s']:.0f}s; the last turbine completes the change at "
          f"{completed:.0f}s" + (" (too late: use a longer background box)"
                                 if completed > ramp["usable_until_s"] else ""))


if __name__ == "__main__":
    main()
