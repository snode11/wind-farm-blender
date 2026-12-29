#!/usr/bin/env python3
"""Derive MAPPO appearance atlases from frozen RGB/masks and saved geometry.

This does not run a geometry optimizer or FAST.Farm. Every camera is an explicit
per-frame MODEL -> CV transform. The solver input bundle and saved diagnostics are
retained. Run with blade_recon/.venv-trial/bin/python (numpy, cv2 and scipy).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'blender_frontend'), str(ROOT)]
from scripts.reconstruction.solve_mappo_two_camera import camera_names, capture_turbine_id

DEFAULT_SOURCE = ROOT / "outputs/mappo-bundled-20261228-a01/solve"
DEFAULT_OUTPUT = ROOT / "outputs/mappo-bundled-20261228-a01/data"
DEFAULT_ASSET = ROOT / "blender_frontend/wfrl_blender/assets/blade_recon_mappo_tex"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def record(path, raw=None):
    path = Path(path)
    raw = path.read_bytes() if raw is None else raw
    return {"source_path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw)}


def read_json(path, *, identities=None):
    path = Path(path)
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
        json.dumps(value, allow_nan=False)
    except (ValueError, OSError) as exc:
        raise ValueError(f'{path}: {exc}') from exc
    if identities is not None:
        identities[path] = record(path, raw)
    return value


def write_json(path, value):
    from wfrl_blender import atomic_json
    atomic_json.write_json(path, value, mkdir=True)


def preserve_json(path, value):
    """Keep an existing diagnostic's bytes; differing evidence needs a new output."""
    path = Path(path)
    if path.exists():
        if read_json(path) != value:
            raise ValueError('existing diagnostic differs; use a new output: ' + str(path))
        return
    write_json(path, value)


def preserve_copy(source, target, hardlink=False, *, expected_sha256=None):
    """A rerun accepts only identical prepared files; never rewrites a source."""
    source, target = Path(source), Path(target)
    expected_sha256 = digest(source) if expected_sha256 is None else expected_sha256
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if expected_sha256 != digest(target):
            raise ValueError("existing derived file differs: " + str(target))
        return "existing_identical"
    from wfrl.camera_video.publication import commit_exclusive
    with tempfile.TemporaryDirectory(prefix='.mappo-copy-', dir=target.parent) as directory:
        staged = Path(directory) / target.name
        mode = 'byte_copy'
        if hardlink:
            try:
                os.link(source, staged)
                mode = 'hardlink_read_only_use'
            except OSError:
                pass
        if not staged.exists():
            shutil.copyfile(source, staged)
        if digest(staged) != expected_sha256:
            raise ValueError(f'Source identity changed while copying: {source}')
        commit_exclusive(staged, target)
    return mode


def _publish_files(files):
    """Publish a validated file set; roll back only entries created by this call."""
    from wfrl.camera_video.publication import publish
    pending = []
    for target, source in files.items():
        if os.path.lexists(target):
            if not target.is_file() or digest(target) != digest(source):
                raise ValueError('existing derived file differs: ' + str(target))
        else:
            pending.append((target, source))
    completion_order = {'input_bundle.json': 1, 'recon.json': 2, 'source_integrity.json': 3,
                        'manifest.json': 4, 'asset_manifest.json': 4}
    pending.sort(key=lambda item: completion_order.get(item[0].name, 0))
    created, directories = [], []
    try:
        for target, source in pending:
            parents = []
            parent = target.parent
            while not parent.exists():
                parents.append(parent)
                parent = parent.parent
            for parent in reversed(parents):
                parent.mkdir()
                directories.append(parent)
            publish(source, target)
            created.append((target, target.stat()))
    except BaseException:
        for target, identity in reversed(created):
            current = target.lstat()
            if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                target.unlink()
        for directory in reversed(directories):
            directory.rmdir()
        raise


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    raw = Path(path).read_bytes()
    exec(compile(raw, str(path), 'exec'), module.__dict__)
    module._source_identity = record(path, raw)
    return module


def bit_identical(left, right):
    return (left.shape == right.shape and left.dtype == right.dtype
            and np.array_equal(left, right) and left.tobytes() == right.tobytes())


def compatibility(source_recon, source_model, texture_model, vendor_model, atlas_path, dr, cols):
    modules = [load_module("_mappo_model_" + name, path) for name, path in
               (("source", source_model), ("texture", texture_model), ("vendor", vendor_model))]
    turbine = source_recon["turbine"]
    design = "healthy_template" in turbine
    rotors = [m.Rotor(m.TurbineConfig.from_dict(turbine)) for m in modules[:2]]
    if design:
        from wfrl_blender import blade_recon_template as display
        if Path(display.model.__file__).resolve() != vendor_model.resolve():
            raise ValueError("DesignRotor uses a different vendor model")
        rotors.append(display.DesignRotor(display.DesignConfig(**turbine)))
    else:
        vendor = modules[2]
        rotors.append(vendor.Rotor(vendor.TurbineConfig.from_dict(turbine)))
    if any(r.cfg.to_dict() != source_recon["turbine"] for r in rotors):
        raise ValueError("model configuration differs from saved rotor model")
    if any(m.STATE_NAMES != source_recon["state_names"] for m in modules):
        raise ValueError("state order differs between source/texture/vendor")
    details = []
    for label, rotor in zip(("texture", "vendor"), rotors[1:]):
        checks = {}
        for key in ("r", "foils", "chord", "twist"):
            checks[key + "_bit_identical"] = bit_identical(getattr(rotors[0].tpl, key), getattr(rotor.tpl, key))
        checks["faces_bit_identical"] = bit_identical(rotors[0].tpl.faces(), rotor.tpl.faces())
        vertices_equal, axes_equal, vmax, amax = True, True, 0.0, 0.0
        for frame in source_recon["frames"]:
            state = np.asarray(frame["state"], float)
            vertices, axes = rotors[0].forward(state)
            actual_v, actual_a = rotor.forward(state)
            vertices_equal &= bit_identical(vertices, actual_v)
            axes_equal &= bit_identical(axes, actual_a)
            if any(not np.isfinite(a).all() for a in (vertices, axes, actual_v, actual_a)):
                raise ValueError(label + " model produced nonfinite coordinates")
            vmax = max(vmax, float(np.max(np.abs(vertices - actual_v))))
            amax = max(amax, float(np.max(np.abs(axes - actual_a))))
        checks.update(vertices_bit_identical=bool(vertices_equal), axes_bit_identical=bool(axes_equal),
                      maximum_vertex_difference_m=vmax, maximum_axis_difference_m=amax,
                      samples_checked=len(source_recon["frames"]), compared_to="solver model")
        if (not all(checks[key + "_bit_identical"] for key in ("r", "foils", "chord", "twist", "faces"))
                or (max(vmax, amax) > 1e-9 if design else not (vertices_equal and axes_equal))):
            raise ValueError(label + " model differs numerically from saved geometry")
        details.append({"model": label, **checks})
    atlas_module = load_module("_mappo_atlas", atlas_path)
    atlases = [atlas_module.Atlas(r.tpl, dr=dr, n_cols=cols) for r in rotors]
    uv = [a.corner_uv(r.tpl.faces()).astype(np.float32) for a, r in zip(atlases, rotors)]
    if design:
        uv[2] = display.corner_uv(rotors[2], rotors[2].tpl.faces())
        display.validate_mappo_atlas(rotors[2], atlases[0].meta())
    if not all(bit_identical(uv[0], u) for u in uv[1:]):
        raise ValueError("texture and vendor corner UV contracts differ")
    return {"configuration": "DesignRotor" if design else "analytic rotor model",
            **({"design_adapter": record(display.__file__)} if design else {}),
            "source_model": modules[0]._source_identity, "texture_model": modules[1]._source_identity,
            "vendor_model": modules[2]._source_identity, "models": details,
            "uv_float32_bit_identical": True, "atlas": atlases[0].meta()}


def valid_sample(row, k):
    t = row.get('t')
    return (type(row.get('frame')) is int and row['frame'] == k
            and type(t) in (int, float) and math.isfinite(t) and abs(t - k / 10) <= 1e-9)


def texture_turbine(capture, asset, *records):
    turbine_id = capture_turbine_id(capture)
    if any(row.get("turbine_id", turbine_id) != turbine_id for row in records):
        raise ValueError("Inconsistent source turbine_id")
    if asset.resolve() == DEFAULT_ASSET.resolve() and turbine_id != "T1":
        raise ValueError("The bundled MAPPO texture requires T1")
    return turbine_id


def _prepare(args, final_output):
    source, out = args.source.resolve(), args.output.resolve()
    inp = source / "input"
    identities = {}
    original = read_json(source / "reconstruction/recon.json", identities=identities)
    calibration = read_json(inp / "calibration.json", identities=identities)
    solver = read_json(source / "reconstruction/solver_manifest.json", identities=identities)
    capture = read_json(inp / "capture_report.json", identities=identities)
    turbine_id = texture_turbine(capture, getattr(args, "asset", DEFAULT_ASSET), solver, original.get("source", {}))
    if len(original["frames"]) != 601 or len(calibration["frames"]) != 601:
        raise ValueError("this delivery requires the complete 601-frame source")
    names = camera_names(calibration)
    base = dict(original["turbine"])
    design = base.pop("healthy_template", None)
    design_hash = base.pop("healthy_template_sha256", None)
    if base != calibration["turbine"] or capture["model_config"] != base:
        raise ValueError("source model configuration differs across source records")
    if identities[inp / "calibration.json"]['sha256'] != solver["calibration_sha256"]:
        raise ValueError(f'{inp / "calibration.json"}: dynamic calibration identity changed')
    vendor_model = ROOT / "blender_frontend/wfrl_blender/_vendor/blade_recon/model.py"
    original_model = ROOT / "blade_recon/model.py"
    if digest(original_model) != solver["algorithm_sources"]["model.py"]["sha256"]:
        raise ValueError("blade_recon/model.py differs from solver manifest")
    engine = out / "engine/blade_recon"
    for path in sorted((ROOT / "blade_recon").glob("*.py")):
        preserve_copy(path, engine / path.name)
    checks = compatibility(original, original_model, engine / "model.py", vendor_model,
                           engine / "atlas.py", args.atlas_dr, args.atlas_cols)
    if checks['source_model']['sha256'] != solver['algorithm_sources']['model.py']['sha256']:
        raise ValueError(f'{original_model}: loaded solver model hash differs')
    checks['texture_model']['source_path'] = str(final_output / 'engine/blade_recon/model.py')
    write_json(out / "model_compatibility.json", checks)
    input_root = out / "input"
    bundle_path = inp / "input_bundle.json"
    bundle = read_json(bundle_path, identities=identities)
    if (identities[bundle_path]["sha256"] != solver["input_bundle_sha256"]
            or bundle["turbine"] != base or len(bundle["frames"]) != 601):
        raise ValueError(f"{bundle_path}: solver input identity mismatch")
    preserve_copy(bundle_path, input_root / bundle_path.name, expected_sha256=solver["input_bundle_sha256"])
    # The solver embeds the validated design in recon.json. Its input bundle
    # references that same design and any unknown contours as separate files.
    if (design is not None) != ("healthy_template" in bundle):
        raise ValueError("solver input design declaration mismatch")
    accesses = {row["path"]: row["sha256"] for row in original["input_access_log"]}
    for field, filename in (("healthy_template", "template.json"), ("annotations", "annotations.json")):
        if field not in bundle:
            continue
        declaration = bundle[field]
        relative = declaration["path"] if field == "healthy_template" else declaration
        if relative != filename:
            raise ValueError("unexpected MAPPO input path: " + field)
        path = inp / relative
        value = read_json(path, identities=identities)
        digest_value = identities[path]["sha256"]
        if digest_value != accesses.get(relative):
            raise ValueError("solver sidecar identity mismatch: " + relative)
        if field == "healthy_template":
            from wfrl_blender.blade_recon_template import healthy_template_sha256
            if (value != design or healthy_template_sha256(value) != design_hash
                    or declaration["sha256"] != digest_value):
                raise ValueError("solver input template mismatch")
        preserve_copy(path, input_root / relative, expected_sha256=digest_value)
    source_files = {}
    orthogonal_max = 0.0
    copy_modes = set()
    for evidence in (solver, original.get("source", {})):
        if (evidence.get("camera_names", names) != names
                or evidence.get("input_camera_count", len(names)) != len(names)):
            raise ValueError("solver camera declaration differs from calibration")
    for k, (saved, cal, row) in enumerate(zip(original["frames"], calibration["frames"], bundle["frames"])):
        for frame in (saved, cal, row):
            if not valid_sample(frame, k):
                raise ValueError(f"source clock mismatch at {k}")
        for frame in (saved, cal):
            if (type(frame["blender_frame"]) is not int or frame["blender_frame"] != 1 + 6 * k
                    or abs(frame["sim_t"] - (117 + k / 10)) > 1e-9):
                raise ValueError(f"source timeline mismatch at {k}")
        if saved["T_world_from_model"] != cal["T_world_from_model"]:
            raise ValueError("source model transform mismatch")
        if any([c["name"] for c in f["cameras"]] != names for f in (saved, cal, row)):
            raise ValueError(f"source camera identities/order mismatch at {k}")
        for camera, calibration_camera, declared in zip(saved["cameras"], cal["cameras"], row["cameras"]):
            name = camera["name"]
            # Calibration expresses MODEL -> CV in T_cv_from_world.
            if (camera["camera"] != name or any(camera[key] != calibration_camera[key]
                    or camera[key] != declared[key] for key in ("W", "H", "K"))
                    or camera["T_cv_from_model"] != calibration_camera["T_cv_from_world"]
                    or camera["T_cv_from_model"] != declared["T_cv_from_model"]):
                raise ValueError(f"source camera calibration mismatch at {k}: {name}")
            transform = np.asarray(camera["T_cv_from_model"], float)
            orthogonal_max = max(orthogonal_max, float(np.max(np.abs(transform[:3, :3] @ transform[:3, :3].T - np.eye(3)))))
            for field, prefix in (("rgb", name), ("mask", "masks/" + name)):
                relative = f"{prefix}/{k:06d}.png"
                if declared[field] != relative:
                    raise ValueError(f"solver input path mismatch: {relative}")
                path = inp / relative
                raw = path.read_bytes()
                identity = record(path, raw)
                if identity["sha256"] != camera[field + "_sha256"]:
                    raise ValueError("saved RGB/mask hash mismatch: " + str(path))
                try:
                    mode = cv2.IMREAD_COLOR if field == 'rgb' else cv2.IMREAD_GRAYSCALE
                    image = cv2.imdecode(np.frombuffer(raw, np.uint8), mode)
                except Exception as exc:
                    raise ValueError(f'{path}: cannot decode image: {exc}') from exc
                expected_shape = (camera['H'], camera['W'], 3) if field == 'rgb' else (camera['H'], camera['W'])
                if image is None or image.shape != expected_shape:
                    raise ValueError(f'{path}: image dimensions/channels differ from calibration')
                copy_modes.add(preserve_copy(path, input_root / relative,
                                             expected_sha256=identity['sha256']))
                source_files[relative] = identity
    # The playback clock is exact once every saved timestamp has passed validation.
    write_json(out / "recon.json", {**original, "fps": 10.0})
    identities[source / 'REPORT.md'] = record(source / 'REPORT.md')
    sources = {str(p.relative_to(source)): identity for p, identity in identities.items()}
    report = {"status": "PREPARED", "turbine_id": turbine_id, "source_run": str(source), "source_files": sources,
        "input_files": source_files, "input_file_count": len(source_files), "input_copy_modes": sorted(copy_modes),
        "solver_model_sha256_verified": True, "playback_fps": 10.0,
        "original_states_and_observed_sections_preserved": True, "original_time_and_model_transforms_preserved": True,
        "cameras": names, "samples": 601, "dynamic_camera_matrices": len(names) * len(original["frames"]),
        "dynamic_transform_values_preserved": True, "rotation_orthogonality_max_absolute_error": orthogonal_max,
        "model_compatibility": checks, "geometry_precision_status": "NOT_ACCEPTED",
        "source_capture": capture, "solver_rerun": False, "fastfarm_rerun": False}
    write_json(out / "source_integrity.json", report)
    return out, engine


def prepare(args):
    final_output = args.output.resolve()
    with tempfile.TemporaryDirectory(prefix='mappo-prepare-') as directory:
        staged_args = copy.copy(args)
        staged_args.output = Path(directory) / 'data'
        try:
            staged, _ = _prepare(staged_args, final_output)
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError(f'{args.source}: invalid source fields: {exc}') from exc
        _publish_files({final_output / p.relative_to(staged): p
                        for p in staged.rglob('*') if p.is_file()})
    return final_output, final_output / 'engine/blade_recon'


def engine_directory(out, integrity):
    """Folder of the engine that made the texture, as source_integrity.json records it."""
    recorded = integrity["model_compatibility"]["texture_model"]
    engine = out / "engine" / Path(recorded["source_path"]).parent.name
    if digest(engine / "model.py") != recorded["sha256"]:
        raise ValueError(f'{engine / "model.py"}: differs from the recorded texture engine')
    return engine


def generation_inputs(out):
    return {name: digest(out / name) for name in ("recon.json", "input/input_bundle.json")}


def texture_files(directory, identities=None):
    """Include auxiliary maps as well as the atlas files consumed by the package."""
    identities = identities or {}
    return {p.relative_to(directory).as_posix(): identities[p]["sha256"] if p in identities else digest(p)
            for p in sorted(directory.rglob("*")) if p.is_file()}


def _package(args, out, report_output, asset):
    command_path = out / "generation_command.json"
    try:
        generation = read_json(command_path)
    except ValueError as exc:
        raise ValueError(f"Missing or invalid {command_path}. Please regenerate the texture without --package-only.") from exc
    if not isinstance(generation, dict) or not generation.get("inputs") or not generation.get("texture_files"):
        raise ValueError(f"Incomplete {command_path}. Please regenerate the texture.")
    identities = {}
    texture = read_json(out / "texture/texture.json", identities=identities)
    data_path = out / "texture/texture_data.npz"
    try:
        raw = data_path.read_bytes()
        identities[data_path] = record(data_path, raw)
        with np.load(io.BytesIO(raw), allow_pickle=False) as archive:
            data = {name: archive[name] for name in ('has', 'nview', 'val', 'raw', 'wmax')}
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError(f'{data_path}: {exc}') from exc
    stats = []
    images, image_identities = [], {}
    atlas = texture["atlas"]
    for key, array in data.items():
        if array.shape != (3, atlas['H'], atlas['W']):
            raise ValueError(f'{data_path}: array shape differs from atlas: {key}')
    for b in range(3):
        path = out / 'texture' / ('blade%d_tex.png' % (b + 1))
        raw = path.read_bytes()
        png = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
        if png is None or png.shape != (atlas["H"], atlas["W"], 4):
            raise ValueError(f'{path}: texture PNG shape/channel mismatch')
        images.append(png)
        identities[path] = record(path, raw)
        image_identities[path.name] = identities[path]['sha256']
        known = png[..., 3] > 0
        if not np.array_equal(known, data["has"][b]):
            raise ValueError("PNG unknown alpha disagrees with retained sampling coverage")
        brightness = png[..., 0][known]
        stats.append({"blade": b + 1, "covered_texels": int(known.sum()), "total_texels": int(known.size),
            "whole_surface_coverage": float(known.mean()), "normalized_gray_min": int(brightness.min()) if known.any() else None,
            "normalized_gray_max": int(brightness.max()) if known.any() else None,
            "normalized_gray_median": float(np.median(brightness)) if known.any() else None,
            "source_sample_count_max": int(data["nview"][b].max()), "unobserved_texels_alpha_zero": True})
    integrity = read_json(out / "source_integrity.json", identities=identities)
    reconstruction = read_json(out / 'recon.json', identities=identities)
    input_bundle = read_json(out / 'input/input_bundle.json', identities=identities)
    turbine_id = texture_turbine(integrity["source_capture"], args.asset, integrity,
                                 reconstruction.get("source", {}))
    contribution_path = out / "sampling_diagnostics.json"
    contributions = read_json(contribution_path) if contribution_path.exists() else None
    identity_frames = texture["input_contract"]["frames"]
    if len(identity_frames) != 601 or not all(f["saved_calibration_checked"] for f in identity_frames):
        raise ValueError("texture did not validate all saved per-frame calibrations")
    if len(reconstruction['frames']) != 601 or len(input_bundle['frames']) != 601:
        raise ValueError(f'{out}: incomplete reconstruction/input frame correspondence')
    names = camera_names(input_bundle)
    if integrity.get("cameras", names) != names:
        raise ValueError("camera names differ from prepared bundle")
    if contributions is not None and set(contributions["views_by_camera"]) != set(names):
        raise ValueError("camera names differ from sampling diagnostics")
    for k, (identity, saved, source) in enumerate(zip(identity_frames, reconstruction['frames'], input_bundle['frames'])):
        if (any(not valid_sample(row, k) for row in (identity, saved, source))
                or identity.get('cameras') != names
                or any([camera.get('name') for camera in row['cameras']] != names for row in (saved, source))):
            raise ValueError(f'{out}: texture/input/reconstruction frame or clock mismatch at {k}')
    inputs = {name: identities[out / name]["sha256"] for name in ("recon.json", "input/input_bundle.json")}
    if generation["inputs"] != inputs or generation["texture_files"] != texture_files(out / "texture", identities):
        raise ValueError("Texture generation inputs or outputs differ. Please regenerate the texture.")
    if not texture["input_contract"]["reconstruction_input_provenance_checked"]:
        raise ValueError("texture input hashes were not checked")
    quality = {"status": "GENERATED_SAME_SOURCE", "blades": stats,
        "geometry_precision_status": "NOT_ACCEPTED", "color_policy": "Workbench material color converted from RGB to gray",
        "temporal_policy": "one fixed appearance atlas per blade from 601 timestamps; geometry moves/deforms at saved 10Hz samples",
        "unknown_policy": "never sampled texels retain alpha=0; no invented fill", "fusion": texture["params"],
        "visual_inspection": {"status": "NOT_REVIEWED",
            "atlas_sha256": image_identities,
            "source_integrity_sha256": identities[out / "source_integrity.json"]['sha256']},
        "limits": ["rendered simulation images, not field camera measurements", "geometry mismatch and incomplete viewpoints can misplace appearance", "normalized gray appearance is not calibrated material reflectance", "no independent same-source texture truth or field-quality acceptance"]}
    if contributions is not None:
        quality["sampling_diagnostics"] = contributions
    for key in ("val", "raw", "wmax"):
        if not np.isfinite(data[key]).all():
            raise ValueError("nonfinite output appearance/weight data: " + key)
    quality["appearance_and_weights_finite"] = True
    inspection = []
    # Select a supported image patch for viewing only. This measures atlas
    # contrast and alpha; it does not detect or assert any surface defect.
    for b in range(3):
        png = images[b]
        known = png[..., 3] > 0
        gray = png[..., 0].astype(np.float32)
        cover = cv2.boxFilter(known.astype(np.float32), -1, (19, 19))
        mean = cv2.boxFilter(gray, -1, (19, 19))
        variance = np.maximum(cv2.boxFilter(gray * gray, -1, (19, 19)) - mean * mean, 0)
        rows = (np.arange(atlas["H"]) + 0.5) * atlas["dr"] + atlas["r0"]
        for label, low, high, min_coverage, rank in (("同源中段观察点", 45, 55, 0.999, 0),
                ("同源叶尖拼接观察点", 55, 60, 0.98, 1)):
            eligible = known & (cover > min_coverage) & (rows[:, None] >= low) & (rows[:, None] < high)
            if eligible.any():
                score = np.where(eligible, variance, -1)
                row, col = np.unravel_index(np.argmax(score), score.shape)
                inspection.append({"label": label, "blade": b + 1,
                    "radius_m": float(rows[row]), "tau": float((col + 0.5) / atlas["W"]),
                    "size_m": 2.0, "patch_alpha_coverage": float(cover[row, col]),
                    "patch_gray_std": float(np.sqrt(variance[row, col])), "display_rank": rank,
                    "source": "supported atlas patch chosen for viewing; no defect inference"})
    inspection.sort(key=lambda p: (p["display_rank"], -p["patch_gray_std"]))
    quality["inspection_points"] = inspection
    preserve_json(report_output / "texture_quality.json", quality)
    files = ["recon.json", "texture/texture.json"] + ["texture/blade%d_tex.png" % b for b in (1, 2, 3)]
    file_sources = {name: out / name for name in files}
    for name in files:
        expected = image_identities.get(Path(name).name) or identities[out / name]['sha256']
        preserve_copy(out / name, asset / name, expected_sha256=expected)
    engine = engine_directory(out, integrity)
    for name, source in [("model.py", engine / "model.py"), ("atlas.py", engine / "atlas.py")]:
        preserve_copy(source, asset / "reference" / name)
        files.append("reference/" + name)
        file_sources["reference/" + name] = source
    for name in ("model_compatibility.json", "texture_quality.json"):
        source = report_output / name if name == 'texture_quality.json' else out / name
        preserve_copy(source, asset / name)
        files.append(name)
        file_sources[name] = out / name
    design = "healthy_template" in reconstruction.get("turbine", {})
    camera_label = {2: "两", 3: "三"}[len(names)]
    manifest = {"schema": "wfrl.blade-recon-provenance.v1", "source_classification": "SAME_SOURCE_SIMULATION",
        "turbine_id": turbine_id,
        "source_label": f"MAPPO同源模拟图像纹理 · {turbine_id}{camera_label}相机 · 601样本 · 精度NOT_ACCEPTED",
        "description": f"MAPPO {len(names)}-camera appearance fusion uses eligible observations from the 601 saved samples. All states and validity flags are retained.",
        "files": {name: {**record(asset / name), "source_path": str(file_sources[name])} for name in files},
        "model": {"bundled_path": "../../_vendor/blade_recon/model.py", "sha256": integrity["model_compatibility"]["vendor_model"]["sha256"],
                  "policy": ("DesignRotor: exact sections, faces and float32 UV; vertex and axis errors <= 1e-9 m"
                             if design else "bit-identical to solver and texture forward models on every saved state")},
        "source_model": integrity["model_compatibility"]["source_model"], "texture_model": integrity["model_compatibility"]["texture_model"],
        "model_compatibility": integrity["model_compatibility"], "source_hashes": integrity["source_files"],
        "source_package_hashes": integrity["source_capture"]["source_hashes"],
        "mappo_manifest_sha256": integrity["source_capture"]["source_hashes"]["assets/mappo/manifest.json"],
        "input_bundle": identities[out / "input/input_bundle.json"], "source_integrity": identities[out / "source_integrity.json"],
        "clock": {"fps": 10.0, "samples": 601, "source_frame_start": 0, "source_frame_end": 600,
                  "time_start_s": 0.0, "time_end_s": 60.0, "simulation_start_s": 117.0, "simulation_end_s": 177.0,
                  "source_hz": 40.0, "timeline_fps": 60.0, "frame_start": 1, "frame_end": 3601, "stride": 6,
                  "relationship_to_mappo": "same original simulated physical timestamps; t = simulation time - 117"},
        "texture_policy": quality, "geometry_precision_status": "NOT_ACCEPTED",
        "legend": "green/orange denote silhouette constraint support; both colors are algorithm estimates", "inspection_points": inspection}
    preserve_json(asset / "manifest.json", manifest)
    preserve_json(report_output / "asset_manifest.json", manifest)
    return stats, len(files)


def package(args, out):
    with tempfile.TemporaryDirectory(prefix='mappo-package-') as directory:
        staged = Path(directory)
        asset = staged / 'asset'
        reports = staged / 'reports'
        stats, count = _package(args, out, reports, asset)
        files = {args.asset.resolve() / p.relative_to(asset): p
                 for p in asset.rglob('*') if p.is_file()}
        files.update({out / p.name: p for p in reports.iterdir()})
        _publish_files(files)
    print(json.dumps({'asset': str(args.asset.resolve()), 'quality': stats, 'files': count}, ensure_ascii=False), flush=True)


def write_diagnostic_runner(out, engine):
    """Reject occluded RGB footprints and audit projected samples.

    The runner locates the engine beside ``--recon`` and writes
    ``sampling_diagnostics.json`` beside ``--out``, so the same script works in
    a staging directory and at its published location.
    """
    from wfrl_blender import atomic_json
    runner = out / "texture_diagnostic_runner.py"
    script = (f'import sys\nsys.path.insert(0, {str(ROOT / "blender_frontend")!r})\n'
              'from wfrl_blender import atomic_json\n') + '''import json, sys
from pathlib import Path
import numpy as np
def argument_path(name):
    try:
        return Path(sys.argv[sys.argv.index(name) + 1])
    except (ValueError, IndexError):
        raise SystemExit("texture diagnostic runner requires " + name) from None
recon_path, texture_out = argument_path("--recon"), argument_path("--out")
sys.path.insert(0, str(recon_path.parent / "engine/blade_recon"))
import texture as T
current = {}
frames = []
checks = {"sample_view_calls": 0, "nonfinite_projected_texels": 0,
          "nonfinite_projected_texels_with_positive_weight": 0,
          "returned_gray_and_weights_finite": True}
calibrations_checked = []
names = []
checks.update(occluded_texels_with_positive_weight=0, masked_views=0)

validate = T.validate_saved_cameras
sample = T.sample_view
frame_views = T.frame_views
def checked_calibration(frame, cameras):
    validate(frame, cameras)
    names[:] = [camera.name for camera in cameras]
    calibrations_checked.append(frame["frame"])
    current.update(frame=frame["frame"], t=frame["t"])
def checked_sample(cam, img, obs_mask, R, V, nrm, b, atlas, rows, row_ok, omega, exposure):
    uv, z = cam.project(T.triangulated_atlas_surface(atlas, V[b], rows))
    invalid = ~np.isfinite(uv).all(-1) | ~np.isfinite(z)
    checks["sample_view_calls"] += 1
    checks["nonfinite_projected_texels"] += int(invalid.sum())
    support = current.get("support", {}).get(cam.name)
    if support is not None and obs_mask[~support].any():
        raise ValueError("observation mask includes an unknown contour")
    result = sample(cam, img, obs_mask, R, V, nrm, b, atlas, rows, row_ok, omega, exposure)
    if result is not None:
        g, w, rs, rc = result
        if not np.isfinite(g).all() or not np.isfinite(w).all() or (w < 0).any():
            raise ValueError("sample_view returned nonfinite gray/weight or negative weight")
        if support is not None:
            # Check the entire bilinear footprint, including neighbouring pixels.
            x, y = np.floor(uv[w > 0]).astype(int).T
            blocked = ~(support[y, x] & support[y+1, x] & support[y, x+1] & support[y+1, x+1])
            checks["occluded_texels_with_positive_weight"] += int(blocked.sum())
            if blocked.any():
                raise ValueError("occluded RGB contributes to texture")
        bad = int((invalid & (w > 0)).sum())
        checks["nonfinite_projected_texels_with_positive_weight"] += bad
        if bad:
            raise ValueError("invalid projection has positive texture fusion weight")
    return result
def checked_views(*args, **kwargs):
    result = frame_views(*args, **kwargs)
    frames.append({"frame": current["frame"], "t": current["t"], "views": [{"camera": v[0], "blade": v[1] + 1,
        "span_rows": [v[2].start, v[2].stop], "accepted_texels": int((v[4] > 0).sum())} for v in result]})
    return result
def checked_sequence(*args, **kwargs):
    sequence = input_sequence(*args, **kwargs)
    read_frame = sequence.read_frame
    def checked_frame(*args, **kwargs):
        record = read_frame(*args, **kwargs)
        current["support"] = {c.name: known for c, known in zip(record.cameras, record.known_contours)
                              if not known.all()}
        checks["masked_views"] += len(current["support"])
        return record
    sequence.read_frame = checked_frame
    return sequence
input_sequence = T.input_sequence_for_texture
T.input_sequence_for_texture = checked_sequence
T.validate_saved_cameras = checked_calibration
T.sample_view = checked_sample
T.frame_views = checked_views
T.main()
views = [v for f in frames for v in f["views"]]
diagnostics = {"frames_checked_by_texture_input_contract": len(set(calibrations_checked)),
    "frames_attempted_for_appearance": len(frames),
    "frames_contributing_appearance": sum(bool(f["views"]) for f in frames),
    "total_contributing_views": len(views), "frames": frames,
    "views_by_camera": {c: sum(v["camera"] == c for v in views) for c in names},
    "views_by_blade": {str(b): sum(v["blade"] == b for v in views) for b in (1, 2, 3)},
    "projection_checks": checks,
    "warning_explanation": "sample_view rounds UV before masking. Nonfinite projections must have zero weight."}
atomic_json.write_text(texture_out.parent / "sampling_diagnostics.json", json.dumps(diagnostics, indent=2) + "\\n")
'''
    atomic_json.write_text(runner, script)
    return runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--asset", type=Path, default=DEFAULT_ASSET)
    parser.add_argument("--atlas-dr", type=float, default=0.05)
    parser.add_argument("--atlas-cols", type=int, default=384)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--package-only", action="store_true")
    args = parser.parse_args()
    if not np.isfinite(args.atlas_dr) or args.atlas_dr <= 0 or args.atlas_cols <= 0:
        parser.error('atlas-dr must be finite and positive; atlas-cols must be positive')
    started = time.time()
    if args.package_only:
        package(args, args.output.resolve())
        return
    out, engine = prepare(args)
    print("601 source states/cameras/hashes and all model vertices/axes/UV verified", flush=True)
    if args.prepare_only:
        return
    # Runner, recorded command, diagnostics and atlas are staged together and
    # published as one set, so a rejected or failed run leaves no new file.
    with tempfile.TemporaryDirectory(prefix='mappo-texture-') as directory:
        staged = Path(directory)
        runner = write_diagnostic_runner(staged, engine)
        def command_for(root, runner_path):
            return [sys.executable, str(runner_path), "--data", str(out / "input"),
                    "--recon", str(out / "recon.json"), "--out", str(root / "texture"),
                    "--atlas-dr", str(args.atlas_dr), "--atlas-cols", str(args.atlas_cols),
                    "--fusion", "best"]
        command = {
            "argv": command_for(out, out / runner.name), "python": sys.executable,
            "purpose": "saved-state texture postprocess only",
            "engine_sources": {p.name: record(p) for p in engine.glob("*.py")},
            "inputs": generation_inputs(out)}
        subprocess.run(command_for(staged, runner), cwd=ROOT, check=True)
        if command["inputs"] != generation_inputs(out):
            raise ValueError("Inputs changed during texture generation. Please regenerate the texture.")
        command["texture_files"] = texture_files(staged / "texture")
        write_json(staged / "generation_command.json", command)
        _publish_files({out / p.relative_to(staged): p for p in staged.rglob('*') if p.is_file()})
    package(args, out)
    print("same-source texture delivery completed in %.1f s" % (time.time() - started), flush=True)


if __name__ == "__main__":
    main()
