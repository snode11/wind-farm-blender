"""Record discrete turb3_row direction coverage for the actual files in a TurbSim library."""
import argparse
import os
from pathlib import Path

from openfast_toolbox.io import TurbSimFile
from wfcrl.fastfarm_direction import normalize_direction
from wfrl.inflow import load_turbulence_manifest, resolve_bts, turbulence_dir
from scripts.inflow.generate_turbsim import GRID_HUB_HEIGHT_M, direction_coverage, _write_manifest


def record(library, directions):
    library = turbulence_dir(library)
    angles = list(dict.fromkeys(normalize_direction(d) for d in directions))
    if not angles:
        raise ValueError("at least one direction is required")
    lock = library / ".generation.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        catalog = load_turbulence_manifest(library)
        for entry in catalog["boxes"]:
            path = resolve_bts(entry["name"], library_dir=library)
            ts = TurbSimFile(path)
            iy, iz = ts.closestPoint(y=0., z=GRID_HUB_HEIGHT_M)
            speed = float(ts["u"][0, :, iy, iz].mean())
            budget = entry["coverage"]["simulation_seconds"]
            supported, rejected = [], []
            for angle in angles:
                try:
                    direction_coverage(ts.y, ts.z, ts.t, speed, float(ts["uRef"]), budget, [angle])
                except ValueError as exc:
                    rejected.append(dict(direction_deg=angle, reason=str(exc)))
                else:
                    supported.append(angle)
            entry["coverage"]["heading_scan"] = dict(layout="turb3_row", file_sha256=entry["sha256"],
                simulation_seconds=budget, directions_tested_deg=angles, supported_deg=supported,
                rejected=rejected, method="geometry: rotor, high/low domains and advection time")
        _write_manifest(library / "manifest.json", catalog)
    finally:
        lock.unlink()
    return catalog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path)
    parser.add_argument("--directions", nargs="+", type=float, default=list(range(0, 360, 15)))
    args = parser.parse_args()
    for box in record(args.library, args.directions)["boxes"]:
        report = box["coverage"]["heading_scan"]
        print(box["name"], report["supported_deg"])
