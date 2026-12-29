"""MAPPO two- and three-camera input bundles and static occluders."""
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

from contour_support import UnknownContours
from input_adapter import InputSequence
from input_bundle import load_bundle
from model import Rotor
from scripts.reconstruction import solve_mappo_two_camera as solve


CONFIG = solve.ROOT / "configs/blade_recon/mappo_t1_static_occluders.json"
NACELLE_CONFIG = CONFIG.with_name("mappo_nacelle_occluder.json")


def calibration(count=2, names=solve.CAMERAS):
    cameras = [{"name": name, "W": 960, "H": 540, "K": np.eye(3).tolist(),
                "T_cv_from_world": np.eye(4).tolist()} for name in names]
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
    solve.write_json(source / "capture_report.json", {"turbine": "T1"})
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


def test_nacelle_only_leaves_beams_and_down_view_known(tmp_path, capture):
    source, cal = capture
    target = tmp_path / "input"
    config = json.loads(NACELLE_CONFIG.read_text(encoding="utf-8"))
    nacelle_polygon = json.loads(CONFIG.read_text(encoding="utf-8"))["cameras"]["NacelleT1"]["polygons_xy"][0]
    solve.prepare_input(source, target, cal, config)
    bundle = load_bundle(target)
    support = UnknownContours(target, bundle)
    assert [(r["frame"], r["camera"], r["polygon_xy"]) for r in support.records] == [
        (frame, "NacelleT1", nacelle_polygon) for frame in bundle.frame_ids]
    for frame in bundle.frame_ids:
        nacelle = support.known(frame, "NacelleT1", (540, 960))
        assert not nacelle[0, 0] and not nacelle[200, 300]
        assert nacelle[340, 100]
        assert support.known(frame, "T1Down", (540, 960)).all()


def test_rejects_no_regions():
    config = {"image_size": [960, 540], "cameras": {"NacelleT1": {}, "T1Down": {}}}
    with pytest.raises(ValueError, match="at least one region"):
        solve.static_polygons(config, calibration())


@pytest.mark.parametrize("missing", solve.CAMERAS)
def test_rejects_missing_camera(missing):
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    del config["cameras"][missing]
    with pytest.raises(ValueError, match="camera names"):
        solve.static_polygons(config, calibration())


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


def test_three_camera_design_input_without_roof_occluders(tmp_path, capture):
    source, _ = capture
    cal = calibration(names=solve.THREE_CAMERAS)
    for folder in (source, source / "masks"):
        (folder / "RoofUp").mkdir()
        for image in (folder / "T1Down").glob("*.png"):
            (folder / "RoofUp" / image.name).hardlink_to(image)
    solve.write_json(source / "calibration.json", cal)
    target = tmp_path / "input"
    solve.prepare_input(source, target, cal, json.loads(NACELLE_CONFIG.read_text()), design_sections=True)
    sequence = InputSequence(target)
    try:
        assert sequence.cfg.healthy_template["schema"] == "blade-healthy-loft.v1"
        assert Rotor(sequence.cfg).tpl.chord[-1] == pytest.approx(1e-6)
        assert sequence.unknown_contours.known(0, "RoofUp", (540, 960)).all()
        assert not sequence.unknown_contours.known(0, "NacelleT1", (540, 960))[0, 0]
    finally:
        sequence.close()


def test_three_camera_order_must_match_header_and_each_frame():
    cal = calibration(names=solve.THREE_CAMERAS)
    cal["cameras"] = cal["frames"][0]["cameras"]
    cal["frames"][1]["cameras"].reverse()
    with pytest.raises(ValueError, match="camera order"):
        solve.camera_names(cal)
    with pytest.raises(ValueError, match="camera order"):
        solve.camera_names(calibration(names=solve.THREE_CAMERAS[::-1]))


@pytest.mark.parametrize("turbine", ["T1", "T3"])
@pytest.mark.parametrize("static,edge,design", [(False, False, False), (True, False, False),
                                              (False, True, False), (True, True, False), (True, True, True)])
def test_wrapper_command_and_manifest(tmp_path, monkeypatch, static, edge, design, turbine):
    source, output = tmp_path / "source", tmp_path / "run"
    (source / "input").mkdir(parents=True)
    names = solve.THREE_CAMERAS if design else solve.CAMERAS
    cal = calibration(601, names)
    solve.write_json(source / "input/calibration.json", cal)
    solve.write_json(source / "input/capture_report.json", {"turbine": turbine})
    argv = ["solve", "--source", str(source), "--output", str(output)]
    if static:
        argv.extend(["--static-occluders", str(CONFIG)])
    if edge:
        argv.append("--robust-hidden-edge")
    extra = ["--drop-covered-contours", "--tracking-max-nfev", "87"] if design else []
    if design:
        argv.extend(["--design-sections", *extra])
    monkeypatch.setattr(sys, "argv", argv)
    config = json.loads(CONFIG.read_text()) if static else None

    def prepare(source, target, calibration, static_occluders=None, *, design_sections):
        assert static_occluders == config
        assert design_sections is design
        target.mkdir()
        return solve.capture_turbine_id(json.loads((source / "capture_report.json").read_text()))

    def run(cmd, **kwargs):
        dest = output / "reconstruction"
        expected = [sys.executable, "-B", "-u", str(solve.ENGINE / "recon.py"),
                    "--data", str(output / "input"), "--out", str(dest)]
        assert cmd == expected + (["--robust-hidden-edge"] if edge else []) + extra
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
    result = json.loads((output / "reconstruction/recon.json").read_text())
    for info in (result["source"], manifest):
        assert info["turbine_id"] == turbine
        assert info["camera_names"] == names and info["input_camera_count"] == len(names)
        count = "THREE" if design else "TWO"
        assert info["kind"] == f"MAPPO_{turbine}_{count}_CAMERA_IMAGE_EXPERIMENT"
    if static:
        assert manifest["static_occluders"] == {"path": str(CONFIG), "config": config}
    else:
        assert "static_occluders" not in manifest


@pytest.mark.parametrize("report", [
    {"turbine": "T2"},
    {"cameras": [{"name": "T1Down", "parent": "WFRL.Turbine.T2.YawRoot"},
                 {"name": "NacelleT1", "object": "WFRL.Camera.T2.NacelleGimbal"}]},
])
def test_annotation_author_uses_capture_turbine(capture, tmp_path, report):
    source, cal = capture
    solve.write_json(source / "capture_report.json", report)
    target = tmp_path / "input"
    solve.prepare_input(source, target, cal, json.loads(NACELLE_CONFIG.read_text()))
    assert json.loads((target / "annotations.json").read_text())["author"] == "MAPPO T2"


@pytest.mark.parametrize("report", [
    {"cameras": [{"name": name} for name in solve.CAMERAS]},
    {"cameras": [{"parent": "WFRL.Turbine.T1.YawRoot"}, {"parent": "WFRL.Turbine.T2.YawRoot"}]},
    {"turbine": None, "cameras": [{"object": "WFRL.Camera.T2.Gimbal"}]},
])
def test_unresolved_capture_is_not_t1(capture, tmp_path, report):
    source, cal = capture
    solve.write_json(source / "capture_report.json", report)
    with pytest.raises(ValueError, match="turbine"):
        solve.prepare_input(source, tmp_path / "input", cal)
