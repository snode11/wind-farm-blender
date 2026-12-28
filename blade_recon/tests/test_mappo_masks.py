"""MAPPO RGB segmentation and original-pixel edge connectivity."""
import json

import cv2
import numpy as np
import pytest

from scripts.reconstruction.prepare_mappo_masks import keep_edge_connected, prepare_masks, segment
from scripts.reconstruction.solve_mappo_two_camera import CAMERAS, THREE_CAMERAS


def test_edge_blade_fragment_chain_and_near_border_noise():
    mask = np.zeros((90, 120), np.uint8)
    assert not keep_edge_connected(mask).any()
    mask[38:52, :24] = 255
    mask[42:47, 27:40] = 255
    mask[45:48, 43:54] = 255
    expected = mask.copy()
    mask[2:14, 80:96] = 255
    for turns in range(4):
        np.testing.assert_array_equal(keep_edge_connected(np.rot90(mask, turns)), np.rot90(expected, turns))


def test_color_difference_and_area_are_strict():
    image = np.full((60, 120, 3), (100, 70, 50), np.uint8)
    image[:10, :10] = 90                       # exactly 100 pixels
    image[:20, 25:35] = (63, 50, 50)          # B-R = 13
    image[:20, 50:60] = (62, 50, 50)
    image[:20, 75:85] = (25, 25, 200)         # signed B-R
    assert np.count_nonzero(segment(image)) == 400
    bg = np.full_like(image, 50)
    image[:20, 25:35] = 68                    # exactly 18 away
    image[:20, 50:60] = 69
    assert np.count_nonzero(segment(image, bg)) == 400


@pytest.mark.parametrize("names", [CAMERAS, THREE_CAMERAS])
def test_masks_follow_calibration_and_cannot_overwrite(tmp_path, names):
    source = tmp_path / "input"
    source.mkdir()
    cameras = [dict(name=name, W=960, H=540) for name in names]
    frames = [dict(frame=k, cameras=cameras) for k in (0, 1, 10, 20)]
    (source / "calibration.json").write_text(json.dumps(dict(cameras=cameras, frames=frames)))
    for name in names:
        (source / name).mkdir()
        for row in frames:
            image = np.full((540, 960, 3), (100, 70, 50), np.uint8)
            if row["frame"] in (1, 10):
                image[:25, :12] = 110
                image[25:40, :12] = (30, 30, 140)
                image[2:20, 80:99] = 110
            assert cv2.imwrite(str(source / name / f'{row["frame"]:06d}.png'), image)
    prepare_masks(tmp_path)
    for name in names:
        path = source / "masks" / name
        assert not cv2.imread(str(path / "000000.png"), 0).any()
        mask = cv2.imread(str(path / "000001.png"), 0)
        assert (mask[:40, :12] == 255).all() and np.count_nonzero(mask) == 480
    with pytest.raises(FileExistsError):
        prepare_masks(tmp_path)
