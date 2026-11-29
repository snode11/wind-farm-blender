import math

import numpy as np
import pytest

from wfrl_blender.camera_projection import rotation
from wfrl_blender.cameras import screen_delta


def projected_step(pitch, roll, dx, dy):
    """Project a fixed point on the initial optical axis onto the new unit focal plane."""
    yaw = 37.
    point = np.asarray(rotation(yaw, pitch, roll)) @ (0., 0., -20.)
    yaw_delta, pitch_delta = screen_delta(pitch, roll, dx, dy)
    orientation = np.asarray(rotation(yaw + yaw_delta, pitch + pitch_delta, roll))
    x, y, z = orientation.T @ point
    assert z < 0
    return x / -z, y / -z


@pytest.mark.parametrize('pitch', [0., -50., -82.5])
@pytest.mark.parametrize('roll', [0., 90., 175.9, 270.])
@pytest.mark.parametrize('step', [.1, -.1])
def test_screen_axes_move_equally_in_the_commanded_direction(pitch, roll, step):
    hx, hy = projected_step(pitch, roll, step, 0.)
    vx, vy = projected_step(pitch, roll, 0., step)
    assert hx * step > 0 and vy * step < 0
    assert abs(hy) < .03 * abs(hx)
    assert abs(vx) < .03 * abs(vy)

    horizontal = math.degrees(math.atan(math.hypot(hx, hy)))
    vertical = math.degrees(math.atan(math.hypot(vx, vy)))
    assert abs(horizontal / vertical - 1.) < .02
    assert (horizontal, vertical) == pytest.approx((abs(step), abs(step)), rel=.02)
