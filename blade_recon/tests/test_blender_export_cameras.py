import json
import math
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.fixture
def export(monkeypatch, tmp_path):
    output = tmp_path / "cameras.json"
    script = Path(__file__).resolve().parents[1] / "blender_export_cameras.py"
    render = SimpleNamespace(resolution_percentage=100, fps=24, fps_base=1)
    scene = SimpleNamespace(render=render, frame_set=lambda frame: None)
    camera = SimpleNamespace(matrix_world=np.eye(4))
    objects = {"C1": camera, "Hub": SimpleNamespace(matrix_world=SimpleNamespace(translation=[0, 0, 90]))}
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(
        context=SimpleNamespace(scene=scene), data=SimpleNamespace(objects=objects)))

    def invoke(hub, fit="AUTO", width=1920, height=1080, shift=0, shift_y=0):
        render.resolution_x, render.resolution_y = width, height
        camera.data = SimpleNamespace(sensor_fit=fit, angle_x=2 * math.atan(36 / 100),
                                      angle_y=2 * math.atan(24 / 100), shift_x=shift, shift_y=shift_y)
        monkeypatch.setattr(sys, "argv", [str(script), "--", "--cams", "C1", *hub, "--out", str(output)])
        runpy.run_path(str(script), run_name="__main__")
        return np.array(json.loads(output.read_text(encoding="utf-8"))["cameras"][0]["K"])

    return invoke


@pytest.mark.parametrize("fit,w,h,shift,f,cx,cy", [
    ("AUTO", 1080, 1920, 0.1, 2666.7, 347.5, 1151.5),
    ("HORIZONTAL", 1080, 1920, 0.1, 1500., 431.5, 1067.5),
    ("VERTICAL", 1920, 1080, 0.1, 2250., 851.5, 647.5),
    ("AUTO", 1920, 1080, 0., 2666.7, 959.5, 539.5),
])
def test_intrinsics(export, fit, w, h, shift, f, cx, cy):
    k = export(["--hub", "Hub"], fit, w, h, shift)
    assert [k[0, 0], k[1, 1]] == pytest.approx([f, f], abs=0.05)
    assert [k[0, 2], k[1, 2]] == pytest.approx([cx, (h - 1) / 2])
    shifted = export(["--hub", "Hub"], fit, w, h, shift, shift_y=shift)
    assert [shifted[0, 2], shifted[1, 2]] == pytest.approx([cx, cy])


@pytest.mark.parametrize("hub", [[], ["--hub", "Hub", "--hub-xyz", "0", "0", "90"]])
def test_hub_required_and_exclusive(export, hub):
    with pytest.raises(SystemExit) as error:
        export(hub)
    assert error.value.code == 2


def test_explicit_hub_coordinates(export):
    assert export(["--hub-xyz", "0", "0", "90"]).shape == (3, 3)
