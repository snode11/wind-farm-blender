import unittest
from array import array
import math
import pytest
from wfrl_blender import overlays


class SceneOverlayTests(unittest.TestCase):
    def test_blender_compatible_numeric_array(self):
        self.assertIn('POWER   3.00 MW', overlays.scene_overlay({'wfrl_power_mw': array('d', [1, 2])}))


@pytest.mark.parametrize('samples', [[], [None, 1.], [math.nan], [math.inf], [2., -math.inf], [1e308, 1e308],
                                     math.nan, math.inf])
def test_missing_overlay_power_is_distinct_from_measured_zero(samples):
    missing = overlays.scene_overlay({'wfrl_power_mw': samples})
    assert missing == overlays.scene_overlay({})
    assert 'POWER   0.00 MW' in overlays.scene_overlay({'wfrl_power_mw': [0.]})
