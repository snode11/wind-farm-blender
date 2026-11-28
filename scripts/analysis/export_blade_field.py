"""Export all-station kinematics from a straight BeamDyn reference case at the native 40 Hz clock."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

import sys as _sys
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in _sys.path:  # direct path runs need the repository root for scripts.*
    _sys.path.insert(0, _ROOT)

from wfcrl.simul_utils import FASTInputFile
from wfrl.blade_torsion import TORSION_DEFINITION, elastic_twist_degrees
from wfrl.inflow import file_sha256
from scripts.analysis.paired_yaw_validation import native_columns


def centerline_curvature(position, span):
    """Spatial curvature vector d(unit tangent)/d(deformed arc length), in root axes."""
    points, s = np.asarray(position, dtype=float), np.asarray(span, dtype=float)
    if (s.ndim != 1 or len(s) < 3 or points.shape[-2:] != (len(s), 3)
            or not np.isfinite(points).all() or not np.isfinite(s).all() or np.any(np.diff(s) <= 0)):
        raise ValueError("curvature requires finite ordered stations and xyz positions")
    first = np.gradient(points, s, axis=-2, edge_order=2)
    second = np.gradient(first, s, axis=-2, edge_order=2)
    norm = np.linalg.norm(first, axis=-1, keepdims=True)
    if np.any(norm < 1.e-10):
        raise ValueError("degenerate centerline tangent")
    tangent = first / norm
    normal_part = second - tangent * (tangent * second).sum(axis=-1, keepdims=True)
    return normal_part / norm**2


def export(case, output):
    if output.exists():
        raise FileExistsError(output)
    receipt = json.loads((case / "receipt.json").read_text(encoding="utf-8"))
    native = case / receipt["source"]
    if file_sha256(native) != receipt["source_sha256"]:
        raise ValueError("native output hash mismatch")
    structural = case / "5MW_Baseline" / "NRELOffshrBsline5MW_BeamDyn.dat"
    if file_sha256(structural) != receipt["inputs_sha256"][str(structural.relative_to(case))]:
        raise ValueError("BeamDyn geometry input hash mismatch")
    bd = FASTInputFile(str(structural))
    geometry = np.array(bd["MemberGeom"])
    if (geometry.shape != (49, 4) or np.any(geometry[:, :2]) or int(bd["quadrature"]) != 2
            or int(bd["member_total"]) != 1 or not np.isclose(geometry[-1, 2], 61.5)):
        raise ValueError("expected the straight 49-station, trapezoidal NREL 5MW reference")
    blades, nodes = range(1, 4), range(1, len(geometry) + 1)
    kinematics = {"Azimuth": "(deg)", "RotSpeed": "(rpm)", "NacYaw": "(deg)",
                  **{f"BlPitch{b}": "(deg)" for b in blades}}
    if receipt["mode"] == "generating":
        kinematics["GenPwr"] = "(kW)"
    families = {"TD": ("xyz", "r", "(m)"), "RD": ("xyz", "r", "(-)"), "Abs": ("XYZ", "r", "(m)")}
    units = dict(kinematics)
    for family, (axes, suffix, unit) in families.items():
        for b in blades:
            for n in nodes:
                for axis in axes:
                    units[f"B{b}N{n:03}_{family}{axis}{suffix}"] = unit
    for b in blades:
        for gauge in range(1, 7):
            for axis in "xyz":
                units[f"B{b}N{gauge}RD{axis}r"] = "(-)"
    t, channels = native_columns(native, units, receipt["seconds"])
    def cube(family):
        axes, suffix, _ = families[family]
        return np.stack([channels[f"B{b}N{n:03}_{family}{axis}{suffix}"]
                         for b in blades for n in nodes for axis in axes], axis=-1).reshape(len(t),3,len(nodes),3)
    disp, rotation = cube("TD"), cube("RD")
    position = geometry[:, :3] + disp
    xyz_error = float(np.max(np.abs(position - cube("Abs"))))
    if xyz_error > 2.e-4:
        raise ValueError(f"native absolute positions disagree with reference plus displacement: {xyz_error} m")
    gauges = [int(node) for node in bd["OutNd"]]
    for b in blades:
        for gauge, node in enumerate(gauges, start=1):
            for axis, letter in enumerate("xyz"):
                if not np.allclose(channels[f"B{b}N{gauge}RD{letter}r"], rotation[:, b-1, node-1, axis],
                                   atol=1.e-7, rtol=1.e-6):
                    raise ValueError("native gauge and all-station rotations disagree")
    twist = elastic_twist_degrees(rotation)
    curvature = centerline_curvature(position, geometry[:, 2])
    speed = channels["RotSpeed"]
    if receipt["mode"] == "parked" and np.max(np.abs(speed)) > 1.e-5:
        raise ValueError("parked rotor moved")
    if receipt["mode"] == "generating" and np.mean(channels["GenPwr"]) <= 0:
        raise ValueError("no positive mean generator power")
    if receipt["mode"] == "idling" and not (0. < np.max(np.abs(speed)) < 12.1):
        raise ValueError("expected a slowly rotating free rotor")
    farm = case / "FarmInputs" / "Case.fstf"
    if receipt["mode"] == "generating":
        from wfcrl.fastfarm_direction import direction_state
        transform = direction_state(farm, FASTInputFile(str(farm)))["transform"]
        direction = transform["direction_deg"]
        yaw_offset = transform["world_yaw_offset_deg"]
        direction_method = "wind-aligned FAST.Farm frame rotated against the site"
    else:
        fst = FASTInputFile(str(farm.with_name("FFTest_WT1.fst")))
        wind = FASTInputFile(str(farm.parent / fst["InflowFile"].strip('"')))
        direction = (270. + float(wind["PropagationDir"])) % 360.
        yaw_offset = 0.
        direction_method = "fixed site frame; InflowWind PropagationDir rotates the wind"
    if direction != receipt.get("meteorological_direction_deg", 270.):
        raise ValueError("recorded wind direction differs from the native case")
    arrays = dict(time_s=t, blade_id=np.arange(1,4), node_id=np.arange(1,len(nodes)+1),
                  reference_xyz_m=geometry[:,:3], reference_section_twist_deg=geometry[:,3],
                  displacement_r_m=disp, relative_rotation_r_wm=rotation,
                  elastic_twist_deg=twist, centerline_curvature_r_per_m=curvature,
                  azimuth_deg=channels["Azimuth"], nacelle_yaw_solver_deg=channels["NacYaw"],
                  nacelle_yaw_site_deg=channels["NacYaw"] + yaw_offset, rotor_rpm=speed,
                  blade_pitch_deg=np.column_stack([channels[f"BlPitch{b}"] for b in blades]))
    if "GenPwr" in kinematics:
        arrays["generator_power_kw"] = channels["GenPwr"]
    if not all(np.isfinite(array).all() for array in arrays.values()):
        raise ValueError("field contains a nonfinite kinematic quantity")
    info = dict(case=receipt, array_shapes={k:list(v.shape) for k,v in arrays.items()},
                axes=["native time","blade 1..3","root to tip","root-frame xyz where applicable"],
                meteorological_direction_deg=direction, direction_method=direction_method,
                solver_to_site_yaw_offset_deg=yaw_offset,
                elastic_twist_definition=TORSION_DEFINITION, max_position_check_error_m=xyz_error,
                curvature="geometric dT/ds in deformed arc length; second-order differences in reference span, one-sided endpoints; excludes sectional torsional strain",
                rpm_range=[float(speed.min()),float(speed.max())],
                tip_twist_range_deg=[float(twist[:,:,-1].min()),float(twist[:,:,-1].max())],
                pitch_range_deg=[float(arrays["blade_pitch_deg"].min()),float(arrays["blade_pitch_deg"].max())])
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staged = Path(temporary) / "field"
        staged.mkdir()
        data_file = staged / "field.npz"
        np.savez_compressed(data_file, **arrays)
        info["data_sha256"] = file_sha256(data_file)
        (staged / "field.json").write_text(json.dumps(info, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        staged.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export(args.case.resolve(strict=True), args.output.resolve())
