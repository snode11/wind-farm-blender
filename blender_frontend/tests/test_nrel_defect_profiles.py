from copy import deepcopy

import pytest

from wfrl_blender.nrel_defects.defect_shapes import (
    lightning_crater, patch_depth_factor, patch_width_factor,
)


@pytest.mark.parametrize("kind", ["pit", "erosion", "coating_loss", "lightning"])
def test_patch_width_reaches_nominal_width_at_center_and_tapers_to_finite_caps(kind):
    shape = {"seed": 17, "edge_roughness": .4}
    assert patch_width_factor(kind, 0., shape) == pytest.approx(1.)
    smooth_shape = {**shape, "edge_roughness": 0.}
    for q in (-1., -.5, .5, 1.):
        smooth = patch_width_factor(kind, q, smooth_shape)
        scalloped = patch_width_factor(kind, q, shape)
        assert 0. < scalloped <= smooth < 1.
        assert scalloped == patch_width_factor(kind, q, shape)
    assert patch_width_factor(kind, -1., shape) < patch_width_factor(kind, -.5, shape)
    assert patch_width_factor(kind, 1., shape) < patch_width_factor(kind, .5, shape)
    assert any(patch_width_factor(kind, q, shape) < patch_width_factor(kind, q, smooth_shape)
               for q in (-.75, -.25, .25, .75))


def test_erosion_preserves_the_maximum_depth_and_varies_the_floor_by_seed():
    shape = {"seed": 17}
    for kind in ("erosion", "pit"):
        assert patch_depth_factor(kind, 0., 0., shape) == pytest.approx(1.)
        assert 0. < patch_depth_factor(kind, 0., 1., shape) < 1.
    floor = patch_depth_factor("erosion", .5, -.25, shape)
    assert 0. < floor <= patch_depth_factor("pit", .5, -.25, shape) < 1.
    assert floor == patch_depth_factor("erosion", .5, -.25, shape)
    assert floor != patch_depth_factor("erosion", .5, -.25, {"seed": 9})


def test_lightning_crater_shares_event_and_depth_but_owns_its_smaller_footprint():
    event = {"id": "D17", "revision": 3, "blade_id": 2, "morphology": "lightning",
             "anchor": {"s_m": 49.}, "shape": {"length_m": .8, "max_width_m": .4,
             "depth_m": .02, "edge_roughness": .3, "crater_fraction": .25}}
    original = deepcopy(event)
    crater = lightning_crater(event)
    assert crater["morphology"] == "pit"
    for field in ("id", "revision", "blade_id", "anchor"):
        assert crater[field] == original[field]
    assert crater["shape"]["length_m"] == pytest.approx(.2)
    assert crater["shape"]["max_width_m"] == pytest.approx(.1)
    assert crater["shape"]["depth_m"] == original["shape"]["depth_m"]
    assert crater["shape"]["edge_roughness"] == 0.
    crater["anchor"]["s_m"] = 10.
    assert event == original
