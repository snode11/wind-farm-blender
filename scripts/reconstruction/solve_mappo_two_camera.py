#!/usr/bin/env python3
"""Solve the complete MAPPO T1 two-camera capture with the dynamic contour CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "blade_recon"
DEFAULT_SOURCE = ROOT / "outputs/blade-recon-mappo-two-camera-20261004-a02"
CAMERAS = ["T1Down", "NacelleT1"]


def identity(path):
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def prepare_input(source, target, calibration):
    target.mkdir()
    for name in ("calibration.json", "capture_report.json"):
        (target / name).symlink_to(source / name)
    frames = []
    for k, row in enumerate(calibration["frames"]):
        if row["frame"] != k or [c["name"] for c in row["cameras"]] != CAMERAS:
            raise ValueError(f"Unexpected frame or camera order at {k}")
        cameras = []
        for camera in row["cameras"]:
            item = {key: camera[key] for key in ("name", "W", "H", "K")}
            # The capture expresses CV extrinsics in the moving model frame.
            item["T_cv_from_model"] = camera["T_cv_from_world"]
            rgb = f'{camera["name"]}/{k:06d}.png'
            for key, path in (("rgb", rgb), ("mask", "masks/" + rgb)):
                (target / path).parent.mkdir(parents=True, exist_ok=True)
                (target / path).hardlink_to(source / path)
                item[key] = path
            cameras.append(item)
        frames.append({"frame": k, "t": row["t"], "cameras": cameras})
    write_json(target / "input_bundle.json", {
        "schema": "blade-surface-input.v1", "extrinsic_from_frame": "model",
        "pixel_coordinates": "original_image_pixel_centers", "color_order": "RGB",
        "turbine": calibration["turbine"], "frames": frames})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, required=True)
    flap_options = parser.add_mutually_exclusive_group()
    flap_options.add_argument("--flap2-prior", action="store_true")
    flap_options.add_argument("--robust-hidden-flap", action="store_true")
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.absolute()
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(source):
        parser.error("--output must be a new directory outside --source")
    inp, dest = output / "input", output / "reconstruction"
    cal_path = source / "input/calibration.json"
    calibration = json.loads(cal_path.read_text(encoding="utf-8"))
    if len(calibration["frames"]) != 601:
        parser.error("expected the complete 601-frame capture")
    output.mkdir(parents=True)
    prepare_input(cal_path.parent, inp, calibration)
    dest.mkdir()
    cmd = [sys.executable, "-B", "-u", str(ENGINE / "recon.py"), "--data", str(inp), "--out", str(dest)]
    if args.flap2_prior:
        cmd.append("--flap2-prior")
    if args.robust_hidden_flap:
        cmd.append("--robust-hidden-flap")
    modules = ("recon", "model", "camera", "input_adapter", "input_bundle", "contour_support",
               "contour_refine", "texture_geometry", "raster")
    sources = {p.name: identity(p) for p in (ENGINE / (m + ".py") for m in modules)}
    started = time.monotonic()
    with (dest / "solve.log").open("w", encoding="utf-8") as log:
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, check=True)
    elapsed = time.monotonic() - started

    path = dest / "recon.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    accesses = {a["path"]: a["sha256"] for a in result["input_access_log"]}
    for row, cal in zip(result["frames"], calibration["frames"], strict=True):
        if (row["frame"], row["t"]) != (cal["frame"], cal["t"]):
            raise ValueError("Solver frame or time differs from calibration")
        row.update({key: cal[key] for key in ("sim_t", "blender_frame", "T_world_from_model")})
        row["success"] = row["solver"]["success"]
        for camera in row["cameras"]:
            rgb = f'{camera["name"]}/{row["frame"]:06d}.png'
            camera.update(camera=camera["name"], rgb_sha256=accesses[rgb],
                          mask_sha256=accesses["masks/" + rgb])
    source_info = {"kind": "MAPPO_T1_TWO_CAMERA_IMAGE_EXPERIMENT", "input": str(inp),
                   "camera_names": CAMERAS, "input_camera_count": len(CAMERAS),
                   "calibration_sha256": identity(cal_path)["sha256"], "dynamic_extrinsics": True,
                   "coordinate_frame": calibration["coordinate_frame"], "fit_scale": 1.0}
    result.update(source=source_info, run_status="COMPLETED")
    write_json(path, result)
    write_json(dest / "solver_manifest.json", {
        **source_info, "status": "COMPLETED", "source_run": str(source), "argv": cmd,
        "algorithm_root": str(ENGINE), "algorithm_sources": sources, "wrapper": identity(Path(__file__).resolve()),
        "input_bundle_sha256": accesses["input_bundle.json"], "input_contract": result["input_contract"],
        "options": {**result["params"], "fit_scale": 1.0, "rpm_max": 20.0, "refine_edges": False,
                    "flap2_prior": args.flap2_prior, "texture_observations": None, "max_frames": 0},
        "expected_frames": len(calibration["frames"]), "completed_frames": len(result["frames"]),
        "elapsed_s": elapsed})
    print(f'{len(result["frames"])} frames in {elapsed:.2f} s -> {path}')


if __name__ == "__main__":
    main()
