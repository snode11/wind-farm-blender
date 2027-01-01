from types import SimpleNamespace

import numpy as np
import pytest

from wfrl.scene.runtime import SceneRuntime
from wfrl.scene.schema import Scene, SensorSpec, Turbine


def runtime(direction, live=False):
    scene = Scene(turbines=[Turbine("T1", 10, 20)], wind_direction=direction, live_direction=live,
                  sensors=[SensorSpec(name) for name in ("lidar", "camera", "actuator")])
    rt = SceneRuntime(scene)
    rt.u_inf = 8.
    return rt


def check_geometry(rt, direction, offset):
    measured = np.array([7.])
    wind = {"application": {"wind_direction": {"value": direction}},
            "coordinates": {"transform": None if offset is None else {"world_yaw_offset_deg": offset}}}
    measurement = {"yaw": [42.], "yaw_measured": measured, "wind_conditions": wind}
    rt.driver = SimpleNamespace(step=lambda *args: measurement)
    frame = rt.step()
    assert rt.last_ctx["yaw"] is measured
    np.testing.assert_array_equal(frame["yaw"], [7.])
    assert rt.last_measure["yaw"] == [42.]
    expected = {"yaw": [7. + (offset or 0.)], "u_inf": 8., "t": rt.last_ctx["t"]}
    lidar = rt.sensor_of("lidar").sample(expected)["lidar"]
    np.testing.assert_array_equal(frame["lidar"]["points"], lidar["points"])
    np.testing.assert_array_equal(frame["lidar"]["u"], lidar["u"])
    assert frame["camera"] == rt.sensor_of("camera").sample(expected)["camera"]


@pytest.mark.parametrize("direction,offset", [(270., None), (270., 0.), (240., 30.)])
def test_fixed_wind_world_pose(direction, offset):
    check_geometry(runtime(direction), direction, offset)


def test_transform_is_read_from_each_measurement():
    rt = runtime(270.)
    check_geometry(rt, 240., 30.)
    check_geometry(rt, 300., -30.)
    check_geometry(rt, 270., None)


def test_live_direction_changes_keep_fixed_site_coordinates():
    rt = runtime(240., live=True)
    check_geometry(rt, 240., None)
    check_geometry(rt, 300., None)
