"""Compare three radial wake grids with the same prescribed, advecting direction transient."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from wfrl.inflow import file_sha256
from scripts.experiments.audit_fastfarm_physics import prepare_diagnostics, read_native
from scripts.experiments.compare_fastfarm_physics import execute_case


KNOTS_S = (0., 180., 240., 450., 510.)
OFFSET_DEG = (0., 0., 15., 15., 0.)
RADIAL_GRIDS = {5.: 40, 3.75: 53, 2.5: 79}
SECONDS = 480


def make_wind(source, output):
    from openfast_toolbox.io import TurbSimFile
    if output.exists():
        raise FileExistsError(output)
    wind = TurbSimFile(str(source))
    if wind.t[-1] < SECONDS + 230:
        raise ValueError("wind input must cover 480 s plus at least 230 s of advection")
    for begin in range(0, len(wind.t), 64):
        batch = slice(begin, begin + 64)
        angle = np.radians(np.interp(wind.t[batch], KNOTS_S, OFFSET_DEG))[:, None, None]
        u, v = wind["u"][:2, batch].copy()
        wind["u"][0, batch] = np.cos(angle) * u + np.sin(angle) * v
        wind["u"][1, batch] = -np.sin(angle) * u + np.cos(angle) * v
    if wind.get("uTwr", np.empty((0, 0, 0))).size:
        raise ValueError("the protocol requires a wind field without tower points")
    wind.write(str(output))
    return dict(source_sha256=file_sha256(source), output_sha256=file_sha256(output),
                file_clock_s=KNOTS_S, clockwise_offset_deg=OFFSET_DEG)


def run_grid(output, wind_box, dr, executable):
    from wfcrl.simul_utils import FASTInputFile, create_ff_case
    from wfrl.solver_outputs import prepare_case
    output.mkdir(parents=True, exist_ok=False)
    farm = Path(create_ff_case(dict(num_turbines=3, xcoords=[0., 504., 1008.], ycoords=[0.]*3,
                speed=8., dt=3, max_iter=SECONDS//3, wind_time_series=str(wind_box)), str(output)))
    prepare_case(str(farm), {}, tower_outputs=True)
    prepare_diagnostics(farm, output_dt=.25)
    case = FASTInputFile(str(farm))
    case["dr"], case["NumRadii"] = dr, RADIAL_GRIDS[dr]
    case["NOutRadii"], case["OutRadii"] = 7, [int(r/dr) for r in (0, 15, 30, 60, 90, 120, 180)]
    case["NWindVel"] = 3
    case["WindVelX"], case["WindVelY"], case["WindVelZ"] = [0., 504., 1008.], [0.]*3, [90.]*3
    channels = [f"W{i}V{field}{axis}" for i in (1, 2, 3) for field in ("Amb", "Dis") for axis in "XYZ"]
    case["OutList"] = list(case["OutList"]) + channels
    case["OutFmt"] = '"ES16.8E3"'
    case.write(str(farm))
    completion = execute_case(str(farm), SimpleNamespace(seconds=SECONDS, turbines=3, wind_speed=8.,
                              timeout=2400., discard=180.), executable)
    values, units = read_native(farm.with_suffix(".out"), SECONDS)
    if (any(units[c] != "m/s" for c in channels) or
            not np.array_equal(values["Time"], np.arange(0, SECONDS + 1, 3.))):
        raise ValueError("unexpected FAST.Farm probe units or clock")
    row = dict(radial_spacing_m=dr, radial_nodes=RADIAL_GRIDS[dr], last_radius_m=dr*(RADIAL_GRIDS[dr]-1),
               input_sha256=file_sha256(farm), wind_sha256=file_sha256(wind_box),
               solver_sha256=file_sha256(executable), native_probe_sha256=file_sha256(farm.with_suffix(".out")),
               completion=completion["completion"], probe_samples=len(values["Time"]), windows=[])
    powers = []
    for i in (1, 2, 3):
        t, turbine_units = read_native(farm.with_name(f"Case.T{i}.out"), SECONDS)
        if turbine_units["GenPwr"] != "kW" or not np.array_equal(t["Time"], np.arange(SECONDS*4+1)/4):
            raise ValueError("unexpected turbine power units or clock")
        powers.append((t["Time"], t["GenPwr"]))
    for lo, hi in ((30, 90), (270, 330), (420, 480), (180, 480)):
        in_window = (values["Time"] >= lo) & (values["Time"] <= hi)
        turbines = []
        for i in (1, 2, 3):
            clock, power = powers[i - 1]
            real, lateral = [values[f"W{i}VAmb{axis}"][in_window].mean() for axis in "XY"]
            turbines.append(dict(turbine=i, from_deg=float((270.-np.degrees(np.arctan2(lateral,real))) % 360),
                mean_ambient_x_mps=float(real), mean_disturbed_x_mps=float(values[f"W{i}VDisX"][in_window].mean()),
                mean_gen_power_kw=float(power[(clock >= lo) & (clock <= hi)].mean())))
        row["windows"].append(dict(window_s=[lo, hi], turbines=turbines))
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    wind = sub.add_parser("wind")
    wind.add_argument("--source", type=Path, required=True)
    grid = sub.add_parser("grid")
    grid.add_argument("--wind-box", type=Path, required=True)
    grid.add_argument("--dr", type=float, choices=RADIAL_GRIDS, required=True)
    grid.add_argument("--executable", type=Path, required=True)
    for command in (wind, grid):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "wind":
        receipt = make_wind(args.source.resolve(strict=True), args.output.resolve())
        dest = args.output.with_suffix(".json")
    else:
        receipt = run_grid(args.output.resolve(), args.wind_box.resolve(strict=True), args.dr,
                           args.executable.resolve(strict=True))
        dest = args.output / "receipt.json"
    dest.write_text(json.dumps(receipt, indent=2, allow_nan=False) + "\n", encoding="utf-8")
