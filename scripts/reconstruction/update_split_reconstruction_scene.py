"""Update native SplitRecon playback in a copy of the MAPPO scene.

Run in Blender background mode with the input .blend loaded and pass
--recon <solver recon.json> --output <new .blend> after the script separator.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

import numpy as np

FRONTEND = Path(__file__).resolve().parents[2] / "blender_frontend"
sys.path.insert(0, str(FRONTEND))
from wfrl_blender.blade_recon_data import ReconSequence
from wfrl_blender.split_reconstruction_timing import TimingSpec, spec_from_scene, timing_for_frame

MANIFEST = FRONTEND / "wfrl_blender/assets/blade_recon_mappo_tex/manifest.json"
GREEN = (0.15, 0.75, 0.25, 1.0)
ORANGE = (1.0, 0.55, 0.10, 1.0)
TIMELINE = 1 + 6 * np.arange(601)
CHECK_FRAMES = (1, 6, 7, 103, 901, 3601)
SOURCE_KEY = "split_reconstruction_source_sha256"


def load_sequence(path):
    raw = path.read_bytes()
    manifest = json.loads(MANIFEST.read_bytes())
    source = manifest["source_hashes"]["reconstruction/recon.json"]["sha256"]
    if hashlib.sha256(raw).hexdigest() not in (source, manifest["files"]["recon.json"]["sha256"]):
        raise ValueError("Reconstruction does not match the bundled MAPPO source")
    if ReconSequence.model_sha256 != manifest["model"]["sha256"]:
        raise ValueError("Bundled rotor model identity mismatch")
    sequence = ReconSequence.from_data(json.loads(raw), source_sha256=source)
    if (not np.array_equal(sequence.source_frames, np.arange(601))
            or not np.allclose(sequence.times, np.arange(601) / 10, atol=1e-9, rtol=0)
            or not np.array_equal([f["blender_frame"] for f in sequence.frames], TIMELINE)):
        raise ValueError("Expected 601 consecutive 10 Hz samples on frames 1..3601")
    return sequence


def band_observed(observed):
    bands = observed.copy()
    bands[..., :-1] = observed[..., :-1] & observed[..., 1:]
    return bands


def colour_keys(mask):
    changes = np.flatnonzero(mask[1:] != mask[:-1]) + 1
    if not changes.size:
        return None
    indices = np.r_[0, changes]
    return TIMELINE[indices], np.where(mask[indices, None], GREEN, ORANGE)[:, :3]


def compressed(path):
    with path.open("rb") as stream:
        header = stream.read(7)
    if header == b"BLENDER":
        return False
    if header.startswith((b"\x28\xb5\x2f\xfd", b"\x1f\x8b")):
        return True
    raise ValueError(f"Unknown blend header: {path}")


def check_output(source, output):
    if output.resolve() == source.resolve() or os.path.lexists(output):
        raise FileExistsError(f"Output must be a new file distinct from the input: {output}")
    if output.suffix != ".blend":
        raise ValueError("Output must have the .blend extension")


def blades(scene, sequence):
    if spec_from_scene(scene) != TimingSpec():
        raise ValueError("Unexpected split reconstruction clock")
    objects = [scene.objects[f"SplitRecon.B{i}"] for i in (1, 2, 3)]
    cfg = sequence.rotor.cfg
    faces = sequence.rotor.tpl.faces()
    for obj in objects:
        mesh = obj.data
        keys = mesh.shape_keys
        if (not keys or keys.use_relative or len(keys.key_blocks) != len(TIMELINE)
                or len(mesh.vertices) != cfg.n_sections * cfg.n_ring
                or len(mesh.materials) != cfg.n_sections or len(mesh.polygons) != len(faces)):
            raise ValueError(f"Unexpected mesh or absolute shape keys: {obj.name}")
        for section, material in enumerate(mesh.materials):
            if material.name != f"{obj.name}.Span{section:02d}":
                raise ValueError(f"Unexpected material at {obj.name} section {section}")
        for polygon, face in zip(mesh.polygons, faces):
            if tuple(polygon.vertices) != tuple(face) or polygon.material_index != min(face) // cfg.n_ring:
                raise ValueError(f"Unexpected faces or evidence bands: {obj.name}")
    return objects


def replace_action(bpy, owner, name, path, keys):
    """Replace only the dedicated action, leaving static colours unanimated."""
    animation = owner.animation_data
    old = animation.action if animation else None
    if old is not None:
        if old.name != name or old.users != 1 or old.use_fake_user:
            raise ValueError(f"Cannot replace shared or unrelated action: {old.name}")
        animation.action = None
        bpy.data.actions.remove(old, do_unlink=False)
    if keys is None:
        return
    frames, values = keys
    action = bpy.data.actions.new(name)
    owner.animation_data_create().action = action
    for channel, column in enumerate(values.T):
        curve = action.fcurve_ensure_for_datablock(
            owner, path, index=channel, group_name="Saved reconstruction")
        curve.keyframe_points.add(len(frames))
        coords = np.column_stack((frames, column)).astype(np.float32)
        curve.keyframe_points.foreach_set("co", coords.ravel())
        for point in curve.keyframe_points:
            point.interpolation = "CONSTANT"
        curve.update()


def update(bpy, sequence):
    scene = bpy.context.scene
    objects = blades(scene, sequence)
    bands = band_observed(sequence.observed)
    for i in range(len(TIMELINE)):
        vertices = sequence.geometry(i)[0].astype(np.float32)
        for blade, obj in enumerate(objects):
            mesh = obj.data
            key = mesh.shape_keys.key_blocks[i]
            coords = vertices[blade].ravel()
            if i == 0:
                mesh.vertices.foreach_set("co", coords)
            key.data.foreach_set("co", coords)
            key.interpolation = "KEY_LINEAR"

    for blade, obj in enumerate(objects):
        mesh = obj.data
        mesh.update()
        obj[SOURCE_KEY] = sequence.source_sha256
        shape = mesh.shape_keys
        times = np.array([key.frame for key in shape.key_blocks])
        if not np.all(np.diff(times) > 0):
            raise ValueError(f"Invalid absolute key times: {obj.name}")
        replace_action(bpy, shape, obj.name + ".Geometry", "eval_time", (TIMELINE, times[:, None]))
        for section, material in enumerate(mesh.materials):
            mask = bands[:, blade, section]
            material.diffuse_color = GREEN if mask[0] else ORANGE
            replace_action(bpy, material, material.name + ".Evidence", "diffuse_color", colour_keys(mask))
    scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)


def inventory(data):
    return (set(data.objects.keys()), set(data.materials.keys()),
            {image.name: hashlib.sha256(image.packed_file.data).hexdigest()
             for image in data.images if image.packed_file},
            {screen.name: tuple(area.type for area in screen.areas) for screen in data.screens})


def validate(bpy, sequence):
    scene = bpy.context.scene
    objects = blades(scene, sequence)
    bands = band_observed(sequence.observed)
    for frame in CHECK_FRAMES:
        scene.frame_set(frame)
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        index = timing_for_frame(frame).index
        expected = sequence.geometry(index)[0].reshape(3, -1, 3)
        colours = np.where(bands[index, ..., None], GREEN, ORANGE)
        for blade, obj in enumerate(objects):
            if obj.get(SOURCE_KEY) != sequence.source_sha256:
                raise ValueError(f"Reopened source identity mismatch: {obj.name}")
            mesh = obj.evaluated_get(depsgraph).data
            actual = np.empty((len(mesh.vertices), 3), dtype=np.float32)
            mesh.vertices.foreach_get("co", actual.ravel())
            error = np.linalg.norm(actual - expected[blade], axis=1).max()
            rgba = np.array([tuple(m.evaluated_get(depsgraph).diffuse_color) for m in obj.data.materials])
            colour_error = np.abs(rgba - colours[blade]).max()
            if not (error <= 1e-4 and colour_error <= 1e-6):
                raise ValueError(f"{obj.name} frame {frame}: {error} m, RGBA error {colour_error}")
        print(f"Verified timeline frame {frame}, sample {index}")


def main():
    import bpy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recon", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    if not bpy.data.filepath:
        parser.error("Load the input .blend before running this script")
    source, output = Path(bpy.data.filepath), args.output.absolute()
    check_output(source, output)
    compress = compressed(source)
    sequence = load_sequence(args.recon)
    before = inventory(bpy.data)
    update(bpy, sequence)
    # Blender omits unused materials on save unless they have a fake user.
    for material in bpy.data.materials:
        if material.users == 0:
            material.use_fake_user = True

    # A sibling keeps Blender's // references relative to the final directory.
    staged = output.with_name(f".split-{uuid.uuid4().hex}.blend")
    if os.path.lexists(staged):
        raise FileExistsError(staged)
    try:
        result = bpy.ops.wm.save_as_mainfile(filepath=str(staged), copy=True,
                                            relative_remap=False, compress=compress)
        if "FINISHED" not in result or compressed(staged) != compress:
            raise RuntimeError("Scene save or compression check failed")
        if "FINISHED" not in bpy.ops.wm.open_mainfile(filepath=str(staged), load_ui=True):
            raise RuntimeError(f"Failed to reopen {staged}")
        if inventory(bpy.data) != before:
            raise ValueError("Reopened objects, materials, packed images or screen layouts differ")
        validate(bpy, sequence)
        os.link(staged, output)
    finally:
        staged.unlink(missing_ok=True)
    print(f"Verified {output}, source SHA-256 {sequence.source_sha256}, precision NOT_ACCEPTED")


if __name__ == "__main__":
    main()
