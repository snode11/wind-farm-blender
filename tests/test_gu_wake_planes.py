"""Small native FLORIS planes in the farm and wind coordinate systems."""
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from floris.tools import FlorisInterface

from wfrl.floris_field import extract_wake_plane
from wfrl.multimodal import farm_wake_plane, wake_images


def farm(direction):
    package = Path(find_spec("wfcrl").origin).parent
    template = package / "simulators/floris/inputs/template/case.yaml"
    config = yaml.safe_load(template.read_text(encoding="utf-8"))
    config["farm"].update(layout_x=[0., 630.], layout_y=[0., 0.],
                          turbine_type=["iea_10MW"])
    config["flow_field"].update(wind_directions=[direction], wind_speeds=[8.])
    fi = FlorisInterface(config)
    fi.calculate_wake(yaw_angles=np.array([[[25., 0.]]]))
    return fi


def direct_plane(fi, yaw):
    return fi.calculate_horizontal_plane(height=119., yaw_angles=yaw,
                                         x_resolution=17, y_resolution=11,
                                         x_bounds=(-500., 1130.), y_bounds=(-500., 500.))


def test_farm_plane_uses_current_yaw_against_direct_floris():
    fi = farm(270.)
    yaw = fi.floris.farm.yaw_angles.copy()
    expected = direct_plane(fi, yaw).df.u.to_numpy().reshape(11, 17).astype(np.float32)
    aligned = direct_plane(fi, np.zeros_like(yaw)).df.u.to_numpy().reshape(11, 17)
    assert not np.allclose(expected, aligned)
    actual, *bounds = farm_wake_plane(fi, 119., res=(17, 11))
    np.testing.assert_array_equal(actual, expected)
    assert bounds == [-500., 1130., -500., 500.]
    images = wake_images(fi, 119., res=(17, 11), out_hw=(11, 7))
    for image, xc in zip(images[:, 0], fi.layout_x):
        image_x = np.linspace(xc - 500., xc + 500., 7)
        rows = [np.interp(image_x, np.linspace(-500., 1130., 17), row) for row in expected]
        np.testing.assert_array_equal(image, (np.array(rows) / 8.).astype(np.float32))
    np.testing.assert_array_equal(fi.floris.farm.yaw_angles, yaw)


@pytest.mark.parametrize("direction", [270., 240.])
def test_native_plane_retains_point_values_and_grid_neighbors(direction):
    fi = farm(direction)
    plane = direct_plane(fi, fi.floris.farm.yaw_angles)
    # Sorting the native point table cannot change the grid topology.
    plane.df = plane.df.sample(frac=1., random_state=3)
    view = SimpleNamespace(floris=fi.floris, calculate_horizontal_plane=lambda **kw: plane)
    x, y, z, u = extract_wake_plane(view, 119.)
    assert x.shape == y.shape == z.shape == u.shape == (17, 11, 1)
    recovered = sorted(zip(x.ravel(), y.ravel(), u.ravel()))
    assert recovered == sorted(zip(plane.df.x1, plane.df.x2, plane.df.u))
    angle = np.deg2rad(270. - direction)
    np.testing.assert_allclose(np.diff(x, axis=0), (1630. / 16) * np.cos(angle), atol=1e-10)
    np.testing.assert_allclose(np.diff(y, axis=0), (1630. / 16) * np.sin(angle), atol=1e-10)
    np.testing.assert_allclose(np.diff(x, axis=1), -100. * np.sin(angle), atol=1e-10)
    np.testing.assert_allclose(np.diff(y, axis=1), 100. * np.cos(angle), atol=1e-10)
    np.testing.assert_array_equal(z, 119.)


@pytest.mark.parametrize("direction", [270., 240.])
def test_wake_images_sample_farm_xy_around_each_turbine(monkeypatch, direction):
    fi = farm(direction)
    native = fi.calculate_horizontal_plane

    def coordinate_signal(**kwargs):
        plane = native(**kwargs)
        plane.df["u"] = 6. + plane.df.x1 / 1000. + plane.df.x2 / 2000.
        return plane

    monkeypatch.setattr(fi, "calculate_horizontal_plane", coordinate_signal)
    plane, x0, x1, y0, y1 = farm_wake_plane(fi, 119., res=(17, 11))
    x, y = np.meshgrid(np.linspace(x0, x1, 17), np.linspace(y0, y1, 11))
    np.testing.assert_allclose(plane, 6. + x / 1000. + y / 2000., rtol=1e-7)
    images = wake_images(fi, 119., res=(17, 11), patch_m=500., out_hw=(5, 7))
    dx, dy = np.meshgrid(np.linspace(-500., 500., 7), np.linspace(-500., 500., 5))
    for k, (xc, yc) in enumerate(zip(fi.layout_x, fi.layout_y)):
        expected = (6. + (xc + dx) / 1000. + (yc + dy) / 2000.) / 8.
        np.testing.assert_allclose(images[k, 0], expected, rtol=1e-7)
