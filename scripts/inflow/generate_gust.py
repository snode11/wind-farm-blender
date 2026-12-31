"""Superpose one prescribed gust on a TurbSim box from the turbulence library.

The gust adds the same longitudinal increment to every grid point of a time plane. InflowWind
advects the box at its uRef, so a turbine at solver position x meets the gust at start + x/uRef.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.inflow.generate_turbsim import (GRID_HUB_HEIGHT_M, HUB_HEIGHT_M, ROTOR_DIAMETER_M, _layout,
                                             check_coverage, library_lock, publish_box)
from wfrl.executables import default_scratch_root
from wfrl.inflow import (bts_statistics, file_sha256, gust_key, load_turbulence_manifest,
                         resolve_bts, turbulence_dir, turbulence_name)

MIN_GUST_SAMPLES = 10


def gust_profile(phase):
    """Symmetric 1-cos gust pulse for phase 0 (start) to 1 (end): zero at both ends, peak 1 at 0.5."""
    return (1 - np.cos(2 * np.pi * phase)) / 2


def gust_signal(times, amplitude, duration, start):
    """Longitudinal increment (m/s) at each box time, zero outside the gust."""
    phase = (np.asarray(times) - start) / duration
    active = (phase >= 0) & (phase <= 1)
    signal = np.zeros(len(phase))
    signal[active] = amplitude * gust_profile(phase[active])
    return signal


def latest_change(coverage, period):
    """Box time after which any change would already be upstream of a turbine at time zero.

    The periodic box starts with its last x/uRef seconds between x=0 and x. Wind beyond the
    last high-resolution domain moves away without meeting a turbine.
    """
    domain = coverage["high_domain"]
    x_max = max(x0 + (domain["NX_High"] - 1) * dx
                for x0, dx in zip(domain["X0_High"], np.broadcast_to(domain["dX_High"], len(domain["X0_High"]))))
    return period - x_max / coverage["advection_speed_mps"]


def check_timing(coverage, period, time_step, duration, start):
    """Reject a gust that is unresolved or already upstream of a turbine at time zero."""
    if duration < MIN_GUST_SAMPLES * time_step:
        raise ValueError(f"阵风时长至少需要 {MIN_GUST_SAMPLES * time_step:g}s（{MIN_GUST_SAMPLES} 个风盒时间步）")
    latest = latest_change(coverage, period)
    if start + duration > latest:
        raise ValueError(f"阵风须在 {latest:.1f}s 前结束，当前为 {start + duration:g}s；"
                         "更晚的阵风会在仿真开始时出现在下游机组之间，请改用更长的背景风盒")


def derive_box(base, kind, values, modify, *, library_dir=None, scratch_root=None):
    """Publish a changed copy of a plain library box and return its manifest entry.

    ``kind`` and ``values`` form the name and identity of the box. ``modify(wind, background)``
    edits the TurbSim data in place and returns further fields to record under ``kind``.
    """
    from openfast_toolbox.fastfarm import fastFarmTurbSimExtent
    from openfast_toolbox.io import TurbSimFile

    root = turbulence_dir(library_dir)
    source = Path(resolve_bts(base, library_dir=root))
    with library_lock(root):
        manifest = load_turbulence_manifest(root)
        background = next((entry for entry in manifest["boxes"]
                           if (root / entry["file"]).resolve() == source.resolve()), None)
        if background is None or background.get("gust") or background.get("ramp"):
            raise ValueError(f"背景必须是库中未叠加阵风或渐变的风盒: {base}")
        name = turbulence_name(background["wind_speed_mps"], background["ti"], background["seed"],
                               **{kind: tuple(values.values())})
        if (root / (name + ".bts")).exists() or any(entry["name"] == name for entry in manifest["boxes"]):
            raise FileExistsError(f"拒绝覆盖已有组合 {name}")
        wind = TurbSimFile(str(source))
        if wind["ID"] != 8:
            raise ValueError(f"背景风盒必须为周期文件: {source.name}")
        details = modify(wind, background)
        with tempfile.TemporaryDirectory(prefix="wfrl-wind-", dir=scratch_root or default_scratch_root()) as work:
            bts = Path(work) / (name + ".bts")
            wind.write(str(bts))
            written = TurbSimFile(str(bts))
            error = float(np.abs(written["u"] - wind["u"]).max())
            # BTS stores each component as 16-bit integers over its own range.
            if error > 2 * max(float(np.ptp(component)) for component in wind["u"]) / 65535:
                raise RuntimeError(f"写回的风盒与叠加结果相差 {error:g} m/s")
            statistics = bts_statistics(bts, z_hub=HUB_HEIGHT_M)
            layout = _layout()
            grid = fastFarmTurbSimExtent(str(bts), GRID_HUB_HEIGHT_M, ROTOR_DIAMETER_M, layout["x"], layout["y"],
                                         Cmeander=1.9, chord_max=5, extent_X=1.2, extent_YZ=1.2,
                                         meanUAtHubHeight=True)
            coverage = check_coverage(grid, statistics["y_range_m"], statistics["z_range_m"],
                                      statistics["time_span_s"], float(written["uRef"]),
                                      background["coverage"]["simulation_seconds"])
            entry = {
                "name": name, "file": bts.name,
                **{key: background[key] for key in ("wind_speed_mps", "ti", "seed", "target_hub_ti_percent")},
                kind: {**values, **details,
                       "arrival_s": [values["start_s"] + x / float(written["uRef"]) for x in layout["x"]],
                       "background": background["name"], "background_sha256": background["sha256"],
                       "write_error_mps": error},
                "sha256": file_sha256(bts), "size_bytes": bts.stat().st_size,
                "statistics": statistics, "coverage": coverage,
            }
            publish_box(root, manifest, entry, (bts,))
    return entry


def generate_gust(base, *, amplitude, duration, start, library_dir=None, scratch_root=None):
    """Publish one gust box beside its background box and return the new manifest entry."""
    amplitude, duration, start = gust_key(amplitude, duration, start)

    def add_gust(wind, background):
        check_timing(background["coverage"], len(wind["t"]) * wind["dt"], wind["dt"], duration, start)
        signal = gust_signal(wind["t"], amplitude, duration, start)
        wind["u"][0] += signal[:, None, None]
        wind["uTwr"][0] += signal[:, None]
        return {"profile": gust_profile(np.linspace(0, 1, 21)).tolist()}

    return derive_box(base, "gust", {"amplitude_mps": amplitude, "duration_s": duration, "start_s": start},
                      add_gust, library_dir=library_dir, scratch_root=scratch_root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="background box: library name or bts:U,TI,seed")
    parser.add_argument("--amplitude", type=float, required=True, help="peak increment, m/s")
    parser.add_argument("--duration", type=float, required=True, help="gust length, seconds")
    parser.add_argument("--start", type=float, required=True,
                        help="solver time at x=0, seconds; includes the scene warm-up of about 105 s")
    parser.add_argument("--library-dir", type=Path)
    parser.add_argument("--scratch-root", default=default_scratch_root())
    args = vars(parser.parse_args(argv))
    try:
        entry = generate_gust(args.pop("base"), **args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    arrivals = ", ".join(f"{value:.1f}s" for value in entry["gust"]["arrival_s"])
    print(f"Saved {entry['name']}: +{entry['gust']['amplitude_mps']:g} m/s for {entry['gust']['duration_s']:g}s, "
          f"reaches turb3_row turbines at {arrivals}")


if __name__ == "__main__":
    main()
