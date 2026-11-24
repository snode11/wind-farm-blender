"""Generate an isolated straight NREL 5MW BeamDyn case with all-node kinematics."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

from wfcrl.simul_utils import FASTInputFile, create_ff_case
from wfrl.inflow import file_sha256
from wfrl.solver_outputs import prepare_case
from scripts.experiments.audit_fastfarm_physics import prepare_diagnostics
from scripts.experiments.compare_fastfarm_physics import execute_case


def run(output, mode, seconds, speed, wind_box, executable, direction=270., ua=None):
    """Use the native controller for generation, and free or fixed rotation without torque otherwise."""
    output = output.resolve()
    executable = executable.resolve(strict=True)
    if seconds < 3 or seconds % 3:
        raise ValueError("seconds must be a positive multiple of the 3 s control interval")
    if not math.isfinite(direction) or not math.isfinite(speed) or speed <= 0:
        raise ValueError("wind direction must be finite and speed must be finite and positive")
    direction %= 360.
    wind_box = wind_box.resolve(strict=True) if wind_box else None
    output.mkdir(parents=True, exist_ok=False)
    physics = dict(blade_torsion=True, blade_torsion_fidelity="reference")
    if ua in ("official", "polar_consistent"):
        physics.update(dynamic_stall=True, dynamic_stall_parameters=ua)
    farm = Path(create_ff_case(dict(num_turbines=1, xcoords=[0.], ycoords=[0.], speed=speed,
                wind_time_series=str(wind_box) if wind_box else None, dt=3, max_iter=seconds // 3,
                physics=physics, direction=direction if mode == "generating" else 270.), str(output))).resolve()
    prepare_case(str(farm), physics)
    prepare_diagnostics(farm, output_dt=.025)
    primary = farm.with_name("FFTest_WT1.fst")
    fst = FASTInputFile(str(primary))
    ed_path = primary.parent / fst["EDFile"].strip('"')
    ed = FASTInputFile(str(ed_path))
    if mode != "generating":
        wind_path = primary.parent / fst["InflowFile"].strip('"')
        wind = FASTInputFile(str(wind_path))
        wind["PropagationDir"] = (direction - 270. + 180.) % 360. - 180.
        wind.write(str(wind_path))
        fst["CompServo"] = 0
        fst["TMax"] = seconds
        fst.write(str(primary))
        # The parked and freewheeling rotors have a fixed nacelle and rigid drivetrain.
        ed["YawDOF"] = False
        ed["DrTrDOF"] = False
        ed["GenDOF"] = mode == "idling"
        ed["RotSpeed"] = 2. if mode == "idling" else 0.
        for blade in range(1, 4):
            ed[f"BlPitch({blade})"] = 85. if mode == "idling" else 90.
        aero_path = primary.parent / fst["AeroFile"].strip('"')
        aero = FASTInputFile(str(aero_path))
        aero["WakeMod"] = 0
        aero.write(str(aero_path))
    if "NacYaw" not in [s.strip('"') for s in ed["OutList"]]:
        ed["OutList"] = list(ed["OutList"]) + ["NacYaw"]
    ed.write(str(ed_path))
    if ua is not None:
        prepare_diagnostics(farm, aero_nodes=True)
    bd = (primary.parent / fst["BDBldFile(1)"].strip('"')).resolve()
    content = bd.read_text(encoding="utf-8")
    lines = content.splitlines()
    end, = [i for i, line in enumerate(lines) if line.startswith("END")]
    families = ("TDxr", "TDyr", "TDzr", "RDxr", "RDyr", "RDzr", "AbsXr", "AbsYr", "AbsZr")
    lines = lines[:end + 1] + ["---------------------- NODE OUTPUTS ----------------------",
            "99 BldNd_BlOutNd", "   OutList", *[f'"{name}"' for name in families], "END"]
    bd.write_text("\n".join(lines) + "\n", encoding="utf-8")
    inputs = {str(path.relative_to(output)): file_sha256(path) for path in sorted(output.rglob("*"))
              if path.is_file() and path.suffix != ".json"}
    if mode == "generating":
        result = execute_case(str(farm), SimpleNamespace(seconds=seconds, turbines=1, timeout=1800.,
                              wind_speed=speed, discard=0.), executable)
        source = farm.with_name("Case.T1.out")
        log = farm.with_suffix(".solver.log")
        completion = result["completion"]
    else:
        log = primary.with_suffix(".solver.log")
        with log.open("xb") as stream:
            result = subprocess.run([str(executable), primary.name], cwd=primary.parent,
                                    env={**os.environ, "OMP_NUM_THREADS": "1"}, stdout=stream,
                                    stderr=subprocess.STDOUT, timeout=1800., check=True)
        if "OpenFAST terminated normally." not in log.read_text(encoding="utf-8", errors="replace"):
            raise RuntimeError(f"Missing OpenFAST normal termination in {log}")
        source = primary.with_suffix(".out")
        completion = "OpenFAST terminated normally; process exited"
    receipt = dict(mode=mode, seconds=seconds, output_dt_s=.025, model="NREL 5MW straight BeamDyn reference",
                   nominal_wind_mps=speed, meteorological_direction_deg=direction,
                   wind_sha256=file_sha256(wind_box) if wind_box else None, ua=ua,
                   solver=executable.name, solver_sha256=file_sha256(executable), completion=completion,
                   source=str(source.relative_to(output)), source_sha256=file_sha256(source),
                   inputs_sha256=inputs, nodal_channel_families=families)
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("generating", "idling", "parked"), required=True)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--speed", type=float, default=8.)
    parser.add_argument("--wind-box", type=Path)
    parser.add_argument("--direction", type=float, default=270., help="wind from, degrees in the fixed west-aligned site frame")
    parser.add_argument("--ua", choices=("off", "official", "polar_consistent"),
                        help="record blade 1 AeroDyn stations for a matched stall comparison")
    parser.add_argument("--executable", type=Path, required=True, help="FAST.Farm for generating, openfast otherwise")
    run(**vars(parser.parse_args()))
