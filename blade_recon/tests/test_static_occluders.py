"""Static camera occluders in the MAPPO two-camera input bundle."""
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

from contour_support import UnknownContours
from input_bundle import load_bundle
from scripts.reconstruction import solve_mappo_two_camera as solve


CONFIG = solve.ROOT / "configs/blade_recon/mappo_t1_static_occluders.json"


def calibration(count=2):
    cameras = [{"name": name, "W": 960, "H": 540, "K": np.eye(3).tolist(),
                "T_cv_from_world": np.eye(4).tolist()} for name in solve.CAMERAS]
    return {"turbine": {}, "coordinate_frame": "model", "frames": [
        {"frame": k, "t": k / 10, "sim_t": k / 10, "blender_frame": k,
         "T_world_from_model": np.eye(4).tolist(), "cameras": [dict(c) for c in cameras]}
        for k in range(count)]}


@pytest.fixture
def capture(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    cal = calibration()
    solve.write_json(source / "calibration.json", cal)
    solve.write_json(source / "capture_report.json", {})
    for row in cal["frames"]:
        for index, cam in enumerate(row["cameras"]):
            path = Path(cam["name"]) / f'{row["frame"]:06d}.png'
            (source / path).parent.mkdir(exist_ok=True)
            (source / "masks" / path).parent.mkdir(parents=True, exist_ok=True)
            pixel = 10 * row["frame"] + index
            assert cv2.imwrite(str(source / path), np.full((540, 960, 3), pixel, np.uint8))
            assert cv2.imwrite(str(source / "masks" / path), np.full((540, 960), 255, np.uint8))
    return source, cal


def test_static_regions_are_read_for_every_frame_and_camera(tmp_path, capture):
    source, cal = capture
    target = tmp_path / "input"
    config = json.loads(CONFIG.read_text())
    solve.prepare_input(source, target, cal, config)
    bundle = load_bundle(target)
    support = UnknownContours(target, bundle)
    assert bundle.tracks == []
    assert len(support.records) == 5 * len(cal["frames"])
    for frame in bundle.frame_ids:
        nacelle = support.known(frame, "NacelleT1", (540, 960))
        assert not nacelle[0, 0] and not nacelle[200, 300] and not nacelle[340, 100]
        assert nacelle[320, 100] and nacelle[365, 100] and nacelle[539, 657]
        down = support.known(frame, "T1Down", (540, 960))
        assert down[0, 0] and down[200, 300] and down[340, 100]
        for x, y in [(508, 182), (507, 232), (506, 280), (599, 400), (555, 400), (532, 400)]:
            assert not down[y, x]
            assert down[y, x-5] and down[y, x+5]
        for left, right in [(654, 660), (591, 597), (560, 564)]:
            assert not down[539, left:right+1].any()
            assert down[539, left-1] and down[539, right+1]


def test_default_bundle(tmp_path, capture):
    source, cal = capture
    target = tmp_path / "input"
    solve.prepare_input(source, target, cal)
    bundle = load_bundle(target)
    expected_frames = []
    for row in cal["frames"]:
        cameras = []
        for c in row["cameras"]:
            rgb = f'{c["name"]}/{row["frame"]:06d}.png'
            cameras.append({"name": c["name"], "W": 960, "H": 540, "K": c["K"],
                            "T_cv_from_model": c["T_cv_from_world"], "rgb": rgb, "mask": "masks/" + rgb})
        expected_frames.append({"frame": row["frame"], "t": row["t"], "cameras": cameras})
    assert bundle.manifest == {
        "schema": "blade-surface-input.v1", "extrinsic_from_frame": "model",
        "pixel_coordinates": "original_image_pixel_centers", "color_order": "RGB",
        "turbine": {}, "frames": expected_frames}
    assert not (target / "annotations.json").exists()
    assert UnknownContours(target, bundle).known(0, "T1Down", (540, 960)).all()


@pytest.mark.parametrize("mismatch", ["config_name", "config_size", "camera_name", "camera_size"])
def test_rejects_mismatched_camera_or_size(tmp_path, capture, mismatch):
    source, cal = capture
    config = json.loads(CONFIG.read_text())
    if mismatch == "config_name":
        config["cameras"]["other"] = config["cameras"].pop("T1Down")
    elif mismatch == "config_size":
        config["image_size"] = [540, 960]
    elif mismatch == "camera_name":
        cal["frames"][-1]["cameras"][1]["name"] = "other"
    else:
        cal["frames"][-1]["cameras"][1]["H"] = 539
    with pytest.raises(ValueError, match="camera|size"):
        solve.prepare_input(source, tmp_path / "input", cal, config)


@pytest.mark.parametrize("static,edge", [(False, False), (True, False), (False, True), (True, True)])
def test_wrapper_command_and_manifest(tmp_path, monkeypatch, static, edge):
    source, output = tmp_path / "source", tmp_path / "run"
    (source / "input").mkdir(parents=True)
    cal = calibration(601)
    solve.write_json(source / "input/calibration.json", cal)
    argv = ["solve", "--source", str(source), "--output", str(output)]
    if static:
        argv.extend(["--static-occluders", str(CONFIG)])
    if edge:
        argv.append("--robust-hidden-edge")
    monkeypatch.setattr(sys, "argv", argv)
    config = json.loads(CONFIG.read_text()) if static else None

    def prepare(source, target, calibration, static_occluders=None):
        assert static_occluders == config
        target.mkdir()

    def run(cmd, **kwargs):
        dest = output / "reconstruction"
        expected = [sys.executable, "-B", "-u", str(solve.ENGINE / "recon.py"),
                    "--data", str(output / "input"), "--out", str(dest)]
        assert cmd == expected + (["--robust-hidden-edge"] if edge else [])
        solve.write_json(dest / "recon.json", {
            "input_access_log": [{"path": "input_bundle.json", "sha256": "fixture"}],
            "params": {}, "input_contract": {},
            "frames": [{"frame": r["frame"], "t": r["t"], "solver": {"success": True}, "cameras": []}
                       for r in cal["frames"]]})

    monkeypatch.setattr(solve, "prepare_input", prepare)
    monkeypatch.setattr(solve.subprocess, "run", run)
    solve.main()
    manifest = json.loads((output / "reconstruction/solver_manifest.json").read_text())
    assert manifest["options"]["robust_hidden_edge"] is edge
    if static:
        assert manifest["static_occluders"] == {"path": str(CONFIG), "config": config}
    else:
        assert "static_occluders" not in manifest
