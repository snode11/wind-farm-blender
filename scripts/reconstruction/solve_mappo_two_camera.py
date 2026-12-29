#!/usr/bin/env python3
"""Solve a complete two- or three-camera MAPPO capture with the dynamic contour CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "blade_recon"
DEFAULT_SOURCE = ROOT / "outputs/blade-recon-mappo-two-camera-20261004-a02"
CAMERAS = ["T1Down", "NacelleT1"]
THREE_CAMERAS = [*CAMERAS, "RoofUp"]


def capture_turbine_id(report):
    """Slot names are shared by all turbines. Only mount identities identify legacy captures."""
    if not isinstance(report, dict):
        raise ValueError("Invalid capture report for turbine identification")
    if "turbine" in report:
        turbine = report["turbine"]
        if not isinstance(turbine, str) or not re.fullmatch(r"T[1-9][0-9]*", turbine):
            raise ValueError("Invalid capture turbine")
        return turbine
    mounts = set()
    cameras = report.get("cameras")
    if not isinstance(cameras, list) or not all(isinstance(c, dict) for c in cameras):
        raise ValueError("Missing camera mounts for turbine identification")
    for camera in cameras:
        for field in ("parent", "object", "object_name"):
            match = re.match(r"WFRL\.(?:Turbine|Camera)\.(T[1-9][0-9]*)\.", str(camera.get(field, "")))
            if match:
                mounts.add(match[1])
    if len(mounts) != 1:
        raise ValueError("Cannot determine a unique capture turbine from camera mounts")
    return mounts.pop()


def camera_names(calibration):
    frames = calibration["frames"]
    if not frames:
        raise ValueError("Missing camera frames")
    names = [c["name"] for c in calibration.get("cameras", frames[0]["cameras"])]
    if names not in (CAMERAS, THREE_CAMERAS):
        raise ValueError(f"Expected camera order {CAMERAS} or {THREE_CAMERAS}")
    for row in frames:
        if [c["name"] for c in row["cameras"]] != names:
            raise ValueError(f'Unexpected camera order at frame {row["frame"]}')
    return names


def identity(path):
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def static_polygons(config, calibration):
    import cv2
    import numpy as np

    cameras = config["cameras"]
    names = camera_names(calibration)
    if not set(CAMERAS) <= set(cameras) <= set(names):
        raise ValueError(f"Static occluder camera names must include {CAMERAS} and belong to {names}")
    if config["image_size"] != [960, 540]:
        raise ValueError("Static occluder image size must be 960x540")
    w, h = config["image_size"]
    for row in calibration["frames"]:
        for camera in row["cameras"]:
            if (camera["W"], camera["H"]) != (w, h):
                raise ValueError(f'Static occluder size mismatch for {camera["name"]} at frame {row["frame"]}')

    bounds = np.array([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1]], np.float32)
    polygons = {name: [] for name in names}
    for name, shapes in cameras.items():
        regions = list(shapes.get("polygons_xy", []))
        for band in shapes.get("bands", []):
            start, end = np.asarray([band["start_xy"], band["end_xy"]], dtype=float)
            dx, dy = end - start
            length = np.hypot(dx, dy)
            width = float(band["width_px"])
            if not (0 < length < np.inf and 0 < width < np.inf):
                raise ValueError(f"Invalid static occluder band for {name}")
            offset = np.array([dy, -dx]) * (width / (2 * length))
            corners = np.array([start-offset, start+offset, end+offset, end-offset], np.float32)
            # Clip the rectangle before rounding so its edges reach the last pixel row.
            area, clipped = cv2.intersectConvexConvex(corners, bounds)
            if area <= 0:
                raise ValueError(f"Static occluder band outside image for {name}")
            regions.append(clipped.reshape(-1, 2).tolist())
        for polygon in regions:
            points = np.asarray(polygon, dtype=float)
            if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 3
                    or not ((points >= 0) & (points <= [w-1, h-1])).all()):
                raise ValueError(f"Invalid static occluder polygon for {name}")
        polygons[name] = regions
    if not any(polygons.values()):
        raise ValueError("Static occluder config requires at least one region")
    return polygons


def prepare_input(source, target, calibration, static_occluders=None, *, design_sections=False):
    camera_names(calibration)
    turbine_id = capture_turbine_id(json.loads((source / "capture_report.json").read_text(encoding="utf-8")))
    polygons = static_polygons(static_occluders, calibration) if static_occluders is not None else None
    if design_sections:
        sys.path[:0] = [str(ROOT), str(ROOT / "blender_frontend")]
        from blade_recon.healthy_template import build_template
        template = build_template(calibration["turbine"])
    regions = []
    target.mkdir()
    for name in ("calibration.json", "capture_report.json"):
        (target / name).symlink_to(source / name)
    frames = []
    for k, row in enumerate(calibration["frames"]):
        if row["frame"] != k:
            raise ValueError(f"Unexpected frame at {k}")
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
            if polygons is not None and polygons[camera["name"]]:
                digest = identity(target / rgb)["sha256"]
                for polygon in polygons[camera["name"]]:
                    regions.append({
                        "kind": "unknown_contour", "frame": k, "t": row["t"], "camera": camera["name"],
                        "polygon_xy": polygon, "source_rgb": rgb, "source_rgb_sha256": digest,
                        "reason": "Static foreground occlusion by nacelle or radar beam overlay"})
            cameras.append(item)
        frames.append({"frame": k, "t": row["t"], "cameras": cameras})
    bundle = {
        "schema": "blade-surface-input.v1", "extrinsic_from_frame": "model",
        "pixel_coordinates": "original_image_pixel_centers", "color_order": "RGB",
        "turbine": calibration["turbine"], "frames": frames}
    if design_sections:
        path = target / "template.json"
        write_json(path, template)
        bundle["healthy_template"] = {"path": path.name, "sha256": identity(path)["sha256"]}
    if polygons is not None:
        bundle["annotations"] = "annotations.json"
        write_json(target / bundle["annotations"], {
            "schema": "blade-surface-annotations.v1", "author": f"MAPPO {turbine_id}",
            "method": "Static image-space polygons and radar beam bands", "source": "RGB and masks",
            "pixel_coordinates": bundle["pixel_coordinates"], "tracks": [], "regions": regions})
    write_json(target / "input_bundle.json", bundle)
    return turbine_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--static-occluders", type=Path, metavar="JSON")
    parser.add_argument("--design-sections", action="store_true", help="Use packaged NREL design sections")
    parser.add_argument("--drop-covered-contours", action="store_true")
    parser.add_argument("--tracking-max-nfev", type=int, help="Tracking evaluation budget (default 240)")
    parser.add_argument("--robust-hidden-edge", action="store_true")
    flap_options = parser.add_mutually_exclusive_group()
    flap_options.add_argument("--flap2-prior", action="store_true")
    flap_options.add_argument("--robust-hidden-flap", action="store_true")
    args = parser.parse_args()
    if args.tracking_max_nfev is not None and args.tracking_max_nfev < 1:
        parser.error("--tracking-max-nfev must be >= 1")
    source, output = args.source.resolve(), args.output.absolute()
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(source):
        parser.error("--output must be a new directory outside --source")
    inp, dest = output / "input", output / "reconstruction"
    cal_path = source / "input/calibration.json"
    calibration = json.loads(cal_path.read_text(encoding="utf-8"))
    if len(calibration["frames"]) != 601:
        parser.error("expected the complete 601-frame capture")
    names = camera_names(calibration)
    occluders = None
    if args.static_occluders is not None:
        occluders = json.loads(args.static_occluders.read_text(encoding="utf-8"))
        if not isinstance(occluders, dict):
            parser.error("--static-occluders requires a JSON object")
    output.mkdir(parents=True)
    turbine_id = prepare_input(cal_path.parent, inp, calibration, occluders, design_sections=args.design_sections)
    dest.mkdir()
    cmd = [sys.executable, "-B", "-u", str(ENGINE / "recon.py"), "--data", str(inp), "--out", str(dest)]
    if args.flap2_prior:
        cmd.append("--flap2-prior")
    if args.robust_hidden_flap:
        cmd.append("--robust-hidden-flap")
    if args.robust_hidden_edge:
        cmd.append("--robust-hidden-edge")
    if args.drop_covered_contours:
        cmd.append("--drop-covered-contours")
    if args.tracking_max_nfev is not None:
        cmd.extend(["--tracking-max-nfev", str(args.tracking_max_nfev)])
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
    count = "THREE" if names == THREE_CAMERAS else "TWO"
    source_info = {"kind": f"MAPPO_{turbine_id}_{count}_CAMERA_IMAGE_EXPERIMENT", "turbine_id": turbine_id,
                   "input": str(inp),
                   "camera_names": names, "input_camera_count": len(names),
                   "calibration_sha256": identity(cal_path)["sha256"], "dynamic_extrinsics": True,
                   "coordinate_frame": calibration["coordinate_frame"], "fit_scale": 1.0}
    result.update(source=source_info, run_status="COMPLETED")
    write_json(path, result)
    manifest = {
        **source_info, "status": "COMPLETED", "source_run": str(source), "argv": cmd,
        "algorithm_root": str(ENGINE), "algorithm_sources": sources, "wrapper": identity(Path(__file__).resolve()),
        "input_bundle_sha256": accesses["input_bundle.json"], "input_contract": result["input_contract"],
        "options": {**result["params"], "fit_scale": 1.0, "rpm_max": 20.0, "refine_edges": False,
                    "flap2_prior": args.flap2_prior, "robust_hidden_edge": args.robust_hidden_edge,
                    "texture_observations": None, "max_frames": 0},
        "expected_frames": len(calibration["frames"]), "completed_frames": len(result["frames"]),
        "elapsed_s": elapsed}
    if args.design_sections:
        manifest["options"]["design_sections"] = True
    if occluders is not None:
        manifest["static_occluders"] = {"path": str(args.static_occluders.resolve()), "config": occluders}
    write_json(dest / "solver_manifest.json", manifest)
    print(f'{len(result["frames"])} frames in {elapsed:.2f} s -> {path}')


if __name__ == "__main__":
    main()
